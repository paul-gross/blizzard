"""The identity check at the head of every tick: the runner drives its leases only while its token
resolves to the runner its store belongs to. A store naming no runner matches any token, and takes its id
from the first registration, never from the check; a token
naming another runner refuses until the right one returns; a hub that does not answer never reads as
a mismatch; a hub with no identity read leaves the registration reply to decide. While refusing, a
token corrected in the runtime dir's ``.env`` is taken up at the next check, unless the process
environment supplied the token. The hub proxy's forward is a first contact too: it runs the same check
before forwarding while nothing in its process has checked, and takes the outage path when the hub does
not answer it."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from pathlib import Path

import httpx2
import pytest
from structlog.testing import capture_logs

from tests.support.config_inputs import create_runner_app
from tests.support.runner_client import runner_client
from tests.support.runner_fakes import (
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    make_context,
    make_store,
    no_retry_clock,
)
from tests.support.scaffolding import RunnerFleetClient, build_hub
from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.flags import FlagRegistry, resolve_flags
from winter_fleet.foundation.runner_identity_state import IdentityState
from winter_fleet.foundation.runner_version import VersionRefusalReason
from winter_fleet.runner.composition import held_hub_token
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.hub.client import (
    HubVersionWindow,
    IdentityRouteMissing,
    ITokenIdentityReader,
    TokenIdentity,
    TokenRefusal,
    VersionRefusal,
)
from winter_fleet.runner.hub.flags import FlagsHolder
from winter_fleet.runner.hub.held_token import HubTokenHolder, ICurrentHubToken
from winter_fleet.runner.hub.hub_version import HubVersion
from winter_fleet.runner.hub.identity import ICurrentIdentityVerdict, IdentityVerdictHolder, IIdentityOnContact
from winter_fleet.runner.hub.internal.http_hub import HeldTokenAuth, HttpHubClient
from winter_fleet.runner.hub.sealed_tokens import StoredToken
from winter_fleet.runner.lifecycle.identity_check import IdentityCheck, ProxyIdentityCheck
from winter_fleet.runner.lifecycle.registration import Registration
from winter_fleet.runner.loop.context import LoopContext
from winter_fleet.runner.loop.tick import tick
from winter_fleet.wire.runner import RUNNER_IDENTITY

_NOW = datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC)
_RESET = "winter-fleet runner store reset /runner"
_REFUSAL = VersionRefusal(
    reason=VersionRefusalReason.TOO_OLD,
    runner_version="0.1.4",
    hub_version="0.3.0",
    floor="0.2",
    detail="runner 0.1.4 is below hub 0.3.0's floor 0.2; upgrade it",
)
_FLEET_FLAG = """
[flag.fleet-thing]
owner = "epic:ui-toolkit"
summary = "A capability hub and runners agree on"
scope = "fleet"
default = "off"
"""


class _HubWithoutIdentityRead(FakeHub):
    """A hub that predates the identity read: it answers that route 404."""

    def identity(self) -> TokenIdentity | TokenRefusal:
        raise IdentityRouteMissing("404 identity")


def _ctx(
    tmp_path: Path,
    hub: FakeHub,
    *,
    registered: bool = True,
    hub_token: HubTokenHolder | None = None,
    runner_id: str = "r1",
) -> LoopContext:
    """A context whose hub is gated by an unchecked verdict, as a freshly started runner's is — its store
    bound to the configured ``runner_id``, holding its identity row when ``registered``, else until the first registration."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}", runner_id=runner_id)
    return make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(
            handle=WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100), verdict=None
        ),
        probe=FakeProbe(alive=set()),
        clock=FixedClock(_NOW),
        registered=registered,
        identity_verdict=IdentityVerdictHolder(_RESET),
        hub_token=hub_token,
    )


def _buffer_a_fact(ctx: LoopContext) -> None:
    ctx.stores.outbound.enqueue_outbound(
        kind="lease.minted", chunk_id="ch_1", lease_id="lease_1", payload="{}", created_at=_NOW
    )


def _state(ctx: LoopContext) -> IdentityState:
    return ctx.identity_verdict.verdict().state


@pytest.mark.parametrize(
    ("registered", "token_runner", "expected", "store_runner"),
    [
        (False, "r1", IdentityState.MATCHED, None),
        (True, "r1", IdentityState.MATCHED, "r1"),
        (True, "rn_other", IdentityState.MISMATCHED, "r1"),
    ],
    ids=["empty-row-matches", "same-runner", "another-runner"],
)
def test_the_check_compares_the_token_runner_with_the_store_runner(
    tmp_path: Path, registered: bool, token_runner: str, expected: IdentityState, store_runner: str | None
) -> None:
    hub = FakeHub(default_runner_id="r1")
    hub.issued[hub.token] = token_runner
    ctx = _ctx(tmp_path, hub, registered=registered)

    IdentityCheck(ctx).run()

    verdict = ctx.identity_verdict.verdict()
    assert (verdict.state, verdict.store_runner_id, verdict.token_runner_id) == (expected, "r1", token_runner)
    assert verdict.checked_at == _NOW
    stored = ctx.stores.identity.runner_identity()
    assert (stored.runner_id if stored is not None else None) == store_runner
    assert ctx.identity.current() == stored


def _fleet_ctx(tmp_path: Path, hub: FakeHub) -> LoopContext:
    """A context whose runner reads one ``fleet`` flag, off until its hub answers it on."""
    registry = FlagRegistry.parse(_FLEET_FLAG, "fixture")
    ctx = _ctx(tmp_path, hub)
    return dataclasses.replace(ctx, flags=FlagsHolder(resolve_flags(registry, "runner", {}).flags))


def test_a_matched_answer_applies_the_hubs_fleet_flags_before_the_tick_goes_on(tmp_path: Path) -> None:
    hub = FakeHub(default_runner_id="r1")
    hub.fleet_flags = {"fleet-thing": True, "no-such-flag": True}
    ctx = _fleet_ctx(tmp_path, hub)
    assert ctx.flags.current().on("fleet-thing") is False

    IdentityCheck(ctx).run()

    assert ctx.flags.current().on("fleet-thing") is True
    hub.fleet_flags = {}
    IdentityCheck(ctx).run()
    assert ctx.flags.current().on("fleet-thing") is False


def test_an_answer_that_is_not_a_match_leaves_the_held_flags_as_they_stood(tmp_path: Path) -> None:
    hub = FakeHub(default_runner_id="r1")
    hub.fleet_flags = {"fleet-thing": True}
    ctx = _fleet_ctx(tmp_path, hub)
    IdentityCheck(ctx).run()
    assert ctx.flags.current().on("fleet-thing") is True

    hub.fleet_flags = {"fleet-thing": False}
    hub.down = True  # an outage
    IdentityCheck(ctx).run()
    assert ctx.flags.current().on("fleet-thing") is True

    hub.down = False
    hub.issued[hub.token] = "rn_other"  # a mismatch
    IdentityCheck(ctx).run()
    assert ctx.flags.current().on("fleet-thing") is True

    del hub.issued[hub.token]  # a refused token
    IdentityCheck(ctx).run()
    assert ctx.flags.current().on("fleet-thing") is True


def test_a_hub_without_the_identity_read_leaves_the_held_flags_as_they_stood(tmp_path: Path) -> None:
    ctx = _fleet_ctx(tmp_path, _HubWithoutIdentityRead(default_runner_id="r1"))

    IdentityCheck(ctx).run()

    assert ctx.flags.current().on("fleet-thing") is False


def test_the_runner_reads_a_fleet_flag_as_its_hub_answers_it_each_tick(tmp_path: Path) -> None:
    hub = FakeHub(default_runner_id="r1")
    ctx = _fleet_ctx(tmp_path, hub)

    tick(ctx)
    assert ctx.flags.current().on("fleet-thing") is False, "unarmed: the hub answers no fleet flags"

    hub.fleet_flags = {"fleet-thing": True, "no-such-flag": True}
    tick(ctx)
    assert ctx.flags.current().on("fleet-thing") is True, "armed on: the identity check applies the hub's answer"

    hub.fleet_flags = {}
    tick(ctx)
    assert ctx.flags.current().on("fleet-thing") is False, "cleared: the hub answers none, so the flag reads off again"


def test_an_unregistered_store_records_its_identity_at_the_first_registration_never_at_the_check(
    tmp_path: Path,
) -> None:
    """The process's identity names only a runner that has registered — sign-in and the trace sweep read it as
    such — so the check leaves an unregistered store without a row, and the registration after it records the reply."""
    hub = FakeHub(default_runner_id="r1")
    ctx = _ctx(tmp_path, hub, registered=False)

    IdentityCheck(ctx).run()

    assert _state(ctx) is IdentityState.MATCHED
    assert (ctx.stores.identity.runner_identity(), ctx.identity.current()) == (None, None)

    Registration(ctx).run()

    adopted = ctx.stores.identity.runner_identity()
    assert adopted is not None and adopted.runner_id == "r1"
    assert ctx.identity.current() == adopted
    assert len(hub.registered) == 1


@pytest.mark.parametrize("start", [IdentityState.UNCHECKED, IdentityState.MATCHED, IdentityState.MISMATCHED])
def test_a_hub_that_does_not_answer_leaves_the_verdict_as_it_stood(tmp_path: Path, start: IdentityState) -> None:
    hub = FakeHub(default_runner_id="r1")
    ctx = _ctx(tmp_path, hub)
    ctx = dataclasses.replace(ctx, identity_verdict=IdentityVerdictHolder(_RESET, state=start))
    hub.down = True

    IdentityCheck(ctx).run()

    assert _state(ctx) is start


@pytest.mark.parametrize("start", [IdentityState.UNCHECKED, IdentityState.MATCHED, IdentityState.MISMATCHED])
def test_a_token_the_hub_refuses_is_a_refusal_of_its_own_rechecked_each_tick(
    tmp_path: Path, start: IdentityState
) -> None:
    hub = FakeHub(default_runner_id="r1")
    ctx = _ctx(tmp_path, hub)
    ctx = dataclasses.replace(ctx, identity_verdict=IdentityVerdictHolder(_RESET, state=start))
    hub.issued.clear()

    IdentityCheck(ctx).run()

    verdict = ctx.identity_verdict.verdict()
    assert verdict.state is IdentityState.REFUSED
    assert verdict.reason is not None and "refuses this runner's token" in verdict.reason

    hub.issued[hub.token] = "r1"
    IdentityCheck(ctx).run()

    assert _state(ctx) is IdentityState.MATCHED


def test_a_mismatched_tick_drives_no_lease_and_delivers_nothing_until_the_right_token_returns(tmp_path: Path) -> None:
    hub = FakeHub(default_runner_id="r1")
    hub.issued[hub.token] = "rn_other"
    ctx = _ctx(tmp_path, hub)
    _buffer_a_fact(ctx)

    with capture_logs() as logs:
        tick(ctx)
        tick(ctx)

    assert _state(ctx) is IdentityState.MISMATCHED
    assert hub.registered == []
    assert hub.push_facts_calls == []
    assert hub.peek_queue_calls == 0
    assert hub.claims == []
    assert hub.chunk_statuses_calls == []
    assert ctx.host_stores.daemon_liveness.last_daemon_liveness() == _NOW  # liveness keeps running
    warnings = [e for e in logs if e["log_level"] == "warning" and e["event"].startswith("runner refuses")]
    assert len(warnings) == 1  # once per transition, not once per tick
    assert (warnings[0]["store_runner_id"], warnings[0]["token_runner_id"]) == ("r1", "rn_other")
    assert warnings[0]["reset_command"] == _RESET

    hub.issued[hub.token] = "r1"
    tick(ctx)

    assert _state(ctx) is IdentityState.MATCHED
    assert hub.registered != []
    assert [fact.kind for fact in hub.pushed] == ["lease.minted"]


def test_an_outage_from_start_is_never_a_mismatch_and_the_runner_resumes_when_the_hub_returns(tmp_path: Path) -> None:
    hub = FakeHub(default_runner_id="r1")
    hub.down = True
    ctx = _ctx(tmp_path, hub)
    _buffer_a_fact(ctx)

    tick(ctx)

    assert _state(ctx) is IdentityState.UNCHECKED
    assert ctx.stores.identity.runner_identity() is not None  # the row is untouched

    hub.down = False
    tick(ctx)

    assert _state(ctx) is IdentityState.MATCHED
    assert [fact.kind for fact in hub.pushed] == ["lease.minted"]


def test_an_unchecked_runner_calls_the_hub_for_nothing_but_the_identity_read(tmp_path: Path) -> None:
    """A token the hub refuses turns the verdict to a refusal, and the gated hub answers every other
    call as an outage — no registration, no claim, no delivery."""
    hub = FakeHub(default_runner_id="r1")
    hub.issued.clear()
    ctx = _ctx(tmp_path, hub)
    _buffer_a_fact(ctx)

    tick(ctx)

    assert _state(ctx) is IdentityState.REFUSED
    assert (hub.registered, hub.push_facts_calls, hub.peek_queue_calls) == ([], [], 0)


def test_a_hub_without_the_identity_read_lets_the_registration_reply_decide(tmp_path: Path) -> None:
    hub = _HubWithoutIdentityRead(default_runner_id="r1")
    hub.issued[hub.token] = "rn_other"
    ctx = _ctx(tmp_path, hub)
    _buffer_a_fact(ctx)

    tick(ctx)
    tick(ctx)

    assert _state(ctx) is IdentityState.MISMATCHED
    assert len(hub.registered) == 2  # the reply is the check, so it is asked every tick
    assert hub.push_facts_calls == []
    stored = ctx.stores.identity.runner_identity()
    assert stored is not None and stored.runner_id == "r1"

    hub.issued[hub.token] = "r1"
    tick(ctx)  # the reply matches mid-tick; the steps after it resume next tick

    assert _state(ctx) is IdentityState.MATCHED
    tick(ctx)
    assert [fact.kind for fact in hub.pushed] == ["lease.minted"]


def test_a_version_refusal_halts_the_tick_and_registration_retries_until_one_is_admitted(tmp_path: Path) -> None:
    hub = FakeHub(default_runner_id="r1")
    hub.version_refusal = _REFUSAL
    ctx = _ctx(tmp_path, hub)
    _buffer_a_fact(ctx)

    with capture_logs() as logs:
        tick(ctx)
        tick(ctx)
        tick(ctx)

    verdict = ctx.identity_verdict.verdict()
    assert (verdict.state, verdict.reason) == (IdentityState.VERSION_REFUSED, _REFUSAL.detail)
    assert len(hub.registered) == 3  # registered again on every tick while refused
    assert (hub.push_facts_calls, hub.peek_queue_calls, hub.claims) == ([], 0, [])
    warnings = [e for e in logs if e["log_level"] == "warning" and e["event"].startswith("runner refuses")]
    assert [w["reason"] for w in warnings] == [_REFUSAL.detail]

    hub.version_refusal = None
    hub.hub_version, hub.window = "0.3.0", HubVersionWindow(floor="0.2", ceiling="0.3")
    tick(ctx)

    assert _state(ctx) is IdentityState.MATCHED
    assert ctx.hub_version.current() == HubVersion(hub_version="0.3.0", window=hub.window)
    tick(ctx)
    assert [fact.kind for fact in hub.pushed] == ["lease.minted"]


def test_a_version_refused_runner_is_not_cleared_by_its_token_check(tmp_path: Path) -> None:
    hub = FakeHub(default_runner_id="r1")
    ctx = _ctx(tmp_path, hub)
    ctx.identity_verdict.refuse_version(_REFUSAL.detail)

    IdentityCheck(ctx).run()

    assert _state(ctx) is IdentityState.VERSION_REFUSED
    assert ctx.identity_verdict.verdict().reason == _REFUSAL.detail


@pytest.mark.parametrize(
    ("token_runner", "expected"),
    [("rn_store", IdentityState.MATCHED), ("rn_other", IdentityState.MISMATCHED)],
    ids=["own-token", "another-runners-token"],
)
def test_the_check_reads_the_token_runner_from_a_real_hub(
    tmp_path: Path, token_runner: str, expected: IdentityState
) -> None:
    hub = build_hub(tmp_path)
    assert hub.app is not None
    ctx = _ctx(tmp_path, FakeHub(default_runner_id="rn_store"), runner_id="rn_store")
    real = HttpHubClient(
        RunnerFleetClient(hub.app, process=hub.process, tenant=hub.tenant, default_runner_id=token_runner)
    )

    IdentityCheck(dataclasses.replace(ctx, token_identity=real)).run()

    verdict = ctx.identity_verdict.verdict()
    assert (verdict.state, verdict.store_runner_id, verdict.token_runner_id) == (expected, "rn_store", token_runner)


def _identity(runner_id: str) -> httpx2.Response:
    return httpx2.Response(200, json={"runner_id": runner_id, "runner_name": "runner-local"})


def _proxied(
    tmp_path: Path,
    forwarded: list[str],
    *,
    identity: httpx2.Response | None = None,
    verdict: IdentityVerdictHolder | None = None,
    silent_reads: int = 0,
) -> tuple[httpx2.Response, IdentityVerdictHolder, list[str]]:
    """A fleet-summary read through the hub proxy of a runner whose store names ``r1``; the hub answers the
    identity read with ``identity`` (the token naming ``r1`` unless a test says otherwise), or is
    unreachable when it is a ``503``, or for its first ``silent_reads`` reads. Returns the response, the loop's
    verdict, and the identity reads."""
    asked: list[str] = []
    answer = identity if identity is not None else _identity("r1")

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/fleet/identity":
            asked.append(str(request.url))
            if len(asked) <= silent_reads:
                return httpx2.Response(503, json={"detail": "the hub is unreachable"})
            return answer
        forwarded.append(str(request.url))
        return httpx2.Response(200, json={"ready": 1, "running": 0, "waiting": 0, "needs": 0})

    ctx = _ctx(tmp_path, FakeHub(default_runner_id="r1"))
    held = verdict or ctx.identity_verdict
    config = RunnerConfig(root=tmp_path, db_url="sqlite://", hub_url="http://hub.local:8421")
    transport = httpx2.MockTransport(handler)
    app = create_runner_app(
        config,
        hub_proxy_client=httpx2.Client(transport=transport),
        hub_retry_clock=no_retry_clock(),
        services={
            ICurrentIdentityVerdict | None: held,
            IIdentityOnContact | None: ProxyIdentityCheck("r1", held, ctx.clock),
            ITokenIdentityReader | None: HttpHubClient(httpx2.Client(base_url=config.hub_url, transport=transport)),
        },
    )
    client = runner_client(app)
    resp = client.get("/api/fleet-summary")
    if resp.status_code == 200:
        assert client.get("/api/fleet-summary").status_code == 200
    return resp, held, asked


def test_an_unchecked_hub_proxy_checks_the_token_first_and_forwards_once_it_names_the_store_runner(
    tmp_path: Path,
) -> None:
    """The API may serve before any tick has checked: the forward is the process's first contact, so it asks
    the hub itself rather than refusing a runner whose token is its own — once, remembering the match —
    and leaves the loop's verdict, which the status reports, untouched."""
    forwarded: list[str] = []
    resp, verdict, asked = _proxied(tmp_path, forwarded)

    assert resp.status_code == 200, resp.text
    assert forwarded == ["http://hub.local:8421/api/fleet/summary"] * 2
    assert asked == ["http://hub.local:8421/api/fleet/identity"]
    assert verdict.verdict().state is IdentityState.UNCHECKED


def test_an_unchecked_hub_proxy_rides_out_a_hub_restart_before_it_forwards(tmp_path: Path) -> None:
    forwarded: list[str] = []
    resp, _, asked = _proxied(tmp_path, forwarded, silent_reads=2)

    assert resp.status_code == 200, resp.text
    assert len(asked) == 3
    assert forwarded == ["http://hub.local:8421/api/fleet/summary"] * 2


def test_an_unchecked_hub_proxy_fails_as_an_outage_does_while_the_hub_does_not_answer(tmp_path: Path) -> None:
    """An unchecked runner behaves exactly as during an outage: the forward answers the hub's own failure,
    which a route serving from the runner's pin falls back on — not an identity refusal."""
    forwarded: list[str] = []
    down = httpx2.Response(503, json={"detail": "the hub is unreachable"})
    resp, _, _ = _proxied(tmp_path, forwarded, identity=down)

    assert resp.status_code == 503
    assert resp.json()["detail"] == "the hub is unreachable"
    assert forwarded == []


def test_a_hub_proxy_wired_with_an_identity_check_but_no_token_reader_forwards_nothing(tmp_path: Path) -> None:
    forwarded: list[str] = []
    ctx = _ctx(tmp_path, FakeHub(default_runner_id="r1"))
    config = RunnerConfig(root=tmp_path, db_url="sqlite://", hub_url="http://hub.local:8421")

    def handler(request: httpx2.Request) -> httpx2.Response:
        forwarded.append(str(request.url))
        return httpx2.Response(200, json={})

    app = create_runner_app(
        config,
        hub_proxy_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
        hub_retry_clock=no_retry_clock(),
        services={
            ICurrentIdentityVerdict | None: ctx.identity_verdict,
            IIdentityOnContact | None: ProxyIdentityCheck("r1", ctx.identity_verdict, ctx.clock),
        },
    )
    resp = runner_client(app).get("/api/fleet-summary")

    assert resp.status_code == 503
    assert forwarded == []


def test_the_hub_proxy_forwards_nothing_while_the_hub_has_no_identity_read(tmp_path: Path) -> None:
    forwarded: list[str] = []
    resp, _, _ = _proxied(tmp_path, forwarded, identity=httpx2.Response(404, json={"detail": "Not Found"}))

    assert resp.status_code == 503
    assert resp.json()["detail"] == "the hub is unreachable"
    assert forwarded == []


def test_the_hub_proxy_names_the_hubs_typed_refusal_of_the_token_and_forwards_nothing(tmp_path: Path) -> None:
    forwarded: list[str] = []
    refused = httpx2.Response(401, json={"type": RUNNER_IDENTITY, "reason": "revoked", "runner_id": "r1"})
    resp, verdict, _ = _proxied(tmp_path, forwarded, identity=refused)

    assert resp.status_code == 503
    assert resp.json()["detail"] == f"runner_token_refused: the hub refuses this runner's token (revoked); {_RESET}"
    assert forwarded == []
    assert verdict.verdict().state is IdentityState.UNCHECKED


def test_the_hub_proxy_takes_an_untyped_401_for_an_outage(tmp_path: Path) -> None:
    forwarded: list[str] = []
    resp, _, _ = _proxied(tmp_path, forwarded, identity=httpx2.Response(401, text="proxy auth required"))

    assert resp.status_code == 503
    assert resp.json()["detail"] == "the hub is unreachable"
    assert forwarded == []


def test_an_unchecked_hub_proxy_refuses_a_token_naming_another_runner(tmp_path: Path) -> None:
    forwarded: list[str] = []
    resp, _, _ = _proxied(tmp_path, forwarded, identity=_identity("rn_other"))

    assert resp.status_code == 503
    detail = resp.json()["detail"]
    assert detail.startswith("runner_identity_mismatch")
    assert "r1" in detail and "rn_other" in detail
    assert forwarded == []


def test_the_hub_proxy_names_both_runners_and_the_reset_command_while_refusing(tmp_path: Path) -> None:
    verdict = IdentityVerdictHolder(_RESET)
    verdict.record(IdentityState.MISMATCHED, store_runner_id="rn_store", token_runner_id="rn_other", checked_at=_NOW)
    forwarded: list[str] = []
    resp, _, asked = _proxied(tmp_path, forwarded, verdict=verdict)

    assert resp.status_code == 503
    detail = resp.json()["detail"]
    assert (
        detail == f"runner_identity_mismatch: token belongs to runner rn_other, not the configured rn_store; {_RESET}"
    )
    assert (forwarded, asked) == ([], [])


def test_the_hub_proxy_names_the_windows_refusal_while_the_version_is_refused(tmp_path: Path) -> None:
    verdict = IdentityVerdictHolder(_RESET)
    verdict.record(IdentityState.MATCHED, store_runner_id="r1", token_runner_id="r1", checked_at=_NOW)
    verdict.refuse_version(_REFUSAL.detail)
    forwarded: list[str] = []
    resp, _, asked = _proxied(tmp_path, forwarded, verdict=verdict)

    assert resp.status_code == 503
    assert resp.json()["detail"] == f"runner_version_refused: {_REFUSAL.detail}"
    assert (forwarded, asked) == ([], [])


def test_the_hub_proxy_forwards_once_the_loop_matched_without_asking(tmp_path: Path) -> None:
    forwarded: list[str] = []
    matched = IdentityVerdictHolder(_RESET, state=IdentityState.MATCHED)
    resp, _, asked = _proxied(tmp_path, forwarded, verdict=matched)

    assert resp.status_code == 200, resp.text
    assert asked == []


_WRONG = "token-of-another-runner"
_RIGHT = "token-of-the-store-runner"


class _Row:
    """A runner's stored token row, replaced in place as ``runner token set`` replaces it; ``unreadable`` names the
    key generation a row that does not open under the host's key was sealed under."""

    def __init__(self, token: str) -> None:
        self.token = token
        self.at = 1
        self.unreadable: str | None = None

    def replace(self, token: str) -> None:
        self.token = token
        self.at += 1

    def revision(self) -> int | None:
        return self.at

    def stored(self) -> StoredToken:
        if self.unreadable is not None:
            return StoredToken.unreadable(self.unreadable, self.at)
        return StoredToken.opened(self.token, self.at)


class _CountingHub(FakeHub):
    """A hub that counts the identity reads it answers."""

    def __init__(self) -> None:
        super().__init__(default_runner_id="r1")
        self.identity_calls = 0

    def identity(self) -> TokenIdentity | TokenRefusal:
        self.identity_calls += 1
        return super().identity()


def _held(row: _Row) -> HubTokenHolder:
    return held_hub_token(RunnerConfig(root=Path("/h"), db_url="sqlite://"), StoredToken.opened(row.token, row.at), row)


def _started(tmp_path: Path, token: str) -> tuple[LoopContext, FakeHub, _Row]:
    """A runner started on ``token``'s row after its first tick; its hub sees whichever token the held token
    presents."""
    row = _Row(token)
    held = _held(row)
    hub = FakeHub(default_runner_id="r1")
    hub.issued = {_WRONG: "rn_other", _RIGHT: "r1"}
    hub.presents(held)
    ctx = _ctx(tmp_path, hub, hub_token=held)
    _buffer_a_fact(ctx)
    tick(ctx)
    return ctx, hub, row


def test_a_refusing_runner_whose_token_is_replaced_resumes_without_a_restart(tmp_path: Path) -> None:
    ctx, hub, row = _started(tmp_path, _WRONG)
    assert _state(ctx) is IdentityState.MISMATCHED
    assert (hub.registered, hub.push_facts_calls, hub.peek_queue_calls) == ([], [], 0)

    row.replace(_RIGHT)
    with capture_logs() as logs:
        tick(ctx)

    assert hub.token == _RIGHT
    verdict = ctx.identity_verdict.verdict()
    assert (verdict.state, verdict.store_runner_id, verdict.token_runner_id) == (IdentityState.MATCHED, "r1", "r1")
    assert hub.registered != [] and hub.peek_queue_calls > 0
    assert [fact.kind for fact in hub.pushed] == ["lease.minted"]
    assert any(e["event"].startswith("runner token replaced in the host store") for e in logs)
    assert not [e for e in logs if any(_RIGHT in str(v) or _WRONG in str(v) for v in e.values())]
    assert not [e for e in logs if ".env" in str(e)]


def test_a_matched_runner_whose_token_is_replaced_presents_the_new_one_at_its_next_check(tmp_path: Path) -> None:
    ctx, hub, row = _started(tmp_path, _RIGHT)
    assert _state(ctx) is IdentityState.MATCHED

    row.replace(_WRONG)
    tick(ctx)

    assert hub.token == _WRONG
    assert _state(ctx) is IdentityState.MISMATCHED


def test_a_row_at_the_revision_held_is_not_opened_again(tmp_path: Path) -> None:
    ctx, hub, row = _started(tmp_path, _WRONG)
    row.token = _RIGHT  # the same revision: nothing the holder reads moved

    with capture_logs() as logs:
        tick(ctx)

    assert hub.token == _WRONG
    assert _state(ctx) is IdentityState.MISMATCHED
    assert hub.push_facts_calls == []
    assert not [e for e in logs if e["event"].startswith("runner token replaced")]


def test_a_matched_runner_whose_replaced_row_does_not_open_refuses_and_presents_no_token(tmp_path: Path) -> None:
    ctx, hub, row = _started(tmp_path, _RIGHT)
    assert _state(ctx) is IdentityState.MATCHED
    row.replace(_RIGHT)
    row.unreadable = "gen-gone"
    pushed = len(hub.push_facts_calls)

    tick(ctx)

    verdict = ctx.identity_verdict.verdict()
    assert verdict.state is IdentityState.REFUSED
    assert verdict.reason is not None and "gen-gone" in verdict.reason
    assert ctx.hub_token.auth_headers() == {}
    assert len(hub.push_facts_calls) == pushed


def test_a_runner_built_over_an_unreadable_row_refuses_without_asking_the_hub(tmp_path: Path) -> None:
    row = _Row(_RIGHT)
    row.unreadable = "gen-gone"
    held = held_hub_token(RunnerConfig(root=Path("/h"), db_url="sqlite://"), StoredToken.unreadable("gen-gone", 1), row)
    hub = _CountingHub()
    hub.issued = {_RIGHT: "r1"}
    hub.presents(held)
    ctx = _ctx(tmp_path, hub, hub_token=held)

    tick(ctx)

    verdict = ctx.identity_verdict.verdict()
    assert verdict.state is IdentityState.REFUSED
    assert verdict.reason is not None and "gen-gone" in verdict.reason
    assert (hub.identity_calls, hub.registered) == (0, [])

    row.unreadable = None
    row.replace(_RIGHT)
    tick(ctx)

    assert _state(ctx) is IdentityState.MATCHED
    assert hub.registered != []


def test_the_hub_clients_present_the_replaced_token(tmp_path: Path) -> None:
    """The loop's hub client and the hub proxy both present the held token as it stands at each call."""
    config = RunnerConfig(root=tmp_path, db_url="sqlite://", hub_url="http://hub.local:8421", hub_token=_WRONG)
    row = _Row(_WRONG)
    held = _held(row)
    presented: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        presented.append(request.headers.get("Authorization", ""))
        if request.url.path == "/api/fleet/identity":
            return httpx2.Response(200, json={"runner_id": "r1", "runner_name": "runner-local"})
        return httpx2.Response(200, json={"ready": 1, "running": 0, "waiting": 0, "needs": 0})

    transport = httpx2.MockTransport(handler)
    loop_client = HttpHubClient(httpx2.Client(base_url=config.hub_url, transport=transport, auth=HeldTokenAuth(held)))
    app = create_runner_app(
        config,
        hub_proxy_client=httpx2.Client(transport=transport),
        hub_retry_clock=no_retry_clock(),
        services={
            ICurrentIdentityVerdict | None: IdentityVerdictHolder(_RESET, state=IdentityState.MATCHED),
            ICurrentHubToken | None: held,
        },
    )
    row.replace(_RIGHT)
    held.refresh()

    loop_client.identity()
    assert runner_client(app).get("/api/fleet-summary").status_code == 200
    assert presented == [f"Bearer {_RIGHT}", f"Bearer {_RIGHT}"]

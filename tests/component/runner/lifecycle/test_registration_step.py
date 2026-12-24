"""The registration step and the gates it opens — the runner is the one its host file configures, its hub confirms it
at registration and records its name and tenant, and claiming, reaping, resuming and reconciling wait for that."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.support.config_inputs import load_host_config
from tests.support.host_files import TEST_RUNNER_ID, write_minimal_host
from tests.support.liveness_cutoffs import HUNG_AFTER
from tests.support.marks import PNG, mark_reports
from tests.support.runner_fakes import (
    FIXTURE_PROJECT_ID,
    FakeHarness,
    FakeHub,
    FakeProbe,
    FakeProvider,
    SqlAlchemyRunnerStore,
    make_context,
    make_store,
    serving,
    single_workspace,
)
from tests.support.runner_mint import new_mint
from tests.support.runner_units import runner_settings_unit, transactions_over
from tests.support.status_settings import fixed_status_settings
from winter_fleet.foundation.clock import FixedClock, SystemClock
from winter_fleet.foundation.gate_enforceability import UnenforceableGateReason
from winter_fleet.foundation.marks import icon_of
from winter_fleet.foundation.runner_identity_state import IdentityState
from winter_fleet.foundation.settings_record.vocabulary import Change, Entry
from winter_fleet.runner.harness.adapter import WorkerHandle
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.registry import HarnessRegistry
from winter_fleet.runner.hub.client import BindingDeclaration, RegistrationReply, UnenforceableGate
from winter_fleet.runner.hub.identity import RunnerIdentityHolder
from winter_fleet.runner.hub.served_projects import ServedProject, ServedProjectsAnswer
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.lifecycle.registration import Registration
from winter_fleet.runner.loop.context import LoopConfig, LoopContext
from winter_fleet.runner.loop.steps import Fill, Pull, Reap, Resume
from winter_fleet.runner.marks.model import DeclaredMark, MarkSetting
from winter_fleet.runner.settings_reader import RunnerSettingsReader
from winter_fleet.runner.status.view import RunnerStatusService
from winter_fleet.runner.store.internal.settings_store import RunnerSettingsStore

_ANSWERED_AT = datetime(2026, 9, 1, 12, 0, tzinfo=UTC)
_IDLE_HANDLE = WorkerHandle(session_id="sess-idle", pid=100, process_start_time="start-100", pgid=100)


def _ctx(
    db: Path, hub: FakeHub, *, name: str = "r-claude", registered: bool = False, runner_id: str | None = None
) -> LoopContext:
    """A context over the store at ``db``, bound to the configured ``runner_id`` — the runner the hub's token names
    unless a test configures another — its holder seeded from the store's identity row as composition seeds it at
    boot, so a second call over the same file is a restart."""
    configured = runner_id or hub.default_runner_id
    store = make_store(f"sqlite:///{db}", runner_id=configured)
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1"}),
        harness=FakeHarness(handle=_IDLE_HANDLE, verdict=None),
        probe=FakeProbe(alive=set()),
        config=LoopConfig(runner_name=name, bindings=serving(), agents=1, runner_id=configured),
        registered=registered,
    )
    return replace(ctx, identity=RunnerIdentityHolder(store.runner_identity()))


def _status_name(ctx: LoopContext) -> tuple[str | None, str]:
    store = ctx.stores.pause
    summary = RunnerStatusService(
        SystemClock(),
        pause=store,
        daemon_liveness=ctx.host_stores.daemon_liveness,
        lease_record=ctx.stores.lease_record,
        outbound=ctx.stores.outbound,
        environments=ctx.stores.environments,
        asks=ctx.stores.asks,
        takeover=ctx.stores.takeover,
        escalations=ctx.stores.escalations,
        identity=ctx.identity,
        runner_name=ctx.config.runner_name,
        home_workspace=lambda: "ws1",
        settings=fixed_status_settings(bindings=serving(), agents=1),
        hub_url="http://hub.example",
        workspaces=single_workspace(FakeProvider({})),
        harnesses=HarnessRegistry({}),
    ).summary()
    return summary.runner_id, summary.runner_name


def test_a_runner_that_never_registered_claims_nothing_while_the_hub_is_unreachable(tmp_path: Path) -> None:
    hub = FakeHub()
    hub.down = True
    ctx = _ctx(tmp_path / "runner.db", hub)

    Pull(ctx).run()
    Fill(ctx).run()

    assert ctx.identity.current() is None
    assert ctx.stores.identity.runner_identity() is None
    assert hub.peek_queue_calls == 0  # not even a peek before the first registration
    assert _status_name(ctx) == (None, "r-claude")


def test_the_first_registration_records_the_hub_minted_identity_and_opens_the_claim_gate(tmp_path: Path) -> None:
    hub = FakeHub(default_runner_id="rn_minted")
    hub.served_projects = (ServedProject(FIXTURE_PROJECT_ID, project_id=FIXTURE_PROJECT_ID),)
    ctx = _ctx(tmp_path / "runner.db", hub)

    Pull(ctx).run()
    Fill(ctx).run()

    held = ctx.identity.current()
    assert held is not None and (held.runner_id, held.runner_name) == ("rn_minted", "r-claude")
    assert ctx.stores.identity.runner_identity() == held
    assert hub.registered == [("r-claude", "ws1")]
    assert hub.peek_queue_calls == 1


def test_a_registered_runner_keeps_its_identity_and_mirrored_pause_across_a_restart_with_the_hub_unreachable(
    tmp_path: Path,
) -> None:
    hub = FakeHub(default_runner_id="rn_minted")
    hub.paused = True
    Registration(_ctx(tmp_path / "runner.db", hub)).run()

    hub.down = True
    restarted = _ctx(tmp_path / "runner.db", hub)
    Pull(restarted).run()

    held = restarted.identity.current()
    assert held is not None and held.runner_id == "rn_minted"
    assert restarted.stores.pause.hub_paused() is True


@pytest.mark.parametrize("paused", [False, True], ids=["live", "paused"])
def test_a_rename_by_restart_reaches_the_identity_row_the_holder_and_the_status_view(
    tmp_path: Path, paused: bool
) -> None:
    hub = FakeHub(default_runner_id="rn_minted")
    hub.paused = paused
    Registration(_ctx(tmp_path / "runner.db", hub, name="runner-local")).run()

    renamed = _ctx(tmp_path / "runner.db", hub, name="r-claude")
    assert _status_name(renamed) == ("rn_minted", "runner-local")  # the old name until the hub records the new one
    Registration(renamed).run()

    held = renamed.identity.current()
    assert held is not None and (held.runner_id, held.runner_name) == ("rn_minted", "r-claude")
    assert renamed.stores.identity.runner_identity() == held
    assert _status_name(renamed) == ("rn_minted", "r-claude")
    assert renamed.stores.pause.hub_paused() is paused


def test_a_rebuilt_store_records_the_configured_id_again_at_its_next_registration(tmp_path: Path) -> None:
    hub = FakeHub(default_runner_id="rn_minted")
    Registration(_ctx(tmp_path / "first.db", hub)).run()

    rebuilt = _ctx(tmp_path / "rebuilt.db", hub)
    Registration(rebuilt).run()

    held = rebuilt.stores.identity.runner_identity()
    assert held is not None and held.runner_id == "rn_minted"


def test_a_registration_declares_the_bindings_and_subscription_its_config_carries(tmp_path: Path) -> None:
    hub = FakeHub()
    ctx = _ctx(tmp_path / "runner.db", hub)
    bindings = (BindingDeclaration("blizzard", "ws1"), BindingDeclaration("docs", "ws1"))
    ctx = replace(
        ctx, config=replace(ctx.config, bindings=bindings, subscription="anthropic", projects=("blizzard", "docs"))
    )

    Registration(ctx).run()

    assert hub.registered_bindings == [bindings]
    assert hub.registered_subscription == ["anthropic"]
    assert hub.registered_projects == [("blizzard", "docs")]


def test_a_runner_serving_nothing_registers_an_empty_declaration_and_claims_nothing(tmp_path: Path) -> None:
    hub = FakeHub()
    ctx = _ctx(tmp_path / "runner.db", hub)
    ctx = replace(ctx, config=replace(ctx.config, bindings=(), projects=()))

    Pull(ctx).run()
    Fill(ctx).run()

    assert hub.registered_bindings == [()]
    assert hub.registered_projects == [()]
    assert hub.registered_subscription == [None]
    assert hub.claims == []


def test_a_token_the_hub_does_not_hold_registers_nothing_and_claims_nothing(tmp_path: Path) -> None:
    hub = FakeHub(default_runner_id="rn_minted")
    hub.issued.clear()  # the hub's data was reset under the runner
    ctx = _ctx(tmp_path / "runner.db", hub)

    Pull(ctx).run()
    Fill(ctx).run()

    assert ctx.stores.identity.runner_identity() is None
    assert hub.registered == []
    assert hub.peek_queue_calls == 0


def test_the_identity_holds_the_name_the_hub_answers_over_the_one_declared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hub that keeps the name it holds answers that one; the runner records the hub's."""
    hub = FakeHub(default_runner_id="rn_minted")
    declare = hub.register_runner

    def register_held(*args: Any, **kwargs: Any) -> RegistrationReply:
        return replace(declare(*args, **kwargs), runner_name="r-held")

    monkeypatch.setattr(hub, "register_runner", register_held)
    ctx = _ctx(tmp_path / "runner.db", hub, name="r-claude")

    Registration(ctx).run()

    held = ctx.identity.current()
    assert held is not None and (held.runner_id, held.runner_name) == ("rn_minted", "r-held")
    assert ctx.stores.identity.runner_identity() == held


def test_only_an_adopted_identity_or_a_new_name_is_logged_at_info_though_every_tick_registers(
    tmp_path: Path,
) -> None:
    hub = FakeHub(default_runner_id="rn_minted")
    with capture_logs() as logs:
        Registration(_ctx(tmp_path / "runner.db", hub, name="runner-local")).run()
        restarted = _ctx(tmp_path / "runner.db", hub, name="runner-local")
        Registration(restarted).run()
        Registration(restarted).run()
        Registration(_ctx(tmp_path / "runner.db", hub, name="r-claude")).run()

    info = [(e["event"], e.get("was_runner_name"), e.get("runner_name")) for e in logs if e["log_level"] == "info"]
    assert info == [
        ("runner identity recorded", None, "runner-local"),
        ("runner identity recorded", "runner-local", "r-claude"),
    ]


def test_a_reply_naming_another_runner_refuses_and_leaves_the_store_row(tmp_path: Path) -> None:
    hub = FakeHub(default_runner_id="rn_store")
    ctx = _ctx(tmp_path / "runner.db", hub)
    Registration(ctx).run()
    held = ctx.stores.identity.runner_identity()
    hub.issued[hub.token] = "rn_other"
    hub.paused = True

    with capture_logs() as logs:
        Registration(ctx).run()

    assert ctx.stores.identity.runner_identity() == held
    assert ctx.identity.current() == held
    verdict = ctx.identity_verdict.verdict()
    assert (verdict.state, verdict.store_runner_id, verdict.token_runner_id) == (
        IdentityState.MISMATCHED,
        "rn_store",
        "rn_other",
    )
    assert ctx.stores.pause.hub_paused() is False  # the other runner's brake is not mirrored
    warning = next(e for e in logs if e["log_level"] == "warning")
    assert (warning["store_runner_id"], warning["token_runner_id"]) == ("rn_store", "rn_other")
    assert warning["reset_command"] == verdict.reset_command


_NOW = datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC)
_LATER = _NOW + HUNG_AFTER + timedelta(minutes=5)


def _running_lease(store: SqlAlchemyRunnerStore, lease_id: str, chunk_id: str, *, pid: int, env: str) -> None:
    store.record_mint(
        new_mint(
            NewLease(
                lease_id=lease_id,
                chunk_id=chunk_id,
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                created_at=_NOW,
            )
        )
    )
    store.record_spawn(
        lease_id,
        pid=pid,
        process_start_time=f"start-{pid}",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, f"sess-{pid}"),
        spawned_at=_NOW,
    )
    store.record_binding(chunk_id=chunk_id, environment_id=env, workdir=f"/ws/{env}", bound_at=_NOW, workspace_id="ws1")


def test_reap_and_resume_wait_for_the_first_registration_then_proceed(tmp_path: Path) -> None:
    """A store with no identity row, as the identity migration leaves one: whether a lease's route is
    still this runner's is unknowable, so nothing is reaped or abandoned until a registration records
    the id — not even once the hub answers again, since REAP and RESUME tick before PULL registers."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _running_lease(store, "lease_stalled", "ch_1", pid=100, env="e1")
    store.record_heartbeat(lease_id="lease_stalled", beat_at=_NOW)  # stale by _LATER, its worker alive
    _running_lease(store, "lease_marked", "ch_2", pid=200, env="e2")
    store.record_resume_intent(lease_id="lease_marked", marked_at=_NOW)
    hub = FakeHub()  # the hub mints the id the store's leases are keyed to
    hub.ended = {"ch_1"}  # a retry re-reads nothing, so a reap only closes and releases
    hub.not_found = {"ch_2"}  # judged, the marked lease's chunk is gone: an abandon
    probe = FakeProbe(alive={(100, "start-100")})
    ctx = make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1", "e2": "/ws/e2"}),
        harness=FakeHarness(handle=_IDLE_HANDLE, verdict=None),
        probe=probe,
        clock=FixedClock(_LATER),
        registered=False,
    )

    hub.down = True
    Reap(ctx).run()
    Resume(ctx).run()
    Registration(ctx).run()
    hub.down = False
    Reap(ctx).run()
    Resume(ctx).run()

    assert ctx.identity.current() is None
    assert {lease.lease_id for lease in store.list_active_leases()} == {"lease_stalled", "lease_marked"}
    assert (probe.killed, store.resume_intent_lease_ids()) == ([], {"lease_marked"})

    Registration(ctx).run()
    Reap(ctx).run()
    Resume(ctx).run()

    assert probe.killed == [100]
    assert store.list_active_leases() == []
    assert store.resume_intent_lease_ids() == set()


def _refused_registration(store: SqlAlchemyRunnerStore) -> LoopContext:
    """A context over ``store``, its clock past every seeded instant, whose hub refuses the registration
    yet answers chunk reads, each chunk routed to ``rn_minted`` — the id the runner would have learned."""
    hub = FakeHub(default_runner_id="rn_minted")
    hub.issued.clear()
    return make_context(
        store,
        hub=hub,
        provider=FakeProvider({"e1": "/ws/e1", "e2": "/ws/e2"}),
        harness=FakeHarness(handle=_IDLE_HANDLE, verdict=None),
        probe=FakeProbe(alive=set()),
        clock=FixedClock(_LATER),
        registered=False,
    )


def test_pull_abandons_no_lease_and_closes_no_escalation_before_the_first_registration(tmp_path: Path) -> None:
    """Holding no id, the runner would read every route as another runner's."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    _running_lease(store, "lease_live", "ch_1", pid=100, env="e1")
    _running_lease(store, "lease_parked", "ch_2", pid=200, env="e2")
    store.record_closure(
        lease_id="lease_parked", chunk_id="ch_2", node_id="nd_build", reason="escalated", closed_at=_NOW
    )
    ctx = _refused_registration(store)

    Pull(ctx).run()

    assert ctx.identity.current() is None
    assert [lease.lease_id for lease in store.list_active_leases()] == ["lease_live"]
    assert [escalation.chunk_id for escalation in store.open_escalations()] == ["ch_2"]


def test_fill_releases_no_interrupted_claim_before_the_first_registration(tmp_path: Path) -> None:
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW)
    ctx = _refused_registration(store)

    Fill(ctx).run()

    assert [binding.chunk_id for binding in ctx.stores.environments.held_bindings()] == ["ch_1"]


@pytest.mark.parametrize(("declares", "sent"), [(True, ()), (False, None)])
def test_a_runner_of_a_registered_host_sends_no_roster_of_its_own(
    tmp_path: Path, declares: bool, sent: tuple[()] | None
) -> None:
    """A registered host reports the subscriptions it declares itself, so its runners' registrations omit them and
    the hub keeps the host's roster; an unregistered host's runner declares them as before."""
    hub = FakeHub(default_runner_id="rn_minted")
    ctx = _ctx(tmp_path / "runner.db", hub)
    ctx = replace(ctx, config=replace(ctx.config, declares_subscriptions=declares))

    Registration(ctx).run()

    assert hub.registered_subscriptions == [sent]


def test_the_flags_a_registration_reply_carries_are_held_and_a_failed_registration_leaves_them(tmp_path: Path) -> None:
    hub = FakeHub(default_runner_id="rn_minted")
    flag = UnenforceableGate("deliver", UnenforceableGateReason.HUB_EXECUTED)
    hub.unenforceable_gates = (flag,)
    ctx = _ctx(tmp_path / "runner.db", hub)

    Registration(ctx).run()
    assert ctx.hub_version.current().unenforceable_gates == (flag,)

    hub.down = True
    hub.unenforceable_gates = None
    Registration(ctx).run()
    assert ctx.hub_version.current().unenforceable_gates == (flag,)


def _seeding_ctx(tmp_path: Path, hub: FakeHub, runner: str) -> tuple[LoopContext, RunnerSettingsStore]:
    """A context whose registration seeds the settings record from a ``[[runner]]`` carrying ``runner``'s keys."""
    url = f"sqlite:///{tmp_path / 'runner.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"', runner=runner)
    host = load_host_config(tmp_path)
    ctx = _ctx(tmp_path / "runner.db", hub, runner_id=TEST_RUNNER_ID)
    store = RunnerSettingsStore(make_store(url, runner_id=TEST_RUNNER_ID).connections, SystemClock())
    seed = RunnerSettingsReader(host, host.runners[0], store).seeder(store, transactions_over(store))
    return replace(ctx, settings_seed=seed), store


def test_the_first_registration_seeds_the_settings_record_and_a_later_one_writes_nothing(tmp_path: Path) -> None:
    ctx, settings = _seeding_ctx(tmp_path, FakeHub(default_runner_id=TEST_RUNNER_ID), "agents = 3\n")

    Registration(ctx).run()

    assert settings.snapshot().entries["agents"] == Entry(3)
    changes = settings.changes(limit=20)
    assert changes and {change.door for change in changes} == {"seed"}
    revision = settings.snapshot().revision
    Registration(ctx).run()
    assert settings.snapshot().revision == revision
    assert settings.changes(limit=20) == changes


def test_a_registration_over_an_identified_unseeded_record_seeds_around_a_held_entry(tmp_path: Path) -> None:
    hub = FakeHub(default_runner_id=TEST_RUNNER_ID)
    ctx, settings = _seeding_ctx(tmp_path, hub, 'agents = 3\ngates = ["ci"]\n')
    Registration(replace(ctx, settings_seed=None)).run()
    with runner_settings_unit(settings) as tx:
        settings.write(
            Change("edit", sets={"agents": 2}),
            if_match=0,
            validate=lambda _: {},
            door="api",
            actor="test",
            transaction=tx,
        )

    Registration(ctx).run()

    assert settings.snapshot().entries["agents"] == Entry(2)
    assert settings.snapshot().entries["gates"] == Entry(["ci"])


def test_a_refused_seed_is_warned_of_and_leaves_the_rest_of_the_registration(tmp_path: Path) -> None:
    hub = FakeHub(default_runner_id=TEST_RUNNER_ID)
    hub.paused = True
    ctx, settings = _seeding_ctx(tmp_path, hub, 'agents = "invalid"\n')

    with capture_logs() as logs:
        Registration(ctx).run()

    assert settings.snapshot().revision == 0
    assert ctx.stores.identity.runner_identity() is not None
    assert ctx.identity_verdict.matched()
    assert ctx.stores.pause.hub_paused() is True
    assert [e["log_level"] for e in logs if e["event"] == "runner settings seed refused"] == ["warning"]


class _AnswerMarkFails:
    """The identity store, whose served-projects marker write raises after the answer's rows were written in the
    same unit."""

    def __init__(self, store: SqlAlchemyRunnerStore) -> None:
        self._store = store

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)

    def record_projects_answered(self, at: datetime, *, transaction: object = None) -> None:
        raise RuntimeError("crash after the served-projects write")


def test_a_registration_failing_after_its_served_projects_write_leaves_the_stored_answer(tmp_path: Path) -> None:
    hub = FakeHub(default_runner_id="rn_minted")
    first = (ServedProject(FIXTURE_PROJECT_ID, project_id=FIXTURE_PROJECT_ID),)
    hub.served_projects = first
    ctx = replace(_ctx(tmp_path / "runner.db", hub), clock=FixedClock(_ANSWERED_AT))
    Registration(ctx).run()
    assert ctx.stores.served_projects.served_projects_answer() == ServedProjectsAnswer(first, _ANSWERED_AT)

    hub.served_projects = (ServedProject("other"),)
    store = ctx.stores.identity
    assert isinstance(store, SqlAlchemyRunnerStore)
    failing = replace(
        ctx,
        clock=FixedClock(_ANSWERED_AT + timedelta(hours=1)),
        stores=replace(ctx.stores, identity=_AnswerMarkFails(store)),
    )
    with pytest.raises(RuntimeError, match="crash after the served-projects write"):
        Registration(failing).run()

    assert ctx.stores.served_projects.served_projects_answer() == ServedProjectsAnswer(first, _ANSWERED_AT)


def _marked(ctx: LoopContext, mark: MarkSetting) -> LoopContext:
    return replace(ctx, config=replace(ctx.config, mark=mark), marks=mark_reports({"a.png": PNG}))


def test_a_registration_declares_the_runners_mark_and_sends_its_icon_when_asked(tmp_path: Path) -> None:
    hub = FakeHub(default_runner_id="rn_minted")
    ctx = _marked(_ctx(tmp_path / "runner.db", hub), MarkSetting(icon_file="a.png"))

    Registration(ctx).run()
    assert (hub.registered_marks, hub.uploaded_icons) == ([DeclaredMark(icon=icon_of(PNG))], [])

    hub.mark_icon_wanted = icon_of(PNG).digest
    Registration(ctx).run()
    assert hub.uploaded_icons == [("rn_minted", icon_of(PNG))]


def test_a_refused_icon_fails_no_registration_and_leaves_the_brake_mirrored(tmp_path: Path) -> None:
    hub = FakeHub(default_runner_id="rn_minted")
    hub.paused, hub.mark_icon_wanted, hub.icon_upload_refused = True, icon_of(PNG).digest, True
    ctx = _marked(_ctx(tmp_path / "runner.db", hub), MarkSetting(icon_file="a.png"))

    with capture_logs() as logs:
        Registration(ctx).run()

    assert len(hub.uploaded_icons) == 1
    assert ctx.identity.current() is not None
    assert ctx.stores.pause.hub_paused() is True
    assert [log["owner"] for log in logs if log["event"] == "mark not reported"] == ["rn_minted"]


def test_an_unreadable_image_registers_the_runner_without_a_mark(tmp_path: Path) -> None:
    hub = FakeHub(default_runner_id="rn_minted")
    ctx = _marked(_ctx(tmp_path / "runner.db", hub), MarkSetting(icon_file="gone.png"))

    Registration(ctx).run()

    assert hub.registered_marks == [None]
    assert ctx.identity.current() is not None

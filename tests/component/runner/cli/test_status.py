"""``blizzard runner status`` — the machine-local view.

Driven against a live daemon on a real unix socket: a real server, a real store, and
the CLI wired together, doubled only at the hub seam — the verb is a pure client of
the local API and renders fully with the hub unreachable, which a stubbed transport
would assert nothing about."""

from __future__ import annotations

import json
import threading
from collections.abc import Generator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

import click
import httpx2
import pytest
import uvicorn
from click.testing import CliRunner

from tests.support.composed_host import host_get, open_host
from tests.support.config_inputs import load_host_config
from tests.support.host_files import load_runner_config
from tests.support.runner_cli_home import (
    _NOW,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.runner_cli_home
    TWO_RUNNERS,
    _await_socket,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.runner_cli_home
    _edit_host_file,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.runner_cli_home
    _store,  # pyright: ignore[reportPrivateUsage]  # shared test helper, imported from tests.support.runner_cli_home
    host_of,
    init_runner_home,
    registered_store,
    serve_local_api,
)
from tests.support.runner_fakes import SqlAlchemyRunnerStore
from tests.support.runner_mint import new_mint
from tests.support.runner_units import record_served_answer
from tests.support.takeover_unit import record_ask_in_unit, record_local_pause_in_unit, record_takeover_in_unit
from tests.support.worker_http import Bound, bind_local_only
from winter_fleet.foundation.credential_renewal import RenewalFailureReason, RenewalResult
from winter_fleet.runner.app import build_hosted_app
from winter_fleet.runner.cli import runner as runner_group
from winter_fleet.runner.cli.daemon import RunnerDaemon
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.host_config import BuiltRunner
from winter_fleet.runner.hosting.model import HaltedRunner
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.hub.served_projects import ServedProject
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.listeners import Listeners, Uds
from winter_fleet.runner.subscriptions.credential_renewer import RenewalOutcome

pytestmark = [pytest.mark.usefixtures("short_host_sockets"), pytest.mark.usefixtures("hub_without_sign_in")]


def _configure_runner_id(root: Path, runner_id: str) -> None:
    """Point the host file's runner at ``runner_id``, as an operator renames the hub id a runner is configured with."""
    config = load_runner_config(root)
    _edit_host_file(root, f'id = "{config.runner_id}"', f'id = "{runner_id}"')


def _no_hub(*allow_base_urls: str) -> Bound:
    """Fail loudly if the CLI verb reaches for the hub — it must never."""
    return bind_local_only(allow_base_urls=allow_base_urls)


def _screen(output: str) -> list[str]:
    """What `status` prints, less the structured log lines the local API emits when its forward to the hub finds none."""
    return [line for line in output.splitlines() if not line.startswith('{"')]


def test_status_renders_the_full_view_with_the_hub_unreachable(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    bound = _no_hub()
    store = registered_store(root)
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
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
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    store.record_heartbeat(lease_id="lease_1", beat_at=_NOW)
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW)
    record_ask_in_unit(
        store,
        lease_id="lease_1",
        chunk_id="ch_1",
        question_id="qn_1",
        question="which branch?",
        options=["main", "dev"],
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        asked_at=_NOW,
    )

    # A second, already-escalated chunk with its takeover command.
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_2",
                chunk_id="ch_2",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=2,
                # The session stamps — so `status` renders which lineage parked
                # and the resume command an operator can paste lands in its configuration.
                session_name="code",
                resolved_model="opus",
                resolved_effort="high",
                created_at=_NOW,
            )
        )
    )
    store.record_spawn(
        "lease_2",
        pid=200,
        process_start_time="start-200",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-b"),
        spawned_at=_NOW,
    )
    store.record_binding(chunk_id="ch_2", environment_id="e2", workdir="/ws/e2", bound_at=_NOW)
    store.record_closure(
        lease_id="lease_2",
        chunk_id="ch_2",
        node_id="nd_build",
        reason="escalated",
        closed_at=_NOW + timedelta(minutes=1),
    )

    # A third chunk under an open operator takeover — status renders regardless of
    # how the takeover got left open.
    store.record_binding(chunk_id="ch_3", environment_id="e3", workdir="/ws/e3", bound_at=_NOW)
    record_takeover_in_unit(
        store,
        takeover_id="tko_1",
        chunk_id="ch_3",
        lease_id=None,
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-c"),
        workdir="/ws/e3",
        fence_epoch=None,
        opened_at=_NOW + timedelta(minutes=2),
    )

    with serve_local_api(root):
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    out = result.output
    assert "runner runner-local" in out
    assert "running" in out  # not paused
    assert "capacity: 1/1 used" in out  # only lease_1 is active; lease_2 closed
    assert "default (unresolved) -> workspace-local: 1 working" in out
    assert "hub: unreachable" in out  # never synced — honest, not assumed
    assert "held environments (3):" in out
    assert "e1" in out and "e2" in out and "e3" in out
    assert "open asks (1):" in out
    assert "which branch?" in out
    assert "escalations (1):" in out
    assert "ch_2" in out
    # The literal takeover command, carrying the parked session's own configuration
    # rather than whatever a fresh resolution would produce now.
    assert "resume: cd /ws/e2 && claude --resume sess-b --model opus --effort high" in out
    # The wrapped verb leads the raw string, composed from the chunk id and the runner dir alone.
    assert f"takeover: winter runner takeover ch_2 --dir {root}" in out
    assert out.index("takeover: winter runner takeover ch_2") < out.index("resume: cd /ws/e2")
    assert "BLIZZARD_LEASE_TOKEN" not in out
    assert "session=code (opus, high)" in out  # which lineage parked, not just its id
    assert "open takeovers (1):" in out
    assert "chunk ch_3" in out and "takeover=tko_1" in out
    assert "subscriptions (1):" in out
    assert "\nharness telemetry: off\n" in out
    assert "anthropic (anthropic): never sampled" in out


def test_status_renders_empty_sections_on_a_fresh_runner(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    bound = _no_hub()
    with serve_local_api(root):
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    assert "leases (0):" in result.output
    assert "held environments (0):" in result.output
    assert "open asks (0):" in result.output
    assert "escalations (0):" in result.output
    assert "open takeovers (0):" in result.output
    assert "subscriptions (1):" in result.output  # the synthesized legacy anthropic declaration
    assert "never sampled" in result.output
    assert "gates: none" in result.output
    assert "identity: unchecked" in result.output
    assert "REFUSING" not in result.output


def test_status_headline_names_no_tenant_before_a_hub_names_one(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    bound = _no_hub()
    _configure_runner_id(root, "rn_1")
    _store(root).record_runner_identity(RunnerIdentity(runner_id="rn_1", runner_name="r-one", registered_at=_NOW))
    with serve_local_api(root):
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    headline = _screen(result.output)[0]
    assert headline.startswith("runner r-one (rn_1)  workspace="), headline
    assert "tenant=" not in result.output


def test_status_headline_names_the_tenant_beside_the_runner(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    bound = _no_hub()
    _configure_runner_id(root, "rn_1")
    _store(root).record_runner_identity(
        RunnerIdentity(
            runner_id="rn_1", runner_name="r-one", registered_at=_NOW, tenant_id="tn_bravo", tenant_name="bravo"
        )
    )
    with serve_local_api(root):
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    assert _screen(result.output)[0].startswith("runner r-one (rn_1)  tenant=bravo (tn_bravo)  workspace=")


def test_status_names_the_served_projects_unresolved_and_not_yet_answered_with_the_hub_unreachable(
    tmp_path: Path,
) -> None:
    root = init_runner_home(tmp_path)
    _edit_host_file(
        root,
        'projects = [{ project = "default", workspace = "workspace-local" }]',
        'projects = [{ project = "blizzard", workspace = "workspace-local" }, '
        '{ project = "old-slug", workspace = "workspace-local" }, '
        '{ project = "blizzard-context", workspace = "workspace-local" }]',
    )
    bound = _no_hub()
    _configure_runner_id(root, "rn_1")
    store = _store(root)
    store.record_runner_identity(RunnerIdentity(runner_id="rn_1", runner_name="r-one", registered_at=_NOW))
    record_served_answer(
        store, (ServedProject("blizzard", "prj_1", "blizzard", "Blizzard"), ServedProject("old-slug")), at=_NOW
    )
    with serve_local_api(root):
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    assert '  serves: blizzard; unresolved: "old-slug"; not yet answered: "blizzard-context"' in result.output


def test_status_names_two_bindings_resolving_to_one_project_as_not_claiming(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    _edit_host_file(
        root,
        'projects = [{ project = "default", workspace = "workspace-local" }]',
        'projects = [{ project = "blizzard", workspace = "workspace-local" }, '
        '{ project = "old-slug", workspace = "workspace-local" }]',
    )
    bound = _no_hub()
    _configure_runner_id(root, "rn_1")
    store = _store(root)
    store.record_runner_identity(RunnerIdentity(runner_id="rn_1", runner_name="r-one", registered_at=_NOW))
    record_served_answer(
        store,
        (
            ServedProject("blizzard", "prj_1", "blizzard", "Blizzard"),
            ServedProject("old-slug", "prj_1", "blizzard", "Blizzard"),
        ),
        at=_NOW,
    )
    with serve_local_api(root):
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    assert (
        "  NOT CLAIMING: blizzard, old-slug all resolve to project prj_1 — bind each project once"
        in result.output.splitlines()
    )


def test_status_marks_a_fresh_runners_default_not_yet_answered(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    bound = _no_hub()
    with serve_local_api(root):
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    assert '  serves: not yet answered: "default"' in result.output


def test_status_names_both_runners_and_the_reset_command_while_refusing(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    bound = _no_hub()
    with serve_local_api(root, refusing=("rn_store", "rn_other")):
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    refusing = next(line for line in result.output.splitlines() if "REFUSING" in line)
    assert "token belongs to runner rn_other" in refusing
    assert "not the configured rn_store" in refusing
    (hosted,) = load_host_config(root).runners
    assert f"`winter-fleet runner token set --runner {hosted.id}`" in refusing and "`[[runner]] id`" in refusing
    assert "store reset" not in refusing


def test_status_names_the_windows_refusal_while_the_version_is_refused(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    bound = _no_hub()
    with serve_local_api(root, version_refused="upgrade the runner to 0.9 or later"):
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    assert "  REFUSING: upgrade the runner to 0.9 or later" in result.output.splitlines()


def test_status_renders_the_configured_gates_with_the_hub_unreachable(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    _edit_host_file(root, "gates = []", 'gates = ["build", "review"]')
    bound = _no_hub()
    with serve_local_api(root):
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    assert "gates: build, review" in result.output


def test_status_renders_a_miss_reason_for_a_lapsed_subscription(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    bound = _no_hub()
    store = _store(root)
    store.record_external_usage_attempt(
        slug="anthropic",
        sampled_at=_NOW,
        payload=None,
        report_kind="",
        report_payload="",
        miss_reason="credential_lapsed",
    )

    with serve_local_api(root):
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    assert "anthropic (anthropic): miss (credential lapsed: log in again)" in result.output


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (RenewalOutcome(RenewalResult.RENEWED), "renewal: renewed at 2026-07-16T12:00:00+00:00"),
        (
            RenewalOutcome(RenewalResult.FAILED, RenewalFailureReason.TIMED_OUT),
            "renewal: failed (timed out) at 2026-07-16T12:00:00+00:00",
        ),
        (None, "renewal: attempted at 2026-07-16T12:00:00+00:00, outcome not recorded"),
    ],
    ids=["renewed", "failed", "unrecorded"],
)
def test_status_renders_the_newest_renewal_typed_beside_a_successful_sample(
    tmp_path: Path, outcome: RenewalOutcome | None, expected: str
) -> None:
    root = init_runner_home(tmp_path)
    bound = _no_hub()
    store = _store(root)
    store.record_external_usage_attempt(
        slug="anthropic",
        sampled_at=_NOW,
        payload="{}",
        report_kind="external_subscription_usage.sampled",
        report_payload="{}",
    )
    claim_id = store.claim_credential_renewal(slug="anthropic", claimed_at=_NOW)
    if outcome is not None:
        store.record_credential_renewal_outcome(claim_id=claim_id, outcome=outcome, recorded_at=_NOW)

    with serve_local_api(root):
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    assert "anthropic (anthropic): ok, sampled at" in result.output
    assert expected in result.output


def test_status_renders_no_renewal_line_for_a_slug_never_renewed(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    bound = _no_hub()
    _store(root)

    with serve_local_api(root):
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    assert "renewal:" not in result.output


def test_status_omits_an_unheld_pool_slot_from_held_environments(tmp_path: Path) -> None:
    """``GET /api/environments`` carries the whole configured pool; an
    unheld slot must not leak into the CLI's held-environments section."""
    root = init_runner_home(tmp_path)
    _edit_host_file(root, 'envs = ["e1"]', 'envs = ["e1", "e2"]')
    _edit_host_file(root, 'root = ""\nprovider = "winter"', 'root = "/ws"\nprovider = "winter"')
    bound = _no_hub()
    store = registered_store(root)
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW)

    with serve_local_api(root):
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    assert "held environments (1):" in result.output
    assert "e1" in result.output
    assert "e2" not in result.output


def test_status_renders_every_other_section_when_the_trace_status_read_fails(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    bound = _no_hub()
    with serve_local_api(root, trace_status=False):
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    assert "subscriptions (1):" in result.output
    assert "harness telemetry: unavailable — trace status reader not wired" in result.output


def test_status_prints_the_local_pause_reason_on_the_brake_line(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    bound = _no_hub()
    record_local_pause_in_unit(
        registered_store(root),
        paused=True,
        at=_NOW,
        by="usage-limit",
        report_kind="runner.locally_paused",
        report_payload="{}",
        reason="usage limit: claude_code",
    )
    with serve_local_api(root):
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    assert "paused [local] — usage limit: claude_code" in result.output


def _seed_escalation(store: SqlAlchemyRunnerStore, *, reason: str) -> None:
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_9",
                chunk_id="ch_9",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=0,
                created_at=_NOW,
            )
        )
    )
    store.record_closure(lease_id="lease_9", chunk_id="ch_9", node_id="nd_build", reason=reason, closed_at=_NOW)


def _record_daemon_paths(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    paths: list[str] = []
    original = RunnerDaemon.get

    def recording(self: RunnerDaemon, path: str, *, params: dict[str, str] | None = None) -> httpx2.Response:
        paths.append(path)
        return original(self, path, params=params)

    monkeypatch.setattr(RunnerDaemon, "get", recording)
    return paths


def test_status_prints_harness_health_under_a_no_acceptable_harness_escalation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = init_runner_home(tmp_path)
    bound = _no_hub()
    _seed_escalation(registered_store(root), reason="no-acceptable-harness-mint")
    paths = _record_daemon_paths(monkeypatch)

    with serve_local_api(root) as (_, tcp_url):
        (runner,) = httpx2.get(f"{tcp_url}/api/host/runners").json()["items"]
        health = httpx2.get(f"{tcp_url}/runners/{runner['runner_id']}/api/harness-health").json()["items"]
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    assert "/api/harness-health" in paths
    lines = result.output.splitlines()
    block = lines[lines.index("    cause: no-acceptable-harness") :]
    assert health
    for item in health:
        availability = "available" if item["available"] else "unavailable"
        assert f"    harness {item['harness_id']}: {availability}, cause={item['cause'] or 'none'}" in block


def test_status_reads_no_harness_health_without_a_no_acceptable_harness_escalation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = init_runner_home(tmp_path)
    bound = _no_hub()
    _seed_escalation(registered_store(root), reason="escalated")
    paths = _record_daemon_paths(monkeypatch)

    with serve_local_api(root):
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    assert "escalations (1):" in result.output
    assert "/api/harness-health" not in paths
    assert "    harness " not in result.output
    assert "cause:" not in result.output


def test_status_names_a_held_binding_matching_no_workspace(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    bound = _no_hub()
    store = registered_store(root)
    store.record_binding(chunk_id="ch_9", environment_id="e9", workdir="/elsewhere/e9", bound_at=_NOW)
    with serve_local_api(root):
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    assert "held bindings matching no workspace (1):" in result.output
    assert "e9  chunk=ch_9  workdir=/elsewhere/e9" in result.output


@contextmanager
def _serve_host_of_halted_runners(root: Path) -> Generator[Path]:
    """The real host composition over ``root``: each runner its file declares is built or left halted, and the app
    is the one a host with none built serves."""
    config = load_host_config(root, port=0)
    projections = config.projections()
    halted = [p for p in projections if isinstance(p, HaltedRunner)]
    built = [p for p in projections if isinstance(p, BuiltRunner)]
    opened = open_host(config, built, halted=halted)
    host = opened.host
    hosted = build_hosted_app(config.host_view(), opened)
    sockets = host_get(host, Listeners).bound()
    server = uvicorn.Server(uvicorn.Config(hosted.app, log_level="warning"))
    thread = threading.Thread(target=lambda: server.run(sockets=sockets), daemon=True)
    thread.start()
    try:
        _await_socket(config.layout.socket_path)
        yield config.layout.socket_path
    finally:
        server.should_exit = True
        thread.join(timeout=10.0)
        Uds(config.layout.socket_path).unlink()
        hosted.close()
        opened.close()


def test_status_of_a_host_that_built_no_runner_prints_why_each_one_was_left_unbuilt(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    _edit_host_file(root, 'subscription = "anthropic"', 'subscription = "anthropic"\nmax_agents = 3')
    bound = _no_hub()
    with _serve_host_of_halted_runners(root) as socket_path:
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])
        health = httpx2.Client(transport=httpx2.HTTPTransport(uds=str(socket_path)), base_url="http://host")
        served = health.get("/api/health").status_code

    assert served == 200  # the host serves while its only runner is halted
    assert result.exit_code != 0
    assert "serves no runner" in result.output
    assert "runner runner-local" in result.output and "'max_agents' has no home" in result.output


@pytest.mark.parametrize("answered", [404, 500])
def test_status_fails_on_any_runner_read_status_but_the_one_a_runnerless_host_answers(
    answered: int, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Only the 503 of a host that built no runner reads as "serves no runner"; any other refusal surfaces as it is."""
    client = httpx2.Client(
        transport=httpx2.MockTransport(lambda request: httpx2.Response(answered, json={"detail": "refused"})),
        base_url="http://host",
    )

    def reach(cls: type[RunnerDaemon], *_args: object) -> RunnerDaemon:
        return RunnerDaemon("status", client, "host")

    monkeypatch.setattr(RunnerDaemon, "reach", classmethod(reach))

    result = CliRunner().invoke(runner_group, ["status", "--dir", str(tmp_path)])

    assert result.exit_code != 0
    assert result.output == "Error: status: refused\n"


def test_status_selects_a_host_of_ones_runner_by_name_by_id_or_unnamed(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    bound = _no_hub()
    with serve_local_api(root) as (_, tcp_url):
        (runner,) = httpx2.get(f"{tcp_url}/api/host/runners").json()["items"]
        results = [
            bound.runner.invoke(runner_group, ["status", "--dir", str(root), *selector])
            for selector in ([], ["--runner", runner["name"]], ["--runner", runner["runner_id"]])
        ]

    for result in results:
        assert result.exit_code == 0, result.output
    assert _screen(results[1].output) == _screen(results[0].output) == _screen(results[2].output)


def test_an_unmatched_runner_fails_naming_the_hosts_runners(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    bound = _no_hub()
    with serve_local_api(root) as (_, tcp_url):
        (runner,) = httpx2.get(f"{tcp_url}/api/host/runners").json()["items"]
        result = bound.runner.invoke(runner_group, ["pause", "--dir", str(root), "--runner", "nope"])

    assert result.exit_code != 0
    assert "holds no runner 'nope'" in result.output
    assert f"{runner['name']} ({runner['runner_id']}, serving)" in result.output


def test_an_unnamed_runner_on_a_host_of_several_fails_naming_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths: list[str] = []
    host_of(TWO_RUNNERS, monkeypatch, paths)

    result = CliRunner().invoke(runner_group, ["requeue", "ch_1", "--dir", str(tmp_path)])

    assert result.exit_code != 0
    assert "holds several runners" in result.output and "--runner" in result.output
    assert "alpha (rn_a, serving)" in result.output and "beta (rn_b, serving)" in result.output
    assert paths == ["/api/host/runners"]


@pytest.mark.parametrize("selector", ["beta", "rn_b"])
def test_a_named_runner_on_a_host_of_several_is_the_one_addressed(
    selector: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths: list[str] = []
    host_of(TWO_RUNNERS, monkeypatch, paths)

    result = CliRunner().invoke(runner_group, ["start", "--dir", str(tmp_path), "--runner", selector])

    assert result.exit_code == 0, result.output
    assert paths == ["/api/host/runners", "/runners/rn_b/api/runner"]


def test_a_name_shared_by_two_runners_fails_naming_their_ids(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths: list[str] = []
    twins = [{**item, "name": "alpha"} for item in TWO_RUNNERS]
    host_of(twins, monkeypatch, paths)

    result = CliRunner().invoke(runner_group, ["start", "--dir", str(tmp_path), "--runner", "alpha"])

    assert result.exit_code != 0
    assert "matches several runners" in result.output
    assert "rn_a" in result.output and "rn_b" in result.output
    assert paths == ["/api/host/runners"]


def test_status_renders_every_section_with_the_hub_unreachable_and_reports_the_decisions_as_unreachable(
    tmp_path: Path,
) -> None:
    root = init_runner_home(tmp_path)
    bound = _no_hub()
    with serve_local_api(root):
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code == 0, result.output
    assert "gate decisions" in result.output
    assert "open asks (0):" in result.output


def test_status_rejects_a_late_unreadable_answer_without_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = init_runner_home(tmp_path)
    bound = _no_hub()
    original = RunnerDaemon.get_from_host

    def malformed(self: RunnerDaemon, path: str) -> httpx2.Response:
        if path == "/api/host/subscriptions":
            return httpx2.Response(
                200, json={"items": [{"slug": "secret"}]}, request=httpx2.Request("GET", f"http://host{path}")
            )
        return original(self, path)

    monkeypatch.setattr(RunnerDaemon, "get_from_host", malformed)
    with serve_local_api(root) as (socket_path, _):
        result = bound.runner.invoke(runner_group, ["status", "--dir", str(root)])

    assert result.exit_code != 0
    assert result.stdout == ""
    assert "GET /host/subscriptions: unreadable answer" in result.stderr
    assert f"runner at {socket_path}" in result.stderr
    assert "secret" not in result.stderr


@pytest.mark.parametrize(("miss_reason", "expected"), [("future_reason", "future_reason"), ("", ""), (None, "None")])
def test_status_renders_open_and_missing_miss_reasons(tmp_path: Path, miss_reason: str | None, expected: str) -> None:
    from tests.support.worker_http import bind_transport

    root = init_runner_home(tmp_path)
    _store(root).record_external_usage_attempt(
        slug="anthropic",
        sampled_at=_NOW,
        payload=None,
        report_kind="",
        report_payload="",
        miss_reason="credential_lapsed",
    )
    with serve_local_api(root) as (_, tcp_url):

        def answer(request: httpx2.Request) -> httpx2.Response:
            response = httpx2.get(f"{tcp_url}{request.url.raw_path.decode()}")
            if request.url.path == "/api/host/subscriptions":
                body = response.json()
                body["items"][0]["miss_reason"] = miss_reason
                body["items"][0]["condition"] = None
                return httpx2.Response(200, json=body)
            return response

        result = bind_transport(answer).runner.invoke(runner_group, ["status", "--runner-url", "http://runner.test"])

    assert result.exit_code == 0, result.output
    assert f"anthropic (anthropic): miss ({expected})" in result.output


def test_status_omits_ended_lease_even_when_state_is_not_closed(tmp_path: Path) -> None:
    from tests.support.worker_http import bind_transport

    root = init_runner_home(tmp_path)
    store = registered_store(root)
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_ended",
                chunk_id="ch_ended",
                graph_id="gr_1",
                node_id="nd_build",
                node_name="build",
                epoch=1,
                retries_max=0,
                created_at=_NOW,
            )
        )
    )
    with serve_local_api(root) as (_, tcp_url):

        def answer(request: httpx2.Request) -> httpx2.Response:
            response = httpx2.get(f"{tcp_url}{request.url.raw_path.decode()}")
            if request.url.path.endswith("/api/leases"):
                body = response.json()
                body["items"][0]["liveness"] = "ended"
                body["items"][0]["state"] = "running"
                return httpx2.Response(200, json=body)
            return response

        result = bind_transport(answer).runner.invoke(runner_group, ["status", "--runner-url", "http://runner.test"])

    assert result.exit_code == 0, result.output
    assert "leases (0):" in result.output
    assert "lease_ended" not in result.output


# The whole prose of `status`, pinned in two worlds — every section populated with both optional reads answering, and
# both answering non-2xx — so the rendering can be restructured with nothing drifting.
_DECISIONS_BODY = {
    "decisions": [
        {
            "decision_id": "dc_1",
            "chunk_id": "ch_1",
            "node_id": "nd_gate",
            "node_name": "gate",
            "epoch": 1,
            "submitted_at": "2026-07-16T12:00:00Z",
        }
    ]
}


def _seed_full_world(root: Path) -> None:
    store = registered_store(root)
    store.record_mint(
        new_mint(
            NewLease(
                lease_id="lease_1",
                chunk_id="ch_1",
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
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
    )
    store.record_heartbeat(lease_id="lease_1", beat_at=_NOW)
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW)
    record_ask_in_unit(
        store,
        lease_id="lease_1",
        chunk_id="ch_1",
        question_id="qn_1",
        question="which branch?",
        options=["main", "dev"],
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        asked_at=_NOW,
    )
    _seed_escalation(store, reason="no-acceptable-harness-mint")
    store.record_binding(chunk_id="ch_3", environment_id="e3", workdir="/ws/e3", bound_at=_NOW)
    record_takeover_in_unit(
        store,
        takeover_id="tko_1",
        chunk_id="ch_3",
        lease_id=None,
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-c"),
        workdir="/ws/e3",
        fence_epoch=None,
        opened_at=_NOW + timedelta(minutes=2),
    )


def _answer_gate_decisions(monkeypatch: pytest.MonkeyPatch, status_code: int) -> None:
    original = RunnerDaemon.send

    def send(self: RunnerDaemon, method: str, path: str, *, json_body: object | None = None) -> httpx2.Response:
        if path == "/api/gate-decisions":
            return httpx2.Response(status_code, json=_DECISIONS_BODY if status_code == 200 else {})
        return original(self, method, path, json_body=json_body)

    monkeypatch.setattr(RunnerDaemon, "send", send)


def _normalized(output: str, root: Path) -> str:
    return "\n".join(_screen(output)).replace(str(root), "<root>")


def test_status_prose_with_every_section_populated_and_both_optional_reads_answering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = init_runner_home(tmp_path)
    _seed_full_world(root)
    _answer_gate_decisions(monkeypatch, 200)
    with serve_local_api(root):
        result = _no_hub().runner.invoke(runner_group, ["status", "--dir", str(root)])
    assert result.exit_code == 0, result.output
    assert _normalized(result.output, root) == _FULL_PROSE


def test_status_prose_with_both_optional_reads_answering_non_2xx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = init_runner_home(tmp_path)
    _seed_full_world(root)
    _answer_gate_decisions(monkeypatch, 503)
    with serve_local_api(root, trace_status=False):
        result = _no_hub().runner.invoke(runner_group, ["status", "--dir", str(root)])
    assert result.exit_code == 0, result.output
    assert _normalized(result.output, root) == _UNAVAILABLE_PROSE


def test_status_json_with_every_section_populated_and_both_optional_reads_answering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = init_runner_home(tmp_path)
    _seed_full_world(root)
    _answer_gate_decisions(monkeypatch, 200)
    with serve_local_api(root):
        result = _no_hub().runner.invoke(runner_group, ["status", "--json", "--dir", str(root)])
    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    assert body["harness_health"]["state"] == "ok"
    assert {item["harness_id"] for item in body["harness_health"]["answer"]} == {"claude_code", "opencode"}
    assert body["gate_decisions"]["state"] == "ok"
    assert [d["chunk_id"] for d in body["gate_decisions"]["answer"]] == ["ch_1"]
    assert body["traces"]["state"] == "ok"
    assert [e["environment_id"] for e in body["held_environments"]] == ["e1", "e3"]
    assert [a["question_id"] for a in body["open_asks"]] == ["qn_1"]
    assert [t["takeover_id"] for t in body["open_takeovers"]] == ["tko_1"]
    assert body["leases"] == []
    assert len(body["escalations"]) == 1 and len(body["subscriptions"]) == 1
    assert len(body["unmatched_bindings"]) == 2
    assert body["runner"]["runner_id"] == "rn_init1"


def test_status_json_reads_the_optional_sections_unavailable_with_the_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = init_runner_home(tmp_path)
    _answer_gate_decisions(monkeypatch, 503)
    with serve_local_api(root, trace_status=False):
        result = _no_hub().runner.invoke(runner_group, ["status", "--json", "--dir", str(root)])
    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    assert body["traces"] == {
        "state": "unavailable",
        "status": 503,
        "type": None,
        "message": "trace status reader not wired — start via `winter-fleet runner host`",
    }
    assert body["gate_decisions"] == {"state": "unavailable", "status": 503, "type": None, "message": None}
    assert body["harness_health"] == {"state": "not-requested"}
    for section in ("leases", "held_environments", "unmatched_bindings", "open_asks", "escalations", "open_takeovers"):
        assert body[section] == []


def test_status_json_fails_with_one_error_object_and_the_prose_exit_code(tmp_path: Path) -> None:
    root = init_runner_home(tmp_path)
    prose = _no_hub().runner.invoke(runner_group, ["status", "--dir", str(root)])
    result = _no_hub().runner.invoke(runner_group, ["status", "--json", "--dir", str(root)])
    assert result.exit_code == prose.exit_code == 1
    assert json.loads(result.stdout) == {"error": {"message": prose.stderr.removeprefix("Error: ").strip()}}


def test_status_json_fails_on_a_late_unreadable_answer_with_one_error_object(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = init_runner_home(tmp_path)
    original = RunnerDaemon.get_from_host

    def malformed(self: RunnerDaemon, path: str) -> httpx2.Response:
        if path == "/api/host/subscriptions":
            return httpx2.Response(
                200, json={"items": [{"slug": "secret"}]}, request=httpx2.Request("GET", f"http://host{path}")
            )
        return original(self, path)

    monkeypatch.setattr(RunnerDaemon, "get_from_host", malformed)
    with serve_local_api(root):
        result = _no_hub().runner.invoke(runner_group, ["status", "--json", "--dir", str(root)])
    assert result.exit_code == 1
    assert list(json.loads(result.stdout)) == ["error"]
    assert "GET /host/subscriptions: unreadable answer" in json.loads(result.stdout)["error"]["message"]
    assert "secret" not in result.stdout


def test_status_json_fails_on_a_required_read_answering_non_2xx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = init_runner_home(tmp_path)
    original = RunnerDaemon.get

    def refusing(self: RunnerDaemon, path: str, *, params: dict[str, str] | None = None) -> httpx2.Response:
        if path == "/api/leases":
            raise click.ClickException("status: the runner refused /api/leases (503)")
        return original(self, path, params=params)

    monkeypatch.setattr(RunnerDaemon, "get", refusing)
    with serve_local_api(root):
        result = _no_hub().runner.invoke(runner_group, ["status", "--json", "--dir", str(root)])
    assert result.exit_code == 1
    assert json.loads(result.stdout) == {"error": {"message": "status: the runner refused /api/leases (503)"}}


_FULL_PROSE = """runner runner-local (rn_init1)  workspace=workspace-local
  identity: unchecked — waiting for the hub to answer which runner the token belongs to
  running
  throttle: admitting (declining: none)
    floor (anthropic): admit — open
    on_decline: hold; on_usage_limit: hold
  capacity: 1/1 used
    default (unresolved) -> workspace-local: 1 working
  hub: unreachable (last contact never), 2 fact(s) buffered
  last tick: never
  gates: none
  serves: not yet answered: "default"

leases (0):

held environments (2):
  e1  chunk=ch_1  held since 2026-07-16T12:00:00+00:00
  e3  chunk=ch_3  held since 2026-07-16T12:00:00+00:00

held bindings matching no workspace (2):
  e1  chunk=ch_1  workdir=/ws/e1  held since 2026-07-16T12:00:00+00:00
  e3  chunk=ch_3  workdir=/ws/e3  held since 2026-07-16T12:00:00+00:00

open asks (1):
  qn_1  (chunk ch_1): which branch?  [main|dev]

gate decisions (1):
  chunk=ch_1  node=gate  parked at 2026-07-16T12:00:00Z

escalations (1):
  chunk ch_9  node=nd_build  since 2026-07-16T12:00:00+00:00
    resume: 
    cause: no-acceptable-harness
    harness claude_code: available, cause=none
    harness opencode: available, cause=none

open takeovers (1):
  chunk ch_3  takeover=tko_1  held since 2026-07-16T12:02:00+00:00

subscriptions (1):
  anthropic (anthropic): never sampled

harness telemetry: off"""

_UNAVAILABLE_PROSE = """runner runner-local (rn_init1)  workspace=workspace-local
  identity: unchecked — waiting for the hub to answer which runner the token belongs to
  running
  throttle: admitting (declining: none)
    floor (anthropic): admit — open
    on_decline: hold; on_usage_limit: hold
  capacity: 1/1 used
    default (unresolved) -> workspace-local: 1 working
  hub: unreachable (last contact never), 2 fact(s) buffered
  last tick: never
  gates: none
  serves: not yet answered: "default"

leases (0):

held environments (2):
  e1  chunk=ch_1  held since 2026-07-16T12:00:00+00:00
  e3  chunk=ch_3  held since 2026-07-16T12:00:00+00:00

held bindings matching no workspace (2):
  e1  chunk=ch_1  workdir=/ws/e1  held since 2026-07-16T12:00:00+00:00
  e3  chunk=ch_3  workdir=/ws/e3  held since 2026-07-16T12:00:00+00:00

open asks (1):
  qn_1  (chunk ch_1): which branch?  [main|dev]

gate decisions: unavailable — HTTP 503

escalations (1):
  chunk ch_9  node=nd_build  since 2026-07-16T12:00:00+00:00
    resume: 
    cause: no-acceptable-harness
    harness claude_code: available, cause=none
    harness opencode: available, cause=none

open takeovers (1):
  chunk ch_3  takeover=tko_1  held since 2026-07-16T12:02:00+00:00

subscriptions (1):
  anthropic (anthropic): never sampled

harness telemetry: unavailable — trace status reader not wired — start via `winter-fleet runner host`"""

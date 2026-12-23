"""Composition-root threading (``bzh:dependency-injection``) —.

Each case pins one ``RunnerConfig`` key reaching the collaborator built from it: an
unthreaded key is read from the operator's toml and dropped, which no other tier sees.
Both roots that build a ``ClaudeCodeAdapter`` are covered.
"""

from __future__ import annotations

import json
import shlex
import threading
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock

import httpx2
import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import Engine

import winter_fleet.runner.app as runner_app
import winter_fleet.runner.composition as composition
import winter_fleet.runner.host_records_live as host_records_live
import winter_fleet.runner.loop_wiring as loop_wiring
from tests.support import composed_host
from tests.support.composed_host import host_get, host_runners
from tests.support.config_inputs import create_runner_app
from tests.support.harness_sections import sections
from tests.support.host_files import (
    TEST_WORKSPACE_ID,
    host_config_of,
    load_runner_config,
    one_workspace,
    write_minimal_host,
)
from tests.support.host_runner_graph import FakeResume, FakeRunner, FakeWiring, Journal
from tests.support.liveness_cutoffs import HUNG_AFTER
from tests.support.loop_roots import loop_context_of, stepper_of
from tests.support.runner_client import runner_client, runner_service
from tests.support.runner_fakes import (
    FIXTURE_RUNNER_ID,
    FakeHarness,
    FakeHub,
    FakeProbe,
    loop_context,
    loop_graph,
    make_host_stores,
    make_store,
    make_stores,
    migrated_store_at,
)
from tests.support.runner_mint import new_mint
from tests.support.scaffolding import InMemoryTraceExporter
from tests.support.standalone import (
    held_host_config,
    hosted_app,
    open_standalone_of,
    standalone_child,
    standalone_of,
    standalone_runner,
)
from winter_fleet.foundation.clock import FixedClock, IClock, SystemClock, SystemMonotonicClock
from winter_fleet.foundation.credential_renewal import RenewalResult
from winter_fleet.foundation.platform_tracing.handle import IPlatformTracing, build_platform_tracing
from winter_fleet.foundation.registry.scopes import OwnedChild
from winter_fleet.foundation.trace_export.exporter import ITraceExporter
from winter_fleet.foundation.trace_spans import FinishedSpan
from winter_fleet.runner.app import HostedApp, build_hosted_app, build_hosted_app_over_process
from winter_fleet.runner.composition import (
    HostProcess,
    RunnerCompose,
    SpawnerExecutor,
)
from winter_fleet.runner.config import (
    ConfigError,
    RunnerConfig,
    SubscriptionDeclaration,
)
from winter_fleet.runner.environments.internal.basic_provider import BasicWorkspaceProvider
from winter_fleet.runner.environments.provider import WorkspaceRepo
from winter_fleet.runner.environments.workspaces import HostWorkspaces
from winter_fleet.runner.events.broker import EventBroker
from winter_fleet.runner.events.publisher import IRunnerEventPublisher
from winter_fleet.runner.harness.adapter import AcquiredEnvironment, WorkerHandle, WorkerPreamble
from winter_fleet.runner.harness.autonomy import Autonomy
from winter_fleet.runner.harness.claude_code.adapter import ClaudeCodeAdapter
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID, ClaudeCodeSection
from winter_fleet.runner.harness.harness_set import HarnessAssemblyKey, HarnessSets
from winter_fleet.runner.harness.health_cache import HarnessHealthCache, IReadHarnessHealth
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.opencode.adapter import OpenCodeAdapter
from winter_fleet.runner.harness.opencode.section import OPENCODE_HARNESS_ID, OpenCodeSection
from winter_fleet.runner.harness.registry import HarnessBinding, HarnessRegistry
from winter_fleet.runner.harness.spawn_cwd import SpawnCwd
from winter_fleet.runner.harness.wiring import first_bindings, publish_harness_bundle
from winter_fleet.runner.host_config import BuiltRunner
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.host_root import HostRoot
from winter_fleet.runner.hosting.model import (
    RunnerProcess,
)
from winter_fleet.runner.hosting.reconcile import (
    HostRunnerSet,
    LiveRunner,
)
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.hub.internal.http_hub import RunnerIdentityTransport
from winter_fleet.runner.leases.asks import AskService
from winter_fleet.runner.leases.model import NewLease
from winter_fleet.runner.lifecycle.node_defaults import RunnerNodeDefaults
from winter_fleet.runner.loop.context import LoopContext
from winter_fleet.runner.loop.host_tick import HostTickInForce
from winter_fleet.runner.loop.tick import tick
from winter_fleet.runner.loop.wake import WakeSignal
from winter_fleet.runner.loop_wiring import LoopContextFactory, PeriodicDriver, ResumeMarking
from winter_fleet.runner.process.internal.linux_process_probe import LinuxProcessProbe
from winter_fleet.runner.stores import HostStores, RunnerReadStores, RunnerStores
from winter_fleet.runner.subscriptions.credential_renewer import RenewalOutcome
from winter_fleet.runner.subscriptions.internal.anthropic_subscription_sampler import AnthropicSubscriptionSampler
from winter_fleet.runner.subscriptions.internal.openai_credential_renewer import OpenAICredentialRenewer
from winter_fleet.runner.subscriptions.internal.openai_subscription_sampler import OpenAISubscriptionSampler
from winter_fleet.runner.subscriptions.internal.usage_http_client import LazyUsageHttpClient
from winter_fleet.runner.subscriptions.subscription_sampler import PROVIDER_ANTHROPIC, PROVIDER_OPENAI
from winter_fleet.runner.throttle.floor import FloorTiming
from winter_fleet.runner.throttle.pause import PauseService
from winter_fleet.runner.throttle.resample import FloorResampleTriggers
from winter_fleet.runner.tracing.bounded_export import BoundedTraceExporter
from winter_fleet.runner.tracing.config import RunnerTracingConfig
from winter_fleet.runner.tracing.runner_export import RunnerTraceExport
from winter_fleet.runner.tracing.sweep import LeaseTraceSweep
from winter_fleet.runner.transcripts.transcript_pump import TranscriptPump

pytestmark = pytest.mark.usefixtures("hub_without_sign_in")

_NO_HARNESSES = HarnessRegistry({})
_NOW = datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _migrated_default_store(tmp_path: Path) -> None:
    """Every graph a case builds over ``HostLayout(tmp_path).default_db_url`` boots over a migrated store."""
    migrated_store_at(HostLayout(tmp_path).default_db_url)


def test_runner_node_defaults_reach_the_loop_from_host_toml(tmp_path: Path) -> None:
    write_minimal_host(
        tmp_path,
        runner="[runner.node_defaults]\nretries_max = 0\nchecks_timeout_seconds = 37\ntime_limit_seconds = 41\nnudges = 4",
    )
    with loop_context(load_runner_config(tmp_path)) as loop:
        assert loop.config.node_defaults == RunnerNodeDefaults(0, 37, 41, 4)


def test_the_overload_backoff_reaches_the_loop_from_host_toml(tmp_path: Path) -> None:
    write_minimal_host(
        tmp_path,
        runner="[runner.overload]\nbackoff_base_seconds = 7\nbackoff_cap_seconds = 70\nattempts = 3",
    )
    with loop_context(load_runner_config(tmp_path)) as loop:
        assert loop.config.overload_backoff_base_seconds == 7
        assert loop.config.overload_backoff_cap_seconds == 70
        assert loop.config.overload_attempts == 3


def test_basic_provider_wired_with_shared_absolute_root_and_capacity(tmp_path: Path) -> None:
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        workspaces=one_workspace(
            provider="basic", root="scratch", repos=(WorkspaceRepo("toy", "file:///tmp/toy.git"),), max_environments=3
        ),
    )
    hosted_app(config)
    with loop_context(config) as loop:
        provider = loop.workspaces.provider(TEST_WORKSPACE_ID)
        assert isinstance(provider, BasicWorkspaceProvider)
        assert provider.capacity() == 3
        assert loop.workspaces.spawn_root(TEST_WORKSPACE_ID) == ""
        assert loop.usage.workspaces is loop.workspaces
        assert provider.root == tmp_path / "scratch"
        assert SpawnCwd.of_session(
            loop.workspaces.spawn_root(TEST_WORKSPACE_ID), str(tmp_path / "scratch" / "chunk")
        ) == str(tmp_path / "scratch" / "chunk")


def test_basic_default_root_is_shared_with_transcript_usage(tmp_path: Path) -> None:
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        workspaces=one_workspace(provider="basic", repos=(WorkspaceRepo("toy", "file:///tmp/toy.git"),)),
    )

    with loop_context(config) as loop:
        assert loop.workspaces.spawn_root(TEST_WORKSPACE_ID) == ""
        assert loop.usage.workspaces is loop.workspaces


def _seeded_running_lease_store(tmp_path: Path):
    """A store holding one live, session-bearing build lease — the shape both restart-resume
    hooks mark, seeded exactly as ``tests/unit/runner/loop/test_restart_resume.py`` does."""
    store = make_store(f"sqlite:///{tmp_path / 'runner.db'}")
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
    store.record_binding(chunk_id="ch_1", environment_id="e1", workdir="/ws/e1", bound_at=_NOW)
    return store


def test_loop_wiring_threads_worker_env_passthrough_into_the_adapter(tmp_path: Path) -> None:
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        workspaces=one_workspace(root=str(tmp_path / "workspace")),
        worker_env_passthrough=("MY_HARNESS_QUIRK", "ANOTHER_VAR"),
    )

    with loop_context(config) as ctx:
        harness = ctx.harnesses.lifecycle(CLAUDE_CODE_HARNESS_ID)

        assert isinstance(harness, ClaudeCodeAdapter)
        assert harness.worker_env.passthrough == ("MY_HARNESS_QUIRK", "ANOTHER_VAR")


def test_loop_wiring_threads_a_declarations_credentials_path_and_cadence_into_its_sampler(tmp_path: Path) -> None:
    """An unthreaded override leaves every daemon this root builds reading the sampler's own default credentials
    path and reaching the real Anthropic endpoint. The sampler is a separate seam from the harness adapter —
    selected from the subscription the runner names, keyed by slug. The declaration's own
    ``sample_interval_seconds`` is the cadence the host's per-slug gate reads (``ExternalUsageSamplePass``)."""
    scratch = str(tmp_path / "scratch-credentials.json")
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        workspaces=one_workspace(root=str(tmp_path / "workspace")),
        subscriptions=(
            SubscriptionDeclaration(
                slug="anthropic",
                name="Anthropic",
                provider=PROVIDER_ANTHROPIC,
                credentials_path=scratch,
                sample_interval_seconds=123,
            ),
        ),
    )

    with loop_graph(config) as graph:
        ctx = loop_context_of(graph, config, FakeHub())
        assert isinstance(ctx.harnesses.lifecycle(CLAUDE_CODE_HARNESS_ID), ClaudeCodeAdapter)
        assert [s.slug for s in ctx.subscriptions] == ["anthropic"]
        assert ctx.subscriptions[0].sample_interval_seconds == 123
        sampling = graph.host_get(HostTickInForce[SubscriptionDeclaration]).current().external_usage_sample
        assert sampling is not None
        (sampled,) = sampling.subscriptions
        assert sampled.sample_interval_seconds == 123
        assert isinstance(sampled.sampler, AnthropicSubscriptionSampler)
        assert sampled.sampler.credentials_path == scratch


def test_loop_wiring_threads_a_declarations_floor_durations_to_the_gate_and_the_resample(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    triggered: list[Mapping[str, FloorTiming]] = []

    def recording_triggers(usage_limits: Any, attempts: Any, timings: Mapping[str, FloorTiming]) -> Any:
        triggered.append(timings)
        return FloorResampleTriggers(usage_limits, attempts, timings)

    monkeypatch.setattr(host_records_live, "FloorResampleTriggers", recording_triggers)
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        workspaces=one_workspace(root=str(tmp_path / "workspace")),
        subscriptions=(
            SubscriptionDeclaration(
                slug="anthropic",
                name="Anthropic",
                provider=PROVIDER_ANTHROPIC,
                unconfirmed_grace_seconds=91,
                assumed_reset_seconds=47,
            ),
        ),
    )

    with loop_graph(config) as graph:
        (read_by_gate,) = loop_context_of(graph, config, FakeHub()).subscriptions
        assert (read_by_gate.unconfirmed_grace_seconds, read_by_gate.assumed_reset_seconds) == (91, 47)
        assert graph.host_get(HostTickInForce[SubscriptionDeclaration]).current().external_usage_sample is not None
        assert triggered[-1] == {
            "anthropic": FloorTiming(unconfirmed_grace=timedelta(seconds=91), assumed_reset=timedelta(seconds=47))
        }


def test_a_runner_naming_no_subscription_builds_no_sampler_and_registers_an_empty_roster(tmp_path: Path) -> None:
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        workspaces=one_workspace(root=str(tmp_path / "workspace")),
    )

    with loop_context(config) as ctx:
        assert ctx.subscriptions == ()
        assert ctx.config.subscription is None


def test_the_hosts_declared_subscriptions_share_one_host_owned_http_client(tmp_path: Path) -> None:
    """The laziness invariant ("a sampler that never samples opens no pool") lives at the
    host's composition: every declared subscription's sampler draws
    from the *same* shared client, not one each."""
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        workspaces=one_workspace(root=str(tmp_path / "workspace")),
        subscriptions=(
            SubscriptionDeclaration(slug="anthropic", name="Anthropic", provider=PROVIDER_ANTHROPIC),
            SubscriptionDeclaration(slug="codex", name="Codex", provider=PROVIDER_OPENAI),
        ),
    )

    with loop_graph(config) as graph:
        sampling = graph.host_get(HostTickInForce[SubscriptionDeclaration]).current().external_usage_sample
        assert sampling is not None
        assert [s.slug for s in sampling.subscriptions] == ["anthropic", "codex"]
        first_sampler, second_sampler = (s.sampler for s in sampling.subscriptions)
        assert isinstance(first_sampler, AnthropicSubscriptionSampler)
        assert isinstance(second_sampler, OpenAISubscriptionSampler)
        assert first_sampler.http_client is graph.host_get(LazyUsageHttpClient)
        assert second_sampler.http_client is graph.host_get(LazyUsageHttpClient)


def test_a_tick_with_an_openai_subscription_never_invokes_a_renewer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Renewal is composed into the host's own pass, never the tick: a whole tick over an
    ``openai`` declaration neither samples it nor reaches either half of the renewer seam."""
    calls: list[str] = []

    def _due(self: OpenAICredentialRenewer) -> bool:
        calls.append("renewal_due")
        return True

    def _renew(self: OpenAICredentialRenewer) -> RenewalOutcome:
        calls.append("renew")
        return RenewalOutcome(RenewalResult.RENEWED)

    monkeypatch.setattr(OpenAICredentialRenewer, "renewal_due", _due)
    monkeypatch.setattr(OpenAICredentialRenewer, "renew", _renew)
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        workspaces=one_workspace(root=str(tmp_path / "workspace")),
        subscriptions=(
            SubscriptionDeclaration(
                slug="codex", name="Codex", provider=PROVIDER_OPENAI, credentials_path=str(tmp_path / "auth.json")
            ),
        ),
    )
    config.data_dir.mkdir(parents=True, exist_ok=True)
    make_store(config.db_url)  # schema only; the graph opens its own engine over it

    with loop_graph(config) as graph:
        ctx = loop_context_of(graph, config, FakeHub())
        tick(ctx)
        assert (
            graph.host_get(HostStores).external_usage.last_external_usage_attempt_at("codex") is None
        )  # sampling is the host's
        assert (
            graph.host_get(HostTickInForce[SubscriptionDeclaration]).current().credential_renewal is not None
        )  # composed for `runner host` alone

    assert calls == []


def test_no_renewal_pass_is_composed_when_no_provider_binds_a_renewer(tmp_path: Path) -> None:
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        subscriptions=(SubscriptionDeclaration(slug="mystery", name="Mystery", provider="some-unshipped-provider"),),
    )

    with loop_graph(config) as graph:
        assert graph.host_get(HostTickInForce[SubscriptionDeclaration]).current().credential_renewal is None


def test_the_hosts_usage_http_client_is_not_built_merely_by_composing_the_host(tmp_path: Path) -> None:
    """No declared subscription ever samples in this test — composing the host alone
    must open no real connection pool; only calling the provider
    builds one."""
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        workspaces=one_workspace(root=str(tmp_path / "workspace")),
    )

    with loop_graph(config) as graph:
        assert isinstance(graph.host_get(LazyUsageHttpClient), LazyUsageHttpClient)
        assert graph.host_get(LazyUsageHttpClient).built_client is None


def test_the_hosts_usage_http_client_owner_closes_a_client_it_actually_built(tmp_path: Path) -> None:
    """Closing the host's shared client closes the real ``httpx2.Client`` a sampler built."""
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        workspaces=one_workspace(root=str(tmp_path / "workspace")),
    )

    with loop_graph(config) as graph:
        client = graph.host_get(LazyUsageHttpClient)()
        assert not client.is_closed

        graph.host_get(LazyUsageHttpClient).close()

        assert client.is_closed


def test_loop_wiring_threads_the_worker_settings_path_and_permission_mode(tmp_path: Path) -> None:
    """The configured worker settings path and permission mode reach the Claude Code adapter."""
    settings = str(tmp_path / "worker-settings.json")
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        workspaces=one_workspace(root=str(tmp_path / "workspace")),
        harness_sections=sections(ClaudeCodeSection(worker_settings_path=settings, permission_mode="acceptEdits")),
    )

    with loop_context(config) as ctx:
        harness = ctx.harnesses.lifecycle(CLAUDE_CODE_HARNESS_ID)

        assert isinstance(harness, ClaudeCodeAdapter)
        assert harness.settings_path == settings
        assert harness.permission_override == "acceptEdits"


def test_process_graph_delivers_the_published_snapshot_to_the_claude_code_adapter(tmp_path: Path) -> None:
    """The snapshot's real (resolved) path, never the ``current`` symlink, reaches the adapter."""
    bundle = tmp_path / "bundle"
    (bundle / "claude-code").mkdir(parents=True)
    (bundle / "claude-code" / "mcp.json").write_text("{}")
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        workspaces=one_workspace(root=str(tmp_path / "workspace")),
        harness_sections=sections(ClaudeCodeSection(worker_settings_path=str(tmp_path / "worker-settings.json"))),
    )
    snapshot = publish_harness_bundle(bundle, tmp_path, selection=first_bindings())

    graph = standalone_runner(config, bundle=snapshot, runner_id=FIXTURE_RUNNER_ID)
    try:
        adapter = graph.get(HarnessSets).current.registry.lifecycle(CLAUDE_CODE_HARNESS_ID)
        assert isinstance(adapter, ClaudeCodeAdapter)
        argv = adapter.settings_args()
    finally:
        graph.close()

    effective = snapshot.path.resolve() / "claude-code"
    assert argv == ["--settings", str(effective / "settings.json"), f"--mcp-config={effective / 'mcp.json'}"]


@pytest.mark.parametrize("autonomy", list(Autonomy))
def test_registry_threads_the_autonomy_to_both_bindings(tmp_path: Path, autonomy: Autonomy) -> None:
    """The constructor path is the only way ``autonomy`` reaches a binding."""
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        workspaces=one_workspace(root=str(tmp_path / "workspace")),
        autonomy=autonomy,
    )

    with loop_context(config) as ctx:
        claude = ctx.harnesses.lifecycle(CLAUDE_CODE_HARNESS_ID)
        opencode = ctx.harnesses.lifecycle(OPENCODE_HARNESS_ID)

        assert isinstance(claude, ClaudeCodeAdapter)
        assert isinstance(opencode, OpenCodeAdapter)
        assert claude.autonomy is autonomy
        assert opencode.autonomy is autonomy


def test_hosted_app_threads_the_worker_settings_path_and_permission_mode(tmp_path: Path) -> None:
    """The hosted app builds its own adapter, and the takeover command it composes
    asserts the permission mode — a second threading of the same two keys,
    which the loop's own root does not cover."""
    settings = str(tmp_path / "worker-settings.json")
    write_minimal_host(
        tmp_path, runner=f'worker_settings_path = "{settings}"\nharness_permission_mode = "acceptEdits"\n'
    )

    app = hosted_app(load_runner_config(tmp_path)).app

    harness = runner_service(app, HarnessSets).current.registry.lifecycle(CLAUDE_CODE_HARNESS_ID)
    assert isinstance(harness, ClaudeCodeAdapter)
    assert harness.settings_path == settings
    assert " --permission-mode acceptEdits" in harness.resume_command("/w", "s-1", attended=True)


def test_loop_wiring_threads_runner_dir_from_the_resolved_root(tmp_path: Path) -> None:
    """The wrapped takeover command needs ``LoopConfig.runner_dir`` to
    mirror ``RunnerConfig``'s resolved ``root``. Routed through ``load_runner_config()``
    with an un-resolved ``..``-bearing path, since a bare ``tmp_path`` already resolves."""
    real_root = tmp_path / "runner"
    real_root.mkdir()
    write_minimal_host(real_root)
    unresolved_root = tmp_path / "nested" / ".." / "runner"

    config = load_runner_config(unresolved_root)
    migrated_store_at(config.db_url)
    with loop_context(config) as ctx:
        assert ".." not in ctx.config.runner_dir
        assert ctx.config.runner_dir == str(real_root.resolve())


def test_the_loop_context_defaults_to_no_broker(tmp_path: Path) -> None:
    """A loop-only caller (``winter-fleet runner tick``) threads no
    broker, so its ``LoopContext`` publishes nothing — the disposition for the
    host-free/export app and every other path with no stream to feed."""
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)

    with loop_context(config) as ctx:
        assert ctx.events is None


def test_the_host_broker_reaches_the_loop_context(tmp_path: Path) -> None:
    """The ``host`` verb's one broker reaches ``LoopContext`` — the
    seam's publish call sites read off."""
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    broker = EventBroker()

    with loop_context(config, broker=broker) as ctx:
        assert ctx.events is not None
        ctx.events.publish_fact_changed(seq=1, kind="event.recorded", chunk_id=None, lease_id=None)
    assert [json.loads(e.data)["runner_id"] for e in broker.snapshot()] == [FIXTURE_RUNNER_ID]


def test_context_health_is_the_graphs_own_cache(tmp_path: Path) -> None:
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        workspaces=one_workspace(root=str(tmp_path / "workspace")),
    )

    with loop_graph(config) as graph:
        ctx = loop_context_of(graph, config, FakeHub())
        assert ctx.harness_health is graph.get(HarnessSets).current.health


def test_hosted_app_threads_the_broker_into_create_apps_seam_list(tmp_path: Path) -> None:
    """The ``host`` verb's broker reaches the served app's host scope, which the stream route
    (``src/winter_fleet/runner/api/events.py``) resolves it from."""
    write_minimal_host(tmp_path)
    broker = EventBroker()

    app = hosted_app(load_runner_config(tmp_path), events=broker).app

    assert app.state.host_resolver.get(EventBroker | None) is broker


def _first_health(hosted: HostedApp) -> HarnessHealthCache:
    """The harness health of the first runner ``hosted`` serves, as its child holds it."""
    child = hosted.runners.live()[0].child
    assert child is not None
    return child.resolver.get(HarnessSets).current.health


def test_hosted_app_reads_health_from_its_initial_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The served read seam initially delegates to the exposed boot cache."""
    write_minimal_host(tmp_path)

    hosted = hosted_app(load_runner_config(tmp_path))

    try:
        result = Mock()
        monkeypatch.setattr(_first_health(hosted), "get", Mock(return_value=result))
        assert runner_service(hosted.app, IReadHarnessHealth).get(CLAUDE_CODE_HARNESS_ID) is result
    finally:
        hosted.close()


def test_tick_once_over_a_supplied_graph_traces_through_it_and_leaves_it_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A driver of repeated ticks hands one runner child in: its platform tracer reaches the tick's context, its
    hub client is instrumented, and the tick does not close it."""
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        hub_url="http://hub.test:8421",
    )
    opened = open_standalone_of(config, runner_id=FIXTURE_RUNNER_ID)
    (child,) = opened.children
    ticked: list[object] = []
    instrumented: list[httpx2.Client | httpx2.AsyncClient] = []

    def recording_tick(ctx: LoopContext) -> None:
        ticked.append(ctx.tracer)

    monkeypatch.setattr(loop_wiring, "tick", recording_tick)
    monkeypatch.setattr(host_get(opened.host, IPlatformTracing), "instrument_client", instrumented.append)
    try:
        loop_wiring.tick_once(child)
        loop_wiring.tick_once(child)
        assert ticked == [host_get(opened.host, IPlatformTracing).tracer] * 2
        # The child's one stepper serves both ticks, so its context and hub client are reused.
        assert len(instrumented) == 1
        for client in instrumented:
            assert type(client) is httpx2.Client
            assert client.base_url == httpx2.URL(config.hub_url)
        assert child.resolver.get(SpawnerExecutor).submit(lambda: "open").result() == "open"
    finally:
        opened.close()


def test_periodic_driver_instruments_its_own_hub_client_before_ticking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The loop thread's hub client is handed to the graph's platform tracing before the first tick."""
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        hub_url="http://hub.test:8421",
    )
    graph = standalone_runner(config, runner_id=FIXTURE_RUNNER_ID)
    ticked = threading.Event()
    instrumented: list[httpx2.Client | httpx2.AsyncClient] = []

    def signalling_tick(ctx: LoopContext) -> None:
        ticked.set()

    monkeypatch.setattr(loop_wiring, "tick", signalling_tick)
    monkeypatch.setattr(graph.host_get(IPlatformTracing), "instrument_client", instrumented.append)
    stepper = stepper_of(graph, config)
    try:
        driver = PeriodicDriver(stepper, interval=lambda: 30.0, signal=WakeSignal(), clock=SystemMonotonicClock())
        driver.start()
        assert ticked.wait(10)
        driver.stop()
        stepper.close()
        assert len(instrumented) == 1
        assert type(instrumented[0]) is httpx2.Client
        assert instrumented[0].base_url == httpx2.URL(config.hub_url)
    finally:
        graph.close()


class _HubCallingBackfill:
    """Stands in for the transcript backfill: each verb makes one lease-path hub call through the
    context it was handed, so the test sees whether that context's hub forwards."""

    def __init__(self, ctx: LoopContext, pump: TranscriptPump) -> None:
        assert pump.ctx is ctx
        self._ctx = ctx

    def run(self, *, dry_run: bool, limit: int | None) -> object:
        return self._ctx.hub.chunk_statuses(["chk_backfill"])

    def reship(self, segment_id: str) -> object:
        return self._ctx.hub.chunk_statuses([segment_id])


@pytest.mark.parametrize("verb", ["backfill", "reship"])
def test_a_transcript_operator_verb_checks_identity_before_its_first_hub_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verb: str
) -> None:
    """An operator verb builds its own process graph, whose verdict starts unchecked: without the
    tick's identity check at its head, every hub call it makes is answered as an outage."""
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        hub_url="http://hub.test:8421",
    )
    hub = FakeHub()

    def fake_hub_client(_client: httpx2.Client) -> FakeHub:
        return hub

    monkeypatch.setattr(loop_wiring, "HttpHubClient", fake_hub_client)
    monkeypatch.setattr(loop_wiring, "TranscriptBackfill", _HubCallingBackfill)
    with standalone_child(config) as child:
        if verb == "backfill":
            answer = loop_wiring.backfill_transcripts(child, dry_run=False)
        else:
            answer = loop_wiring.reship_transcript(child, "chk_backfill")

    assert isinstance(answer, dict)
    assert hub.chunk_statuses_calls == [["chk_backfill"]]


def test_hosted_graph_shares_process_scoped_dependencies_with_loop_and_recovery(tmp_path: Path) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    opened = open_standalone_of(config, events=EventBroker())
    hosted = build_hosted_app(config, opened)
    try:
        (child,) = opened.children
        sets = child.resolver.get(HarnessSets)
        ctx = child.resolver.get(LoopContextFactory).build(config, FakeHub(), harness_set=sets.current)
        assert ctx.workspaces is child.resolver.get(HostWorkspaces)
        assert runner_service(hosted.app, HarnessSets).current.registry is ctx.harnesses is sets.current.registry
        assert ctx.harness_health is sets.current.health is _first_health(hosted)
        events = opened.host.infrastructure.resolver.get(EventBroker | None)
        assert events is not None
        assert hosted.app.state.host_resolver.get(EventBroker | None) is events
        published = child.resolver.get(IRunnerEventPublisher | None)
        assert ctx.events is published
        asks: Any = runner_service(hosted.app, AskService)
        pause: Any = runner_service(hosted.app, PauseService)
        assert asks._events is published
        assert pause._events is published
        assert ctx.pause is pause
        assert (
            hosted.app.state.host_resolver.get(IClock)
            is ctx.clock
            is hosted.resume.clock
            is host_get(opened.host, IClock)
        )
        assert hosted.resume.process is ctx.process is host_get(opened.host, LinuxProcessProbe)
        assert ctx.stores is child.resolver.get(RunnerStores)
    finally:
        hosted.close()


def test_hosted_health_reads_the_current_harness_set(tmp_path: Path) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    opened = open_standalone_of(config)
    hosted = build_hosted_app(config, opened)
    try:
        served_health = runner_service(hosted.app, IReadHarnessHealth)
        (child,) = opened.children
        sets = child.resolver.get(HarnessSets)
        original = sets.current
        first, second = (Mock(spec=type(original.health)) for _ in range(2))
        for cache, version in ((first, "first"), (second, "second")):
            cache.get.return_value = version
            cache.displayed_version.return_value = version
            cache.admitted_range.return_value = version
        for cache, version in ((first, "first"), (second, "second")):
            sets.publish(HarnessAssemblyKey((version,)), replace(original, health=cache))
            assert served_health.get(CLAUDE_CODE_HARNESS_ID) == version
            assert served_health.displayed_version(CLAUDE_CODE_HARNESS_ID) == version
            assert served_health.admitted_range(CLAUDE_CODE_HARNESS_ID) == version
    finally:
        hosted.close()


def test_a_host_free_create_app_derives_its_publisher_from_the_broker_and_served_id(tmp_path: Path) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    broker = EventBroker()
    publishes = cast("type[IRunnerEventPublisher | None]", IRunnerEventPublisher | None)

    publisher: Any = runner_service(create_runner_app(config, services={EventBroker | None: broker}), publishes)
    absent = runner_service(create_runner_app(config), publishes)

    assert publisher is not None
    assert publisher._runner_id == config.served_id()
    assert publisher._broker is broker
    assert absent is None


def _identity_client(child: OwnedChild) -> httpx2.Client:
    return child.resolver.get(RunnerIdentityTransport).client


def test_a_standalone_runner_closes_its_child_then_its_host_root_then_its_host_once_each(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    closed: list[str] = []
    close_graph, close_root = HostRunnerSet[Any, Any, Any].close_graph, HostRoot[Any, Any].close
    close_host = HostProcess.close

    clients: list[httpx2.Client] = []

    def graph_closing(
        runners: HostRunnerSet[Any, Any, Any], runner: RunnerProcess | None, child: OwnedChild | None
    ) -> None:
        closed.append("child")
        if child is not None:
            clients.append(_identity_client(child))
        close_graph(runners, runner, child)

    def root_closing(root: HostRoot[Any, Any]) -> None:
        closed.append("root")
        close_root(root)

    def host_closing(host: HostProcess) -> None:
        closed.append("host")
        close_host(host)

    monkeypatch.setattr(HostRunnerSet, "close_graph", graph_closing)
    monkeypatch.setattr(HostRoot, "close", root_closing)
    monkeypatch.setattr(HostProcess, "close", host_closing)
    runner = standalone_runner(config)

    runner.close()
    runner.close()

    assert closed == ["child", "root", "host"]
    assert [client.is_closed for client in clients] == [True]


def test_standalone_close_closes_borrowed_roots_before_infrastructure(tmp_path: Path) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    opened = open_standalone_of(config)
    client = _identity_client(opened.children[0])
    host = opened.host
    journal = Journal()
    root = HostRoot[Any, Any].attach(host.infrastructure, host, held_host_config(host), eager=())
    fake = FakeRunner("rn_borrowed")
    root.runners.place(LiveRunner(cast("RunnerProcess", fake), FakeResume(), wired=FakeWiring(fake.runner_id, journal)))
    opened.close()
    root.close()
    assert journal.of(fake.runner_id) == ["wiring:rn_borrowed"]
    assert client.is_closed


def test_borrowed_close_joins_owner_driven_set_teardown(tmp_path: Path) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    opened = open_standalone_of(config)
    host = opened.host
    journal = Journal()
    entered, release, requested = threading.Event(), threading.Event(), threading.Event()

    class BlockingChild:
        def close(self, *_failure: BaseException) -> None:
            entered.set()
            assert release.wait(5)

    root = HostRoot[Any, Any].attach(host.infrastructure, host, held_host_config(host), eager=())
    fake = FakeRunner("rn_borrowed")
    root.runners.place(
        LiveRunner(
            cast("RunnerProcess", fake),
            FakeResume(),
            wired=FakeWiring(fake.runner_id, journal),
            child=cast("OwnedChild", BlockingChild()),
        )
    )

    def close_borrowed() -> None:
        requested.set()
        root.close()

    with ThreadPoolExecutor(2) as pool:
        owner_close = pool.submit(opened.close)
        assert entered.wait(5)
        borrowed_close = pool.submit(close_borrowed)
        assert requested.wait(5)
        with pytest.raises(TimeoutError):
            borrowed_close.result(timeout=0.1)
        release.set()
        owner_close.result(timeout=5)
        borrowed_close.result(timeout=5)
    assert journal.of(fake.runner_id) == ["wiring:rn_borrowed"]


def test_borrower_finalizer_can_reenter_owner_while_owner_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    opened = open_standalone_of(config)
    host = opened.host
    journal = Journal()
    entered, owner_waiting = threading.Event(), threading.Event()
    attached: Any = opened.root._attached  # pyright: ignore[reportPrivateUsage]
    condition = cast("threading.Condition", attached.condition)
    wait = condition.wait

    def bounded_wait(timeout: float | None = None) -> bool:
        if threading.current_thread().name.startswith("owner-close"):
            owner_waiting.set()
        if not wait(timeout or 2):
            raise TimeoutError("close coordination deadlocked")
        return True

    monkeypatch.setattr(condition, "wait", bounded_wait)

    class ReenteringChild:
        def close(self, *_failure: BaseException) -> None:
            entered.set()
            assert owner_waiting.wait(5)
            opened.root.close()

    root = HostRoot[Any, Any].attach(host.infrastructure, host, held_host_config(host), eager=())
    fake = FakeRunner("rn_borrowed")
    root.runners.place(
        LiveRunner(
            cast("RunnerProcess", fake),
            FakeResume(),
            wired=FakeWiring(fake.runner_id, journal),
            child=cast("OwnedChild", ReenteringChild()),
        )
    )
    with ThreadPoolExecutor(1) as borrowed_pool, ThreadPoolExecutor(1, thread_name_prefix="owner-close") as owner_pool:
        borrowed = borrowed_pool.submit(root.close)
        assert entered.wait(5)
        owner = owner_pool.submit(opened.root.close)
        borrowed.result(timeout=5)
        owner.result(timeout=5)
    assert journal.of(fake.runner_id) == ["wiring:rn_borrowed"]
    opened.close()


def test_borrower_finalizer_defers_owner_close_until_its_wiring_closes(tmp_path: Path) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    opened = open_standalone_of(config)
    host = opened.host
    journal = Journal()
    original = _identity_client(opened.children[0])

    class ReenteringChild:
        def close(self, *_failure: BaseException) -> None:
            opened.root.close()
            assert not original.is_closed

    class Wiring(FakeWiring):
        def close(self) -> None:
            assert not original.is_closed
            super().close()

    root = HostRoot[Any, Any].attach(host.infrastructure, host, held_host_config(host), eager=())
    fake = FakeRunner("rn_borrowed")
    root.runners.place(
        LiveRunner(
            cast("RunnerProcess", fake),
            FakeResume(),
            wired=Wiring(fake.runner_id, journal),
            child=cast("OwnedChild", ReenteringChild()),
        )
    )
    root.close()
    assert journal.of(fake.runner_id) == ["wiring:rn_borrowed"]
    assert original.is_closed
    opened.close()


def test_concurrent_borrower_finalizers_can_close_each_other(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    opened = open_standalone_of(config)
    host = opened.host
    host_config = held_host_config(host)
    first = HostRoot[Any, Any].attach(host.infrastructure, host, host_config, eager=())
    second = HostRoot[Any, Any].attach(host.infrastructure, host, host_config, eager=())
    attached: Any = opened.root._attached  # pyright: ignore[reportPrivateUsage]
    condition = cast("threading.Condition", attached.condition)
    wait = condition.wait

    def bounded_wait(timeout: float | None = None) -> bool:
        if not wait(timeout or 2):
            raise TimeoutError("borrower closures deadlocked")
        return True

    monkeypatch.setattr(condition, "wait", bounded_wait)
    barrier = threading.Barrier(2)
    journal = Journal()
    original = _identity_client(opened.children[0])

    @dataclass
    class CrossClosingChild:
        close_other: Callable[[], None]

        def close(self, *_failure: BaseException) -> None:
            barrier.wait(timeout=5)
            self.close_other()
            assert not original.is_closed

    for root, runner_id, close_other in ((first, "rn_first", second.close), (second, "rn_second", first.close)):
        root.runners.place(
            LiveRunner(
                cast("RunnerProcess", FakeRunner(runner_id)),
                FakeResume(),
                wired=FakeWiring(runner_id, journal),
                child=cast("OwnedChild", CrossClosingChild(close_other)),
            )
        )
    with ThreadPoolExecutor(2) as pool:
        futures = (pool.submit(first.close), pool.submit(second.close))
        for future in futures:
            future.result(timeout=5)
    assert journal.of("rn_first") == ["wiring:rn_first"]
    assert journal.of("rn_second") == ["wiring:rn_second"]
    assert not original.is_closed
    opened.close()
    assert original.is_closed


@pytest.mark.parametrize("operation", ["starting", "retiring"])
def test_owner_close_from_active_runner_operation_is_refused(tmp_path: Path, operation: str) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    opened = open_standalone_of(config)
    client = _identity_client(opened.children[0])
    root = HostRoot[Any, Any].attach(opened.host.infrastructure, opened.host, held_host_config(opened.host), eager=())
    scope = root.runners.starting() if operation == "starting" else root.runners.retiring()
    with scope as admitted:
        assert admitted
        with pytest.raises(RuntimeError, match="active runner operation"):
            opened.root.close()
        assert not client.is_closed
    opened.close()
    assert client.is_closed


def test_active_runner_cannot_reenter_owner_already_waiting_for_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    opened = open_standalone_of(config)
    client = _identity_client(opened.children[0])
    root = HostRoot[Any, Any].attach(opened.host.infrastructure, opened.host, held_host_config(opened.host), eager=())
    entered, owner_waiting = threading.Event(), threading.Event()
    condition = root.runners._condition  # pyright: ignore[reportPrivateUsage]
    wait = condition.wait

    def bounded_wait(timeout: float | None = None) -> bool:
        if threading.current_thread().name.startswith("owner-close"):
            owner_waiting.set()
        if not wait(timeout or 2):
            raise TimeoutError("close coordination deadlocked")
        return True

    monkeypatch.setattr(condition, "wait", bounded_wait)

    def operate() -> None:
        with root.runners.starting() as admitted:
            assert admitted
            entered.set()
            assert owner_waiting.wait(5)
            with pytest.raises(RuntimeError, match="active runner operation"):
                opened.root.close()

    with ThreadPoolExecutor(1) as worker, ThreadPoolExecutor(1, thread_name_prefix="owner-close") as owner_pool:
        operation = worker.submit(operate)
        assert entered.wait(5)
        owner = owner_pool.submit(opened.root.close)
        operation.result(timeout=5)
        owner.result(timeout=5)
    assert client.is_closed
    opened.close()


def test_independent_roots_update_shared_roster_without_lost_runners(tmp_path: Path) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    opened = open_standalone_of(config)
    host = opened.host
    host_config = held_host_config(host)
    first = HostRoot[Any, Any].attach(host.infrastructure, host, host_config, eager=())
    second = HostRoot[Any, Any].attach(host.infrastructure, host, host_config, eager=())
    barrier = threading.Barrier(2)

    def place(root: HostRoot[Any, Any], prefix: str) -> None:
        barrier.wait(timeout=5)
        for index in range(100):
            runner = FakeRunner(f"rn_{prefix}{index}")
            root.runners.place(LiveRunner(cast("RunnerProcess", runner), FakeResume()))

    with ThreadPoolExecutor(2) as pool:
        futures = (pool.submit(place, first, "a"), pool.submit(place, second, "b"))
        for future in futures:
            future.result(timeout=5)
    assert len(host_runners(host)) == 201
    opened.close()


def test_host_close_closes_borrowed_root_and_unplaced_runner(tmp_path: Path) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    standalone = standalone_of(config)
    host = composition.build_host_of_one(config, standalone.host_config, clock=SystemClock())
    root = HostRoot[Any, Any].attach(host.infrastructure, host, standalone.host_config)
    _, child = root.runners.open_composed(standalone.built)
    client = _identity_client(child)
    host.close()
    root.close()
    assert client.is_closed


def test_owner_closes_all_borrowed_sets_even_when_cleanup_fails(tmp_path: Path) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    opened = open_standalone_of(config)
    client = _identity_client(opened.children[0])
    host = opened.host
    host_config = held_host_config(host)
    journal = Journal()
    first = HostRoot[Any, Any].attach(host.infrastructure, host, host_config, eager=())
    second = HostRoot[Any, Any].attach(host.infrastructure, host, host_config, eager=())

    class Drivers:
        def start(self) -> None:
            pass

        def stop(self) -> None:
            journal.note("stop:rn_2")
            raise OSError("stop failed")

    class Wiring(FakeWiring):
        def quiesce(self) -> None:
            journal.note("quiesce:rn_2")

    one = FakeRunner("rn_1")
    two = FakeRunner("rn_2")
    first.runners.place(LiveRunner(cast("RunnerProcess", one), FakeResume(), wired=FakeWiring("rn_1", journal)))
    second.runners.place(
        LiveRunner(cast("RunnerProcess", two), FakeResume(), wired=Wiring("rn_2", journal), drivers=Drivers())
    )
    with pytest.raises(OSError, match="stop failed"):
        opened.close()
    assert journal.entries == [
        "stop:rn_2",
        "quiesce:rn_2",
        "wiring:rn_2",
        "wiring:rn_1",
    ]
    assert client.is_closed
    first.close()
    second.close()


def test_borrowed_roots_close_independently_with_their_own_compose(tmp_path: Path) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    opened = open_standalone_of(config)
    host = opened.host
    host_config = held_host_config(host)
    compose_a, compose_b = RunnerCompose(environ={"WHICH": "a"}), RunnerCompose(environ={"WHICH": "b"})
    first = HostRoot[Any, Any].attach(host.infrastructure, host, host_config, compose=compose_a, eager=())
    second = HostRoot[Any, Any].attach(host.infrastructure, host, host_config, compose=compose_b, eager=())
    child_a = first.runners.open_runner(BuiltRunner("rn_a", config))
    child_b = second.runners.open_runner(BuiltRunner("rn_b", config))
    assert child_a is not None and child_b is not None
    assert child_a.resolver.get(RunnerCompose) is compose_a
    assert child_b.resolver.get(RunnerCompose) is compose_b
    first.close()
    assert child_b.resolver.get(RunnerCompose) is compose_b
    opened.close()
    from winter_fleet.foundation.registry.interface import ScopeClosed

    with pytest.raises(ScopeClosed):
        child_b.resolver.get(RunnerCompose)
    with pytest.raises(ScopeClosed):
        HostRoot[Any, Any].attach(host.infrastructure, host, host_config, eager=())
    second.close()


@pytest.mark.parametrize("reverse", [False, True])
def test_attached_roots_cannot_claim_the_same_runner_id(tmp_path: Path, reverse: bool) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    opened = open_standalone_of(config)
    host = opened.host
    host_config = held_host_config(host)
    first = HostRoot[Any, Any].attach(host.infrastructure, host, host_config, eager=())
    second = HostRoot[Any, Any].attach(host.infrastructure, host, host_config, eager=())
    winner, loser = (second, first) if reverse else (first, second)
    graph, child = winner.runners.open_composed(BuiltRunner("rn_shared", config))
    with pytest.raises(RuntimeError, match="already held"):
        loser.runners.open_composed(BuiltRunner("rn_shared", config))
    winner.runners.place(LiveRunner(graph, cast(Any, object()), child=child))
    with pytest.raises(RuntimeError, match="already held"):
        loser.runners.place(LiveRunner(graph, cast(Any, object())))
    loser.close()
    assert graph in host_runners(host)
    winner.close()
    assert graph not in host_runners(host)
    opened.close()


def test_hosted_close_delegates_owned_host_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    closed: list[str] = []
    real_close = HostProcess.close

    def close_host(host: HostProcess) -> None:
        closed.append("host")
        real_close(host)

    monkeypatch.setattr(HostProcess, "close", close_host)
    opened = open_standalone_of(config)
    usage_client = host_get(opened.host, LazyUsageHttpClient)()
    hosted = build_hosted_app(config, opened)
    hosted.close()
    assert closed == ["host"]
    assert usage_client.is_closed


def _recording[**P, R](real: Callable[P, R], made: list[R]) -> Callable[P, R]:
    """``real``, appending each result to ``made``."""

    def recording(*args: P.args, **kwargs: P.kwargs) -> R:
        result = real(*args, **kwargs)
        made.append(result)
        return result

    return recording


def _failing[**P, R](_real: Callable[P, R], message: str) -> Callable[P, R]:
    """A stand-in for ``_real`` that raises ``RuntimeError(message)`` on every call."""

    def failing(*_args: P.args, **_kwargs: P.kwargs) -> R:
        raise RuntimeError(message)

    return failing


@pytest.mark.parametrize("ownership", ["owned", "host"])
def test_failed_hosted_app_wiring_closes_partial_clients_and_only_its_own_graph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ownership: str
) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    opened = open_standalone_of(config)
    graph = opened.host
    disposed: list[str] = []
    real_dispose = graph.infrastructure.resolver.get(Engine).dispose

    def dispose() -> None:
        disposed.append("engine")
        real_dispose()

    monkeypatch.setattr(graph.infrastructure.resolver.get(Engine), "dispose", dispose)
    clients: list[httpx2.Client] = []
    monkeypatch.setattr(runner_app.httpx2, "Client", _recording(httpx2.Client, clients))
    monkeypatch.setattr(runner_app, "create_app", _failing(runner_app.create_app, "app wiring failed"))
    try:
        with pytest.raises(RuntimeError, match="app wiring failed"):
            if ownership == "owned":
                build_hosted_app(config, opened)
            else:
                build_hosted_app_over_process(config, graph, host_config=held_host_config(graph))
        # The served runner's own three, the hub proxies' among them: the runner wires every service its routes take.
        assert len(clients) == (3 if ownership == "owned" else 0)
        assert all(instance.is_closed for instance in clients)
        assert disposed == (["engine"] if ownership == "owned" else [])
    finally:
        if ownership != "owned":
            opened.close()


def test_hosted_app_defaults_to_no_broker(tmp_path: Path) -> None:
    """The disposition for every ``build_hosted_app`` caller but ``host`` itself — none
    exists yet, but the default must stay absent so a future one degrades safely."""
    write_minimal_host(tmp_path)

    app = hosted_app(load_runner_config(tmp_path)).app

    assert app.state.host_resolver.get(EventBroker | None) is None


def test_create_app_for_export_stays_broker_less(tmp_path: Path) -> None:
    """The OpenAPI-export/host-free app is one of the paths names as having no
    stream to feed — unlike the hub, ``create_app`` never conjures a broker on its own."""
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url="sqlite://")

    app = create_runner_app(config)

    assert app.state.host_resolver.get(EventBroker | None) is None


def test_the_stepper_resolves_the_start_prompt_eagerly_at_construction(tmp_path: Path) -> None:
    """A configured-but-missing ``runner_prompt_file`` raises ``ConfigError`` from the
    constructor."""
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        workspaces=one_workspace(root=str(tmp_path / "workspace")),
        runner_prompt_file="does-not-exist.md",
    )

    with loop_graph(config) as graph, pytest.raises(ConfigError):
        stepper_of(graph, config)


def test_resume_marking_on_shutdown_marks_via_its_injected_clock(tmp_path: Path) -> None:
    """No real process and no wall clock: the marking hook is driven entirely off a
    virtual clock and a scripted probe, both supplied as constructor dependencies."""
    store = _seeded_running_lease_store(tmp_path)
    marking = ResumeMarking(
        make_stores(store),
        make_host_stores(store).daemon_liveness,
        FixedClock(_NOW),
        FakeProbe(),
        _NO_HARNESSES,
        drain_seconds=lambda: 60.0,
        hung_after=lambda: HUNG_AFTER,
    )

    marked = marking.on_shutdown()

    assert marked == 1
    assert store.resume_intent_lease_ids() == {"lease_1"}


def test_resume_marking_on_shutdown_drains_the_marked_leases_recorded_group(tmp_path: Path) -> None:
    """`on_shutdown` doesn't just mark — it SIGINTs the marked lease's own recorded group
    right after, through the same injected clock and an injected sleep."""
    store = _seeded_running_lease_store(tmp_path)
    store.record_spawn(
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
        pgid=100,
    )
    probe = FakeProbe(alive={(100, "start-100")}, groups_alive={100})
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        probe.groups_alive.discard(100)  # the worker exits on the SIGINT this drain just sent

    marking = ResumeMarking(
        make_stores(store),
        make_host_stores(store).daemon_liveness,
        FixedClock(_NOW),
        probe,
        _NO_HARNESSES,
        sleep,
        drain_seconds=lambda: 60.0,
        hung_after=lambda: HUNG_AFTER,
    )

    marked = marking.on_shutdown()

    assert marked == 1
    assert probe.interrupted_groups == [100]
    assert probe.killed_groups == []  # exited on its own — never reached the SIGKILL fallback
    assert sleeps == [0.5]


def test_resume_marking_drain_signals_exactly_the_active_marked_leases(tmp_path: Path) -> None:
    """A closed lease carrying a stale mark and an active lease the marking skips are both left unsignalled."""
    store = _seeded_running_lease_store(tmp_path)
    for lease_id, chunk_id, pgid in (("lease_1", "ch_1", 100), ("lease_2", "ch_2", 200), ("lease_3", "ch_3", 300)):
        if lease_id != "lease_1":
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
            pid=pgid,
            process_start_time=f"start-{pgid}",
            session=SessionReference(CLAUDE_CODE_HARNESS_ID, f"sess-{pgid}"),
            spawned_at=_NOW,
            pgid=pgid,
        )
    store.record_resume_intent(lease_id="lease_2", marked_at=_NOW)
    store.record_closure(lease_id="lease_2", chunk_id="ch_2", node_id="nd_build", reason="completed", closed_at=_NOW)
    store.record_park(lease_id="lease_3", chunk_id="ch_3", question_id="qn_1", parked_at=_NOW)
    probe = FakeProbe(alive={(pgid, f"start-{pgid}") for pgid in (100, 200, 300)}, groups_alive={100, 200, 300})

    def sleep(_seconds: float) -> None:
        probe.groups_alive.discard(100)

    marking = ResumeMarking(
        make_stores(store),
        make_host_stores(store).daemon_liveness,
        FixedClock(_NOW),
        probe,
        _NO_HARNESSES,
        sleep,
        drain_seconds=lambda: 60.0,
        hung_after=lambda: HUNG_AFTER,
    )

    marking.on_shutdown()

    assert probe.interrupted_groups == [100]
    assert probe.killed_groups == []


def test_resume_marking_on_shutdown_orphans_a_survivor_through_its_harness_owner(tmp_path: Path) -> None:
    store = _seeded_running_lease_store(tmp_path)
    store.record_spawn(
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
        pgid=100,
    )
    probe = FakeProbe(alive={(100, "start-100")}, groups_alive={100})
    clock = FixedClock(_NOW)
    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100), verdict=None
    )
    marking = ResumeMarking(
        make_stores(store),
        make_host_stores(store).daemon_liveness,
        clock,
        probe,
        HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=harness)}),
        lambda seconds: clock.advance(timedelta(seconds=60 + seconds)),
        drain_seconds=lambda: 60.0,
        hung_after=lambda: HUNG_AFTER,
    )

    marking.on_shutdown()

    assert probe.killed_groups == [100] and harness.orphaned == ["sess-a"]


def test_resume_marking_drain_waits_the_budget_it_reads_at_shutdown(tmp_path: Path) -> None:
    """A survivor is killed only once the budget in force when the drain starts has passed."""
    store = _seeded_running_lease_store(tmp_path)
    store.record_spawn(
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
        pgid=100,
    )
    probe = FakeProbe(alive={(100, "start-100")}, groups_alive={100})
    clock = FixedClock(_NOW)
    budget = [60.0]
    killed_before_each_sleep: list[list[int]] = []

    def sleep(seconds: float) -> None:
        killed_before_each_sleep.append(list(probe.killed_groups))
        clock.advance(timedelta(seconds=seconds))

    harness = FakeHarness(
        handle=WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100), verdict=None
    )
    marking = ResumeMarking(
        make_stores(store),
        make_host_stores(store).daemon_liveness,
        clock,
        probe,
        HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=harness)}),
        sleep,
        drain_seconds=lambda: budget[0],
        hung_after=lambda: HUNG_AFTER,
    )
    budget[0] = 2.0

    marking.on_shutdown()

    assert clock.now() == _NOW + timedelta(seconds=2)
    assert probe.killed_groups == [100] and not any(killed_before_each_sleep)


def test_resume_marking_drain_orphans_an_unretained_lease_through_the_current_set(tmp_path: Path) -> None:
    """After a replacement, a lease no set retains is orphaned through the published set, not the boot registry."""
    store = _seeded_running_lease_store(tmp_path)
    store.record_spawn(
        "lease_1",
        pid=100,
        process_start_time="start-100",
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-a"),
        spawned_at=_NOW,
        pgid=100,
    )
    probe = FakeProbe(alive={(100, "start-100")}, groups_alive={100})
    clock = FixedClock(_NOW)
    handle = WorkerHandle(session_id="sess-a", pid=100, process_start_time="start-100", pgid=100)
    boot, replacement = FakeHarness(handle=handle, verdict=None), FakeHarness(handle=handle, verdict=None)
    boot_registry = HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=boot)})
    sets = HarnessSets(
        Mock(
            side_effect=[
                Mock(registry=boot_registry),
                Mock(registry=HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=replacement)})),
            ]
        )
    )
    sets.select(HarnessAssemblyKey((1,)))
    sets.select(HarnessAssemblyKey((2,)))
    marking = ResumeMarking(
        make_stores(store),
        make_host_stores(store).daemon_liveness,
        clock,
        probe,
        boot_registry,
        lambda seconds: clock.advance(timedelta(seconds=60 + seconds)),
        sets,
        drain_seconds=lambda: 60.0,
        hung_after=lambda: HUNG_AFTER,
    )

    marking.on_shutdown()

    assert replacement.orphaned == ["sess-a"] and boot.orphaned == []


def test_resume_marking_on_startup_marks_via_its_injected_clock_and_probe(tmp_path: Path) -> None:
    store = _seeded_running_lease_store(tmp_path)
    store.record_heartbeat(lease_id="lease_1", beat_at=_NOW)  # was actively working when killed
    marking = ResumeMarking(
        make_stores(store),
        make_host_stores(store).daemon_liveness,
        FixedClock(_NOW),
        FakeProbe(alive=set()),
        _NO_HARNESSES,
        drain_seconds=lambda: 60.0,
        hung_after=lambda: HUNG_AFTER,
    )  # the pid is dead

    marked = marking.on_startup()

    assert marked == 1
    assert store.resume_intent_lease_ids() == {"lease_1"}


@pytest.mark.parametrize(
    ("claude_code_enabled", "opencode_enabled", "expected"),
    [(False, True, ("opencode",)), (True, False, ("claude_code",))],
)
def test_both_roots_boot_with_a_single_enabled_harness(
    tmp_path: Path, claude_code_enabled: bool, opencode_enabled: bool, expected: tuple[str, ...]
) -> None:
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        workspaces=one_workspace(
            provider="basic", root="scratch", repos=(WorkspaceRepo("toy", "file:///tmp/toy.git"),)
        ),
        harness_sections=sections(
            ClaudeCodeSection(enabled=claude_code_enabled), OpenCodeSection(enabled=opencode_enabled)
        ),
    )

    hosted_app(config)
    with loop_context(config) as loop:
        assert loop.harnesses.known_harnesses == expected


def test_a_standalone_openings_bundle_reaches_the_context_its_child_builds(tmp_path: Path) -> None:
    bundle = tmp_path / "bundle"
    (bundle / "claude-code").mkdir(parents=True)
    (bundle / "claude-code" / "mcp.json").write_text("{}")
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        workspaces=one_workspace(root=str(tmp_path / "workspace")),
    )
    snapshot = publish_harness_bundle(bundle, tmp_path, selection=first_bindings())

    def settings_argv(ctx: LoopContext) -> list[str]:
        adapter = ctx.harnesses.lifecycle(CLAUDE_CODE_HARNESS_ID)
        assert isinstance(adapter, ClaudeCodeAdapter)
        return adapter.settings_args()

    with standalone_child(config, bundle=snapshot) as child:
        argv = loop_wiring.with_loop_context(child, settings_argv)

    settings = snapshot.path.resolve() / "claude-code" / "settings.json"
    assert argv[:2] == ["--settings", str(settings)]


def _harness_telemetry_env(
    tmp_path: Path, *, harness_telemetry: bool, platform: bool = True, settings_env: dict[str, str] | None = None
) -> dict[str, str]:
    """The identity env of the Claude Code adapter the production route builds from ``[tracing]``."""
    settings = tmp_path / "worker-settings.json"
    settings.write_text(json.dumps({"env": settings_env or {}}))
    tracing = RunnerTracingConfig(platform=platform, harness_telemetry=harness_telemetry)
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        workspaces=one_workspace(root=str(tmp_path / "workspace")),
        harness_sections=sections(ClaudeCodeSection(worker_settings_path=str(settings))),
        tracing=tracing,
    )
    environ = {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://collector:4318"}
    handle = build_platform_tracing(
        tracing,
        environ,
        resource={},
        scope="test",
        scope_version="0",
        exporter=InMemorySpanExporter(),
    )
    graph = standalone_runner(config, environ=environ, platform_tracing=handle, runner_id=FIXTURE_RUNNER_ID)
    try:
        adapter = graph.get(HarnessSets).current.registry.lifecycle(CLAUDE_CODE_HARNESS_ID)
        assert isinstance(adapter, ClaudeCodeAdapter)
        preamble = WorkerPreamble(
            environments=[AcquiredEnvironment(environment_id="e1", workdir="/ws/e1")],
            lease_id="lease_1",
            local_api_url="http://127.0.0.1:8431",
            lease_token="tok",
        )
        return adapter.identity_env(preamble, "ch_1", "sess")
    finally:
        graph.close()


def _harness_telemetry_names(env: dict[str, str]) -> list[str]:
    return sorted(n for n in env if n.startswith(("OTEL_", "CLAUDE_CODE_ENABLE_TELEMETRY", "CLAUDE_CODE_ENHANCED")))


def test_process_graph_points_every_captured_signal_at_the_runner_from_the_toml_key(tmp_path: Path) -> None:
    env = _harness_telemetry_env(tmp_path, harness_telemetry=True)
    assert env["OTEL_TRACES_EXPORTER"] == env["OTEL_METRICS_EXPORTER"] == env["OTEL_LOGS_EXPORTER"] == "otlp"
    assert env["OTEL_EXPORTER_OTLP_LOGS_ENDPOINT"] == "http://127.0.0.1:8431/v1/logs"


def test_process_graph_yields_the_signal_the_worker_settings_env_names(tmp_path: Path) -> None:
    env = _harness_telemetry_env(tmp_path, harness_telemetry=True, settings_env={"OTEL_METRICS_EXPORTER": "none"})
    assert "OTEL_METRICS_EXPORTER" not in env
    assert env["OTEL_LOGS_EXPORTER"] == "otlp"


@pytest.mark.parametrize(("harness_telemetry", "platform"), [(False, True), (True, False)])
def test_process_graph_sets_no_harness_telemetry_variable_without_both_switches(
    tmp_path: Path, harness_telemetry: bool, platform: bool
) -> None:
    env = _harness_telemetry_env(tmp_path, harness_telemetry=harness_telemetry, platform=platform)
    assert _harness_telemetry_names(env) == []


def test_read_stores_narrow_lease_traces_to_the_same_instance(tmp_path: Path) -> None:
    stores = make_stores(make_store(f"sqlite:///{tmp_path / 'runner.db'}"))
    assert RunnerReadStores.of(stores).lease_traces is stores.lease_traces


def test_process_graph_builds_the_trace_sweep_over_its_exporter_without_boot_tracing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[dict[str, object]] = []
    original_init = LeaseTraceSweep.__init__

    def record(self: LeaseTraceSweep, **kwargs: Any) -> None:
        built.append(kwargs)
        original_init(self, **kwargs)

    monkeypatch.setattr(LeaseTraceSweep, "__init__", record)

    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=HostLayout(tmp_path).default_db_url,
        tracing=RunnerTracingConfig(sweep_seconds=7),
    )
    exporter = InMemoryTraceExporter()
    opened = open_standalone_of(
        config,
        environ={"OTEL_EXPORTER_OTLP_ENDPOINT": "http://collector:4318"},
        trace_exporter=exporter,
        runner_id=FIXTURE_RUNNER_ID,
    )
    try:
        (child,) = opened.children
        (kwargs,) = built
        # The sweep takes its tracing settings from each pass's snapshot, never from its construction.
        assert "config" not in kwargs
        assert child.resolver.get(BuiltRunner).config.tracing is config.tracing
        trace = child.resolver.get(RunnerTraceExport)
        assert trace.exporter is not None
        assert kwargs["exporter"] is trace.exporter
    finally:
        opened.close()


def test_host_runners_share_the_injected_exporter_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    entered, release = threading.Event(), threading.Event()

    class HeldExporter:
        calls = 0

        def export(self, spans: Sequence[FinishedSpan]) -> bool:
            self.calls += 1
            entered.set()
            assert release.wait(5)
            return True

    exporters: list[ITraceExporter] = []
    original_init = LeaseTraceSweep.__init__

    def record(self: LeaseTraceSweep, **kwargs: Any) -> None:
        exporter = kwargs["exporter"]
        assert isinstance(exporter, BoundedTraceExporter)
        exporters.append(exporter)
        original_init(self, **kwargs)

    monkeypatch.setattr(LeaseTraceSweep, "__init__", record)
    config = RunnerConfig(root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    env = {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://collector:4318"}
    transport = HeldExporter()
    host = composed_host.build_host_process(
        host_config_of(config),
        [BuiltRunner(rid, replace(config, runner_id=rid)) for rid in ("rn_a", "rn_b")],
        environ=env,
        trace_exporter=transport,
    )
    root = composed_host.serving_root(
        held_host_config(host), host, RunnerCompose(environ=env, trace_exporter=transport)
    )
    try:
        composed_host.start_on(root, BuiltRunner("rn_c", replace(config, runner_id="rn_c")))
        assert len(exporters) == 3
        assert exporters[0] is exporters[1] is exporters[2]
        results: list[bool] = []
        thread = threading.Thread(target=lambda: results.append(exporters[0].export([])))
        thread.start()
        try:
            assert entered.wait(5)
            assert exporters[1].export([]) is False
            assert exporters[2].export([]) is False
            assert transport.calls == 1
        finally:
            release.set()
            thread.join(5)
        assert not thread.is_alive()
        assert results == [True]
    finally:
        root.close()
        host.close()


def test_hosted_app_composes_the_escalation_takeover_command_over_the_runner_root(tmp_path: Path) -> None:
    config = RunnerConfig(
        runner_id=FIXTURE_RUNNER_ID,
        root=tmp_path,
        db_url=f"sqlite:///{tmp_path / 'runner.db'}",
        workspaces=one_workspace(
            provider="basic", root="scratch", repos=(WorkspaceRepo("toy", "file:///tmp/toy.git"),)
        ),
    )
    migrated_store_at(config.db_url)
    store = make_store(config.db_url)
    # The hosted app's read side binds to the runner the stored identity row names.
    store.record_runner_identity(RunnerIdentity(FIXTURE_RUNNER_ID, "runner-local", _NOW))
    hosted = hosted_app(config)
    try:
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
            session=SessionReference(CLAUDE_CODE_HARNESS_ID, "sess-1"),
            spawned_at=_NOW,
        )
        store.record_binding(
            chunk_id="ch_1", environment_id="e1", workdir=str(tmp_path / "scratch" / "e1"), bound_at=_NOW
        )
        store.record_closure(
            lease_id="lease_1", chunk_id="ch_1", node_id="nd_build", reason="escalated", closed_at=_NOW
        )
        with runner_client(hosted.app) as client:
            (escalation,) = client.get("/api/escalations").json()["items"]
        assert escalation["wrapped_takeover_command"] == (
            f"winter runner takeover ch_1 --dir {shlex.quote(str(config.root))} --runner {config.name}"
        )
    finally:
        hosted.close()


def test_stepper_reuses_timeout_and_defers_retirement_until_both_passes_idle(tmp_path: Path) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    timeout = [30.0]
    with loop_graph(config) as graph:
        stepper = stepper_of(graph, config, timeout=lambda: timeout[0])
        with stepper._trace_lock.hold():  # pyright: ignore[reportPrivateUsage]
            original = stepper._context()  # pyright: ignore[reportPrivateUsage]
            client = stepper._client  # pyright: ignore[reportPrivateUsage]
            assert client is not None
            assert stepper._context() is original  # pyright: ignore[reportPrivateUsage]
            timeout[0] = 10.0
            assert stepper._context() is not original  # pyright: ignore[reportPrivateUsage]
            stepper._retire_idle()  # pyright: ignore[reportPrivateUsage]
            assert not client.is_closed
        stepper.quiesce()
        assert client.is_closed
        replacement = stepper._client  # pyright: ignore[reportPrivateUsage]
        stepper.close()
        stepper.close()
        assert replacement is not None and replacement.is_closed
        with pytest.raises(RuntimeError, match="closed"):
            stepper._context()  # pyright: ignore[reportPrivateUsage]


def test_stepper_failed_rebuild_closes_candidate_and_preserves_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    timeout = [30.0]
    with loop_graph(config) as graph:
        stepper = stepper_of(graph, config, timeout=lambda: timeout[0])
        original = stepper._context()  # pyright: ignore[reportPrivateUsage]
        client = stepper._client  # pyright: ignore[reportPrivateUsage]
        candidates: list[httpx2.Client] = []

        def fail_instrument(candidate: httpx2.Client) -> None:
            candidates.append(candidate)
            raise RuntimeError("instrumentation failed")

        monkeypatch.setattr(graph.host_get(IPlatformTracing), "instrument_client", fail_instrument)
        timeout[0] = 10.0
        with pytest.raises(RuntimeError, match="instrumentation failed"):
            stepper._context()  # pyright: ignore[reportPrivateUsage]
        assert len(candidates) == 1 and candidates[0].is_closed
        assert client is not None and not client.is_closed
        timeout[0] = 30.0
        assert stepper._context() is original  # pyright: ignore[reportPrivateUsage]
        stepper.close()


def test_stepper_retirement_waits_for_concurrent_trace_borrower(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    timeout = [30.0]
    entered, release = threading.Event(), threading.Event()
    with loop_graph(config) as graph:
        stepper = stepper_of(graph, config, timeout=lambda: timeout[0])
        stepper._context()  # pyright: ignore[reportPrivateUsage]
        original = stepper._client  # pyright: ignore[reportPrivateUsage]
        assert original is not None

        def sweep() -> None:
            entered.set()
            assert release.wait(10)
            assert not original.is_closed

        def no_tick(_ctx: LoopContext) -> None:
            pass

        monkeypatch.setattr(stepper, "_sweep_traces", sweep)
        monkeypatch.setattr(loop_wiring, "tick", no_tick)
        thread = threading.Thread(target=stepper.timed_trace_sweep)
        thread.start()
        try:
            assert entered.wait(10)
            timeout[0] = 10.0
            stepper.timed_tick()
            assert not original.is_closed
            assert stepper._client is not original  # pyright: ignore[reportPrivateUsage]
        finally:
            release.set()
            thread.join(10)
            stepper.close()
        assert not thread.is_alive()
        assert original.is_closed


def test_stepper_close_waits_for_tick_and_refuses_subsequent_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    entered, release, closing, closed = (threading.Event() for _ in range(4))
    with loop_graph(config) as graph:
        stepper = stepper_of(graph, config)

        def tick_held(_ctx: LoopContext) -> None:
            entered.set()
            assert release.wait(10)
            client = stepper._client  # pyright: ignore[reportPrivateUsage]
            assert client is not None and not client.is_closed

        def close() -> None:
            closing.set()
            stepper.close()
            closed.set()

        monkeypatch.setattr(loop_wiring, "tick", tick_held)
        worker = threading.Thread(target=stepper.timed_tick)
        closer = threading.Thread(target=close)
        worker.start()
        try:
            assert entered.wait(10)
            closer.start()
            assert closing.wait(10)
            assert not closed.wait(0.05)
        finally:
            release.set()
            worker.join(10)
            closer.join(10)
        assert closed.is_set()
        with pytest.raises(RuntimeError, match="closed"):
            stepper.request()


def test_stepper_failed_context_wiring_closes_candidate_and_can_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = RunnerConfig(runner_id=FIXTURE_RUNNER_ID, root=tmp_path, db_url=HostLayout(tmp_path).default_db_url)
    with loop_graph(config) as graph:
        stepper = stepper_of(graph, config)
        clients: list[httpx2.Client | httpx2.AsyncClient] = []
        monkeypatch.setattr(graph.host_get(IPlatformTracing), "instrument_client", clients.append)
        real_build = LoopContextFactory.build
        with monkeypatch.context() as patch:
            patch.setattr(LoopContextFactory, "build", _failing(real_build, "wiring failed"))
            with pytest.raises(RuntimeError, match="wiring failed"):
                stepper._context()  # pyright: ignore[reportPrivateUsage]
        assert len(clients) == 1 and clients[0].is_closed
        stepper._context()  # pyright: ignore[reportPrivateUsage]
        assert len(clients) == 2 and not clients[1].is_closed
        stepper.close()
        assert clients[1].is_closed

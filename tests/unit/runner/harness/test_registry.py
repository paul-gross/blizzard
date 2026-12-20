"""Harness identity and exact-registry contracts (unit)."""

from __future__ import annotations

from collections.abc import Sequence
from concurrent.futures import Executor, ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest

from tests.support.child_launch import CHILDREN, version_probe
from tests.support.config_inputs import export_runner_app, init_host
from tests.support.harness_sections import with_claude_code, with_opencode
from tests.support.runner_client import runner_service
from tests.support.runner_fakes import NO_TRACING, FakeHarness, FakeTranscriptSource
from winter_fleet.foundation.clock import ManualMonotonicClock, SystemClock
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.harness.adapter import EverySpawnRootProbe, IHarnessHealthProbe, WorkerHandle
from winter_fleet.runner.harness.capability_snapshot import capability_snapshot, default_harness_id
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.harness.health import HarnessHealthResult
from winter_fleet.runner.harness.health_cache import HarnessHealthCache
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.internal.committed_corpus import CommittedCorpus
from winter_fleet.runner.harness.opencode.health import OpenCodeHealthProbe
from winter_fleet.runner.harness.opencode.section import OPENCODE_HARNESS_ID
from winter_fleet.runner.harness.opencode.transcript.transcript_source import OpenCodeTranscriptSource
from winter_fleet.runner.harness.opencode.usage.price_cache import FileOpenCodePriceCatalog
from winter_fleet.runner.harness.registry import (
    HarnessBinding,
    HarnessRegistry,
    IHarnessRegistry,
    UnavailableHarnessError,
    UnknownHarnessError,
)
from winter_fleet.runner.harness.wiring import HarnessSettings, build_production_harnesses, first_bindings
from winter_fleet.runner.process.internal.linux_process_probe import LinuxProcessProbe


def _harness() -> FakeHarness:
    return FakeHarness(
        handle=WorkerHandle(session_id="session", pid=1, process_start_time="start", pgid=1), verdict=None
    )


def test_session_reference_requires_both_owner_and_raw_session_id() -> None:
    assert SessionReference(CLAUDE_CODE_HARNESS_ID, "session") == SessionReference("claude_code", "session")

    with pytest.raises(ValueError, match="harness id"):
        SessionReference("", "session")
    with pytest.raises(ValueError, match="session id"):
        SessionReference(CLAUDE_CODE_HARNESS_ID, "")


def test_registry_resolves_only_the_exact_requested_owner() -> None:
    adapter = _harness()
    source = FakeTranscriptSource()
    registry = HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=adapter, transcript_source=source)})

    assert registry.lifecycle(CLAUDE_CODE_HARNESS_ID) is adapter
    assert registry.transcript_source(CLAUDE_CODE_HARNESS_ID) is source
    with pytest.raises(UnknownHarnessError) as raised:
        registry.lifecycle("other")
    assert raised.value.known == (CLAUDE_CODE_HARNESS_ID,)


_ROLE_ACCESSORS = (
    "lifecycle",
    "lifecycle_and_verdict",
    "self_test",
    "model_resolution",
    "usage_accounting",
    "usage_limits",
    "provider_overload",
)


@pytest.mark.parametrize("accessor", _ROLE_ACCESSORS)
def test_every_role_accessor_resolves_the_bound_adapter_and_raises_the_registry_errors_naming_the_owner(
    accessor: str,
) -> None:
    adapter = _harness()
    registry = HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=adapter)})
    unbound = HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding()})

    assert getattr(registry, accessor)(CLAUDE_CODE_HARNESS_ID) is adapter
    with pytest.raises(UnknownHarnessError):
        getattr(registry, accessor)("other")
    with pytest.raises(UnavailableHarnessError) as raised:
        getattr(unbound, accessor)(CLAUDE_CODE_HARNESS_ID)
    assert raised.value.harness_id == CLAUDE_CODE_HARNESS_ID
    assert raised.value.capability == "adapter"


class _RecordingHealth:
    def __init__(self) -> None:
        self.refreshed: list[tuple[str, object, str | None]] = []

    def refresh(self, harness_id: str, *, adapter: object, observed_version: str | None) -> HarnessHealthResult:
        self.refreshed.append((harness_id, adapter, observed_version))
        return HarnessHealthResult(harness_id=harness_id, available=True, cause=None, degradations=())


def test_capability_snapshot_refreshes_each_harness_health_with_its_own_adapter_and_version() -> None:
    claude, opencode = _harness(), _harness()
    claude.harness_version, opencode.harness_version = "1.0", "2.0"
    registry = HarnessRegistry(
        {CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=claude), OPENCODE_HARNESS_ID: HarnessBinding(adapter=opencode)}
    )
    health = _RecordingHealth()

    capability_snapshot(registry, health=cast(HarnessHealthCache, health))

    assert health.refreshed == [(CLAUDE_CODE_HARNESS_ID, claude, "1.0"), (OPENCODE_HARNESS_ID, opencode, "2.0")]


def test_capability_snapshot_with_no_health_cache_reports_every_harness_available() -> None:
    """The registration push fails open: a caller with no health cache asserts no harness unhealthy."""
    claude, opencode = _harness(), _harness()
    claude.harness_version, opencode.harness_version = "1.0", "2.0"
    registry = HarnessRegistry(
        {CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=claude), OPENCODE_HARNESS_ID: HarnessBinding(adapter=opencode)}
    )

    snapshot = capability_snapshot(registry)

    assert [entry.harness_id for entry in snapshot] == [CLAUDE_CODE_HARNESS_ID, OPENCODE_HARNESS_ID]
    assert all(entry.available for entry in snapshot)


def test_registry_distinguishes_a_known_unavailable_capability() -> None:
    registry = HarnessRegistry({CLAUDE_CODE_HARNESS_ID: HarnessBinding(adapter=_harness())})

    with pytest.raises(UnavailableHarnessError) as raised:
        registry.transcript_source(CLAUDE_CODE_HARNESS_ID)
    assert raised.value.capability == "transcript source"


def test_export_app_has_an_empty_hermetic_harness_registry() -> None:
    app = export_runner_app()

    assert runner_service(app, IHarnessRegistry).known_harnesses == ()


def _harnesses(
    settings: HarnessSettings,
    executor: Executor,
    *,
    spawn_roots: Sequence[str] = ("",),
    corpus: CommittedCorpus | None = None,
) -> tuple[HarnessRegistry, dict[str, IHarnessHealthProbe]]:
    return build_production_harnesses(
        settings,
        selection=first_bindings(),
        process=LinuxProcessProbe(),
        executor=executor,
        children=CHILDREN,
        clock=SystemClock(),
        monotonic_clock=ManualMonotonicClock(),
        spawn_roots=spawn_roots,
        corpus=corpus or CommittedCorpus(),
        versions=version_probe(),
    )


def test_a_config_dir_without_a_bundle_is_refused_at_assembly(tmp_path: Path) -> None:
    config = replace(init_host(tmp_path / "runtime").runner_config(), harness_config_dir=tmp_path / "bundle")
    with ThreadPoolExecutor(max_workers=1) as executor, pytest.raises(ValueError, match="no bundle snapshot"):
        _harnesses(config.harness_settings(NO_TRACING), executor)


def _health_probes(settings: HarnessSettings, *, spawn_roots: Sequence[str] = ("",)) -> dict[str, IHarnessHealthProbe]:
    with ThreadPoolExecutor(max_workers=1) as executor:
        return _harnesses(settings, executor, spawn_roots=spawn_roots)[1]


def test_production_registry_shares_one_process_launcher_across_both_bindings(
    tmp_path: Path, spawn_executor: Executor
) -> None:
    """Both bindings inherit ONE runner-side launcher — an identity check, not equality."""
    registry = _harnesses(RunnerConfig(root=tmp_path, db_url="sqlite://").harness_settings(NO_TRACING), spawn_executor)[
        0
    ]

    claude_launcher = vars(registry.lifecycle(CLAUDE_CODE_HARNESS_ID))["_launcher"]
    opencode_launcher = vars(registry.lifecycle(OPENCODE_HARNESS_ID))["_launcher"]
    assert claude_launcher is opencode_launcher


def test_production_registry_wires_a_real_opencode_transcript_source(tmp_path: Path, spawn_executor: Executor) -> None:
    """OpenCode's binding names a real transcript source, shared by the adapter and the binding."""
    registry = _harnesses(RunnerConfig(root=tmp_path, db_url="sqlite://").harness_settings(NO_TRACING), spawn_executor)[
        0
    ]

    source = registry.transcript_source(OPENCODE_HARNESS_ID)
    assert isinstance(source, OpenCodeTranscriptSource)
    adapter_source = vars(registry.lifecycle(OPENCODE_HARNESS_ID))["_transcript_source"]
    assert adapter_source is source


def test_production_registry_injects_a_file_price_catalog_from_worker_env_passthrough(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spawn_executor: Executor
) -> None:
    """The OpenCode binding's price catalog is resolved from the same
    ``[worker] env_passthrough`` the worker's own environment is built from — never a
    constant path — and it is a real file-backed catalog, not left unset."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    config = RunnerConfig(root=tmp_path, db_url="sqlite://", worker_env_passthrough=("XDG_CACHE_HOME",))

    registry = _harnesses(config.harness_settings(NO_TRACING), spawn_executor)[0]

    catalog = vars(registry.lifecycle(OPENCODE_HARNESS_ID))["_price_catalog"]
    assert isinstance(catalog, FileOpenCodePriceCatalog)
    assert vars(catalog)["_path"] == tmp_path / "xdg-cache" / "opencode" / "models.json"


def test_production_registry_binds_no_price_catalog_with_an_unresolvable_cache_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spawn_executor: Executor
) -> None:
    """Neither ``XDG_CACHE_HOME`` nor ``HOME`` reaching the worker leaves the cache root
    unresolvable, so the binding skips the catalog entirely rather than one rooted at cwd."""
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.delenv("HOME", raising=False)
    config = RunnerConfig(root=tmp_path, db_url="sqlite://")

    registry = _harnesses(config.harness_settings(NO_TRACING), spawn_executor)[0]

    assert vars(registry.lifecycle(OPENCODE_HARNESS_ID))["_price_catalog"] is None


def test_production_registry_omits_a_disabled_claude_code_and_defaults_to_opencode(
    tmp_path: Path, spawn_executor: Executor
) -> None:
    config = with_claude_code(RunnerConfig(root=tmp_path, db_url="sqlite://"), enabled=False)
    registry = _harnesses(config.harness_settings(NO_TRACING), spawn_executor)[0]

    assert default_harness_id(registry) == OPENCODE_HARNESS_ID
    registry.lifecycle(OPENCODE_HARNESS_ID)
    # A session recorded under the disabled harness resolves through the unknown-owner path.
    with pytest.raises(UnknownHarnessError):
        registry.lifecycle(CLAUDE_CODE_HARNESS_ID)


def test_production_registry_omits_a_disabled_opencode(tmp_path: Path, spawn_executor: Executor) -> None:
    registry = _harnesses(
        with_opencode(RunnerConfig(root=tmp_path, db_url="sqlite://"), enabled=False).harness_settings(NO_TRACING),
        spawn_executor,
    )[0]

    assert default_harness_id(registry) == CLAUDE_CODE_HARNESS_ID
    with pytest.raises(UnknownHarnessError):
        registry.lifecycle(OPENCODE_HARNESS_ID)


def test_production_registry_defaults_to_claude_code_with_both_enabled(
    tmp_path: Path, spawn_executor: Executor
) -> None:
    assert default_harness_id(
        _harnesses(RunnerConfig(root=tmp_path, db_url="sqlite://").harness_settings(NO_TRACING), spawn_executor)[0]
    ) == (CLAUDE_CODE_HARNESS_ID)


def test_production_health_probes_omit_a_disabled_harness(tmp_path: Path) -> None:
    base = RunnerConfig(root=tmp_path, db_url="sqlite://")
    assert list(_health_probes(base.harness_settings(NO_TRACING))) == [
        CLAUDE_CODE_HARNESS_ID,
        OPENCODE_HARNESS_ID,
    ]
    no_claude = with_claude_code(RunnerConfig(root=tmp_path, db_url="sqlite://"), enabled=False)
    assert list(_health_probes(no_claude.harness_settings(NO_TRACING))) == [OPENCODE_HARNESS_ID]
    no_opencode = with_opencode(RunnerConfig(root=tmp_path, db_url="sqlite://"), enabled=False)
    assert list(_health_probes(no_opencode.harness_settings(NO_TRACING))) == [CLAUDE_CODE_HARNESS_ID]


def test_a_binding_whose_health_reads_no_spawn_root_is_probed_once_for_every_root(tmp_path: Path) -> None:
    probes = _health_probes(
        RunnerConfig(root=tmp_path, db_url="sqlite://").harness_settings(NO_TRACING),
        spawn_roots=(str(tmp_path / "a"), str(tmp_path / "b")),
    )
    assert isinstance(probes[OPENCODE_HARNESS_ID], OpenCodeHealthProbe)
    assert isinstance(probes[CLAUDE_CODE_HARNESS_ID], EverySpawnRootProbe)


def _probe_auth_path(config: RunnerConfig) -> Path | None:
    probe = _health_probes(config.harness_settings(NO_TRACING))[OPENCODE_HARNESS_ID]
    assert isinstance(probe, OpenCodeHealthProbe)
    return vars(probe)["_auth_path"]


def test_production_opencode_probe_follows_the_worker_env_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A daemon ``XDG_DATA_HOME`` the worker never receives does not move the probe."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "daemon-xdg"))
    config = RunnerConfig(root=tmp_path, db_url="sqlite://")

    assert _probe_auth_path(config) == tmp_path / "home" / ".local" / "share" / "opencode" / "auth.json"


def test_production_opencode_probe_follows_a_passed_through_xdg_data_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    config = RunnerConfig(root=tmp_path, db_url="sqlite://", worker_env_passthrough=("XDG_DATA_HOME",))

    assert _probe_auth_path(config) == tmp_path / "xdg" / "opencode" / "auth.json"


def test_production_opencode_probe_prefers_an_explicit_auth_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    explicit = tmp_path / "elsewhere" / "auth.json"
    config = with_opencode(RunnerConfig(root=tmp_path, db_url="sqlite://"), auth_path=str(explicit))

    assert _probe_auth_path(config) == explicit


def test_the_composite_registry_declares_no_method_of_its_own():
    from winter_fleet.runner.harness.registry import IHarnessRegistry

    own = {n for n in vars(IHarnessRegistry) if not n.startswith("_") and callable(vars(IHarnessRegistry)[n])}
    assert own == set()

"""Startup seeds only a retained identity and resolves through the host parser."""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

import winter_fleet.runner.loop_wiring as loop_wiring
from tests.support.composed_host import build_host_process, host_runners, runner_child, runner_get
from tests.support.config_inputs import load_host_config
from tests.support.host_files import TEST_RUNNER_ID, UnresolvableSettings, write_minimal_host
from tests.support.host_seed import seed_runners
from tests.support.hosting_units import admit_runner, append_hosted_fact, host_in_unit
from tests.support.hub_tokens import host_hub_tokens, seal_runner_token
from tests.support.loop_roots import stepper_of
from tests.support.runner_fakes import FakeHub, make_store, migrated_store_at
from tests.support.runner_mint import new_mint
from tests.support.runner_units import runner_settings_unit
from tests.support.status_settings import fixed_status_settings
from winter_fleet.foundation.clock import ManualMonotonicClock, SystemClock
from winter_fleet.foundation.secrets.sealing import SealedValue
from winter_fleet.foundation.secrets.value import SecretValue
from winter_fleet.foundation.settings_record.vocabulary import Change, Entry
from winter_fleet.runner.harness.adapter import HarnessVersionChangedError
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID, ClaudeCodeSection
from winter_fleet.runner.harness.harness_set import HarnessSets, WorkerInvocation
from winter_fleet.runner.harness.identity import SessionReference
from winter_fleet.runner.harness.opencode_v2.adapter import OpenCodeTwoAdapter
from winter_fleet.runner.harness.opencode_v2.driver import ServiceIdentity
from winter_fleet.runner.harness.wiring import harness_families
from winter_fleet.runner.hosting.model import CLI, OPERATOR, SEED, HostedRunnerOp, HostingFact, RunnerAdmission
from winter_fleet.runner.hub.identity import RunnerIdentity
from winter_fleet.runner.leases.model import Lease, NewLease
from winter_fleet.runner.lifecycle.registration import Registration
from winter_fleet.runner.loop.context import LoopContext
from winter_fleet.runner.loop_wiring import RunnerStepper
from winter_fleet.runner.settings_reader import RunnerSettingsReader
from winter_fleet.runner.store.internal.host_hosted_runner_store import HostHostedRunnerStore
from winter_fleet.runner.store.internal.identity_store import RunnerIdentityStore
from winter_fleet.runner.store.internal.lease_record_store import LeaseRecordStore
from winter_fleet.runner.store.internal.settings_store import RunnerSettingsStore
from winter_fleet.runner.stores import RunnerStores


@pytest.mark.parametrize(
    ("legacy", "canonical", "value", "edited"),
    [
        ('harness_binary = "/old/claude"', "claude_code.binary", "/old/claude", "/new/claude"),
        ('harness_permission_mode = "manual"', "harness.autonomy", "manual", "auto"),
    ],
)
def test_legacy_seed_is_durable_and_canonical_edits_override_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, legacy: str, canonical: str, value: str, edited: str
) -> None:
    url = f"sqlite:///{tmp_path / 'host.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"', runner=legacy + "\n")
    host = load_host_config(tmp_path)
    base = make_store(url, TEST_RUNNER_ID)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, host.runners[0].name, datetime.now(UTC))
    )
    ready, halted = seed_runners(host, clock=SystemClock())
    assert ready and not halted
    settings = RunnerSettingsStore(base.connections, SystemClock())
    alias = legacy.split(" = ")[0]
    assert settings.snapshot().entries[alias] == Entry(value)
    reader = RunnerSettingsReader(host, host.runners[0], settings)
    with runner_settings_unit(settings) as tx:
        settings.write(
            Change("edit", sets={canonical: edited}),
            if_match=settings.snapshot().revision,
            validate=reader.validate,
            door="api",
            actor="test",
            transaction=tx,
        )
    resolved = reader.snapshot()[1]
    section = resolved.harness_sections.of(CLAUDE_CODE_HARNESS_ID)
    assert isinstance(section, ClaudeCodeSection)
    assert section.binary == edited if canonical == "claude_code.binary" else section.permission_mode is None
    with runner_settings_unit(settings) as tx:
        settings.write(
            Change("edit", unsets=frozenset({canonical})),
            if_match=settings.snapshot().revision,
            validate=reader.validate,
            door="api",
            actor="test",
            transaction=tx,
        )
    write_minimal_host(tmp_path, top=f'db_url = "{url}"', runner=legacy.replace(value, "changed") + "\n")
    reloaded = load_host_config(tmp_path)
    ready, halted = seed_runners(reloaded, clock=SystemClock())
    assert ready and not halted
    assert settings.snapshot().entries[canonical] == Entry(None, at_default=True)
    section = ready[0].config.harness_sections.of(CLAUDE_CODE_HARNESS_ID)
    assert isinstance(section, ClaudeCodeSection)
    assert section.permission_mode is None
    if canonical == "claude_code.binary":
        assert section.binary != value


def test_live_settings_rebuild_and_failed_prompt_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    url = f"sqlite:///{tmp_path / 'host.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"', runner="agents = 3\n")
    host = load_host_config(tmp_path)
    base = make_store(url, TEST_RUNNER_ID)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, host.runners[0].name, datetime.now(UTC))
    )
    ready, halted = seed_runners(host, clock=SystemClock())
    assert not halted
    graph = build_host_process(host, ready)
    try:
        runner = host_runners(graph)[0]
        stepper = stepper_of(runner)
        try:
            first = stepper._context()  # pyright: ignore[reportPrivateUsage]
            assert first.config.agents == 3
            settings = runner_get(runner, RunnerStores).settings
            reader = runner_child(runner).resolver.get(RunnerSettingsReader | None)
            assert reader is not None
            with runner_settings_unit(settings) as tx:
                settings.write(
                    Change("edit", sets={"agents": 2}),
                    if_match=settings.snapshot().revision,
                    validate=reader.validate,
                    door="api",
                    actor="test",
                    transaction=tx,
                )
            second = stepper._context()  # pyright: ignore[reportPrivateUsage]
            assert second.config.agents == 2
            missing = tmp_path / "prompt.txt"
            with runner_settings_unit(settings) as tx:
                settings.write(
                    Change("edit", sets={"runner_prompt_file": str(missing)}),
                    if_match=settings.snapshot().revision,
                    validate=reader.validate,
                    door="api",
                    actor="test",
                    transaction=tx,
                )
            failed = settings.snapshot().revision
            assert stepper._context() is second  # pyright: ignore[reportPrivateUsage]
            assert stepper.failed_revision == failed
            missing.write_text("new prompt")
            recovered = stepper._context()  # pyright: ignore[reportPrivateUsage]
            assert recovered.config.runner_prompt == "new prompt"
            assert stepper.failed_revision is None
        finally:
            stepper.close()
    finally:
        graph.close()


def test_snapshot_resolution_failure_reports_revision_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"sqlite:///{tmp_path / 'host.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"', runner="agents = 3\n")
    host = load_host_config(tmp_path)
    base = make_store(url, TEST_RUNNER_ID)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, host.runners[0].name, datetime.now(UTC))
    )
    ready, halted = seed_runners(host, clock=SystemClock())
    assert not halted
    graph = build_host_process(host, ready)
    runner = host_runners(graph)[0]
    stepper = stepper_of(runner)
    try:
        first = stepper._context()  # pyright: ignore[reportPrivateUsage]
        reader = runner_child(runner).resolver.get(RunnerSettingsReader | None)
        assert reader is not None
        settings = runner_get(runner, RunnerStores).settings
        with runner_settings_unit(settings) as tx:
            settings.write(
                Change("edit", sets={"agents": 2}),
                if_match=settings.snapshot().revision,
                validate=reader.validate,
                door="api",
                actor="test",
                transaction=tx,
            )
        revision = settings.snapshot().revision
        unresolvable = UnresolvableSettings(monkeypatch)
        unresolvable.hold()
        assert stepper._context() is first  # pyright: ignore[reportPrivateUsage]
        assert stepper.failed_revision == revision
        assert stepper.settings_failure is not None
        assert stepper.settings_failure[0] == revision
        unresolvable.release()
        assert stepper._context().config.agents == 2  # pyright: ignore[reportPrivateUsage]
        assert stepper.settings_failure is None
    finally:
        stepper.close()
        graph.close()


@pytest.mark.parametrize("method", ["list_active_leases", "lease_generations"])
def test_recovery_read_failure_keeps_context_and_set_atomic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    url = f"sqlite:///{tmp_path / 'host.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"', runner="agents = 3\n")
    host = load_host_config(tmp_path)
    base = make_store(url, TEST_RUNNER_ID)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, host.runners[0].name, datetime.now(UTC))
    )
    ready, _ = seed_runners(host, clock=SystemClock())
    graph = build_host_process(host, ready)
    runner = host_runners(graph)[0]
    stepper = stepper_of(runner)
    try:
        first = stepper._context()  # pyright: ignore[reportPrivateUsage]
        old_set = runner_get(runner, HarnessSets).current
        old_client = stepper._client  # pyright: ignore[reportPrivateUsage]
        reader = runner_child(runner).resolver.get(RunnerSettingsReader | None)
        assert reader is not None
        settings = runner_get(runner, RunnerStores).settings
        with runner_settings_unit(settings) as tx:
            settings.write(
                Change("edit", sets={"claude_code.binary": "/different/claude"}),
                if_match=settings.snapshot().revision,
                validate=reader.validate,
                door="api",
                actor="test",
                transaction=tx,
            )
        store = (
            runner_get(runner, RunnerStores).lease_record
            if method == "list_active_leases"
            else runner_get(runner, RunnerStores).liveness
        )

        def failing(*args: object, **kwargs: object) -> object:
            raise RuntimeError("recovery read failed")

        with monkeypatch.context() as patch:
            patch.setattr(type(store), method, failing)
            assert stepper._context() is first  # pyright: ignore[reportPrivateUsage]
        assert runner_get(runner, HarnessSets).current is old_set
        assert stepper._client is old_client  # pyright: ignore[reportPrivateUsage]
        assert old_client is not None and not old_client.is_closed
        assert stepper.failed_revision == settings.snapshot().revision
        assert stepper._context() is not first  # pyright: ignore[reportPrivateUsage]
        assert runner_get(runner, HarnessSets).current is not old_set
    finally:
        stepper.close()
        graph.close()


@pytest.mark.parametrize("initial", [None, "99.0.0"])
def test_disabled_session_recovers_when_binary_becomes_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, initial: str | None
) -> None:
    binary = tmp_path / "opencode"
    if initial is not None:
        binary.write_text(f"#!/bin/sh\necho {initial}\n")
        binary.chmod(0o755)
    url = f"sqlite:///{tmp_path / 'host.db'}"
    write_minimal_host(
        tmp_path,
        top=f'db_url = "{url}"',
        runner=f'[runner.opencode]\nenabled = false\nbinary = "{binary}"\n',
    )
    host = load_host_config(tmp_path)
    migrated_store_at(url)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    base = make_store(url, TEST_RUNNER_ID)
    now = datetime.now(UTC)
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, host.runners[0].name, now)
    )
    lease = NewLease("lease_a", "ch_a", "gr_a", "nd_a", "build", 1, 2, now)
    base.record_mint(new_mint(lease, harness_id="opencode"))
    base.record_spawn(
        "lease_a",
        pid=123,
        process_start_time="start",
        spawned_at=now,
        session=SessionReference("opencode", "session-a"),
    )
    other = NewLease("lease_b", "ch_b", "gr_a", "nd_b", "build", 1, 2, now)
    base.record_mint(new_mint(other))
    base.record_spawn(
        "lease_b",
        pid=124,
        process_start_time="start-b",
        spawned_at=now,
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "session-b"),
    )
    ready, _ = seed_runners(host, clock=SystemClock())
    graph = build_host_process(host, ready)
    runner = host_runners(graph)[0]
    stepper = stepper_of(runner)
    try:
        first = stepper._context()  # pyright: ignore[reportPrivateUsage]
        assert runner_get(runner, HarnessSets).find(WorkerInvocation("lease_a", 1)) is None
        held = runner_get(runner, HarnessSets).lookup(WorkerInvocation("lease_b", 1))
        binary.write_text("#!/bin/sh\necho 2.1.0\n")
        binary.chmod(0o755)
        second = stepper._context()  # pyright: ignore[reportPrivateUsage]
        assert second is not first
        recovered = runner_get(runner, HarnessSets).lookup(WorkerInvocation("lease_a", 1))
        assert "opencode_v2" in type(recovered.selection.of("opencode")).__module__
        assert second.harnesses_for_lease("lease_a").lifecycle("opencode") is not None
        assert runner_get(runner, HarnessSets).lookup(WorkerInvocation("lease_b", 1)) is held
        assert "opencode" not in runner_get(runner, HarnessSets).current.registry.known_harnesses
    finally:
        stepper.close()
        graph.close()


def test_ready_startup_reads_once_even_with_recursive_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\necho 2.1.0\n")
    binary.chmod(0o755)
    url = f"sqlite:///{tmp_path / 'host.db'}"
    write_minimal_host(
        tmp_path,
        top=f'db_url = "{url}"',
        runner=f'[runner.opencode]\nenabled = false\nbinary = "{binary}"\n',
    )
    host = load_host_config(tmp_path)
    migrated_store_at(url)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    base = make_store(url, TEST_RUNNER_ID)
    now = datetime.now(UTC)
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, host.runners[0].name, now)
    )
    base.record_mint(new_mint(NewLease("lease_a", "ch_a", "gr_a", "nd_a", "build", 1, 2, now), harness_id="opencode"))
    base.record_spawn(
        "lease_a",
        pid=123,
        process_start_time="start",
        spawned_at=now,
        session=SessionReference("opencode", "session-a"),
    )
    ready, _ = seed_runners(host, clock=SystemClock())
    reads = 0
    original = LeaseRecordStore.list_active_leases

    def count_reads(store: LeaseRecordStore) -> list[Lease]:
        nonlocal reads
        reads += 1
        return original(store)

    monkeypatch.setattr(LeaseRecordStore, "list_active_leases", count_reads)
    graph = build_host_process(host, ready)
    try:
        selected = runner_get(host_runners(graph)[0], HarnessSets).current
        assert selected.recovery is not None
        assert "opencode" in selected.recovery.registry.known_harnesses
        assert reads == 1
    finally:
        graph.close()


def test_changed_harness_key_shares_one_lease_read_with_reattachment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = tmp_path / "opencode"
    binary.write_text("#!/bin/sh\necho 2.1.0\n")
    binary.chmod(0o755)
    url = f"sqlite:///{tmp_path / 'host.db'}"
    write_minimal_host(
        tmp_path,
        top=f'db_url = "{url}"',
        runner=f'[runner.opencode]\nenabled = false\nbinary = "{tmp_path / "missing"}"\n',
    )
    host = load_host_config(tmp_path)
    migrated_store_at(url)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    base = make_store(url, TEST_RUNNER_ID)
    now = datetime.now(UTC)
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, host.runners[0].name, now)
    )
    base.record_mint(new_mint(NewLease("lease_a", "ch_a", "gr_a", "nd_a", "build", 1, 2, now), harness_id="opencode"))
    base.record_spawn(
        "lease_a",
        pid=123,
        process_start_time="start",
        spawned_at=now,
        session=SessionReference("opencode", "session-a"),
    )
    ready, _ = seed_runners(host, clock=SystemClock())
    graph = build_host_process(host, ready)
    runner = host_runners(graph)[0]
    stepper = runner_get(runner, RunnerStepper)
    try:
        first = stepper._context()  # pyright: ignore[reportPrivateUsage]
        sets = runner_get(runner, HarnessSets)
        old_set = sets.current
        invocation = WorkerInvocation("lease_a", 1)
        assert sets.find(invocation) is None
        settings = runner_get(runner, RunnerStores).settings
        reader = runner_child(runner).resolver.get(RunnerSettingsReader | None)
        assert reader is not None
        with runner_settings_unit(settings) as tx:
            settings.write(
                Change("edit", sets={"opencode.binary": str(binary)}),
                if_match=settings.snapshot().revision,
                validate=reader.validate,
                door="api",
                actor="test",
                transaction=tx,
            )
        reads = 0
        list_active = LeaseRecordStore.list_active_leases

        def count_reads(store: LeaseRecordStore) -> list[Lease]:
            nonlocal reads
            reads += 1
            return list_active(store)

        monkeypatch.setattr(LeaseRecordStore, "list_active_leases", count_reads)
        second = stepper._context()  # pyright: ignore[reportPrivateUsage]
        assert second is not first
        assert sets.current is not old_set
        assert reads == 1
        recovered = sets.lookup(invocation)
        assert "opencode_v2" in type(recovered.selection.of("opencode")).__module__
        assert second.harnesses_for_lease("lease_a").lifecycle("opencode") is not None
        reads = 0
        assert stepper._context() is second  # pyright: ignore[reportPrivateUsage]
        assert reads == 0
    finally:
        graph.close()


def test_recovery_retry_preserves_enabled_opencode_version_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opencode = tmp_path / "opencode"
    opencode.write_text("#!/bin/sh\necho 2.1.0\n")
    opencode.chmod(0o755)
    claude = tmp_path / "claude"
    url = f"sqlite:///{tmp_path / 'host.db'}"
    write_minimal_host(
        tmp_path,
        top=f'db_url = "{url}"',
        runner=f'[runner.claude_code]\nenabled = false\nbinary = "{claude}"\n'
        f'[runner.opencode]\nenabled = true\nbinary = "{opencode}"\n',
    )
    host = load_host_config(tmp_path)
    migrated_store_at(url)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    base = make_store(url, TEST_RUNNER_ID)
    now = datetime.now(UTC)
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, host.runners[0].name, now)
    )
    lease = NewLease("lease_a", "ch_a", "gr_a", "nd_a", "build", 1, 2, now)
    base.record_mint(new_mint(lease))
    base.record_spawn(
        "lease_a",
        pid=123,
        process_start_time="start",
        spawned_at=now,
        session=SessionReference(CLAUDE_CODE_HARNESS_ID, "session-a"),
    )
    ready, _ = seed_runners(host, clock=SystemClock())
    graph = build_host_process(host, ready)
    runner = host_runners(graph)[0]
    stepper = stepper_of(runner)
    try:
        stepper._context()  # pyright: ignore[reportPrivateUsage]
        first = runner_get(runner, HarnessSets).current
        adapter = first.registry.lifecycle("opencode")
        assert isinstance(adapter, OpenCodeTwoAdapter)
        keeper = adapter._keeper  # pyright: ignore[reportPrivateUsage]
        identity = ServiceIdentity("service", 17, "3.0.0")
        monkeypatch.setattr(keeper, "answering", lambda: identity)
        monkeypatch.setattr(keeper, "ensure", lambda: identity)
        assert adapter.observe_version() == "3.0.0"
        identity = ServiceIdentity("service", 17, "2.1.0")
        assert adapter.observe_version() == "2.1.0"
        with pytest.raises(HarnessVersionChangedError):
            adapter.resume_with_message(
                str(tmp_path), "session", "continue", session_settings=adapter.launch_settings()
            )

        claude.write_text("#!/bin/sh\necho 1.0.0\n")
        claude.chmod(0o755)
        stepper._context()  # pyright: ignore[reportPrivateUsage]
        current = runner_get(runner, HarnessSets).current
        assert current.registry is first.registry
        assert current.health is first.health and current.versions is first.versions
        assert current.probes is first.probes and current.telemetry is first.telemetry
        assert current.registry.lifecycle("opencode") is adapter
        assert runner_get(runner, HarnessSets).find(WorkerInvocation("lease_a", 1)) is not None
        with pytest.raises(HarnessVersionChangedError, match=r"3\.0\.0"):
            adapter.resume_with_message(
                str(tmp_path), "session", "continue", session_settings=adapter.launch_settings()
            )
    finally:
        stepper.close()
        graph.close()


@pytest.mark.parametrize("initial", ["", "99.0.0"])
@pytest.mark.parametrize("persistent", [False, True])
@pytest.mark.parametrize("separate_chooser", [False, True])
def test_recovery_retries_unchanged_binary_version_after_transient_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, initial: str, persistent: bool, separate_chooser: bool
) -> None:
    binary, answer, calls = tmp_path / "opencode", tmp_path / "version", tmp_path / "calls"
    answer.write_text(initial)
    binary.write_text(f"#!/bin/sh\necho x >> '{calls}'\ncat '{answer}'\n")
    binary.chmod(0o755)
    configured = binary
    if separate_chooser:
        # The version-choosing binary is the only one present: recovery must ask for it, not the section's.
        configured = tmp_path / "absent"

        def choose(_declaration: object, _section: object) -> str:
            return str(binary)

        for declaration in harness_families()["opencode"]:
            monkeypatch.setattr(type(declaration), "version_binary", choose)
    url = f"sqlite:///{tmp_path / 'host.db'}"
    write_minimal_host(
        tmp_path,
        top=f'db_url = "{url}"',
        runner=f'[runner.opencode]\nenabled = false\nbinary = "{configured}"\n',
    )
    host = load_host_config(tmp_path)
    migrated_store_at(url)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    base = make_store(url, TEST_RUNNER_ID)
    now = datetime.now(UTC)
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, host.runners[0].name, now)
    )
    lease = NewLease("lease_a", "ch_a", "gr_a", "nd_a", "build", 1, 2, now)
    base.record_mint(new_mint(lease, harness_id="opencode"))
    base.record_spawn(
        "lease_a",
        pid=123,
        process_start_time="start",
        spawned_at=now,
        session=SessionReference("opencode", "session-a"),
    )
    ready, _ = seed_runners(host, clock=SystemClock())
    clock = ManualMonotonicClock()
    reads = 0
    list_active = LeaseRecordStore.list_active_leases

    def count_reads(store: LeaseRecordStore) -> list[Lease]:
        nonlocal reads
        reads += 1
        return list_active(store)

    monkeypatch.setattr(LeaseRecordStore, "list_active_leases", count_reads)
    graph = build_host_process(host, ready, monotonic_clock=clock)
    runner = host_runners(graph)[0]
    stepper = runner_get(runner, RunnerStepper)
    try:
        assert reads == 1  # Ready startup assembly, including any recursive recovery assembly.
        reads = 0
        first = stepper._context()  # pyright: ignore[reportPrivateUsage]
        assert reads == 1
        selected = runner_get(runner, HarnessSets).current
        assert selected.pending_recovery == frozenset({"opencode"})
        assert runner_get(runner, HarnessSets).find(WorkerInvocation("lease_a", 1)) is None
        before = calls.read_text().splitlines()
        assert before == ["x"]
        reads = 0
        for _ in range(3):
            assert stepper._context() is first  # pyright: ignore[reportPrivateUsage]
        assert reads == 0
        assert calls.read_text().splitlines() == before

        if persistent:
            clock.advance(31)
            assert stepper._context() is first  # pyright: ignore[reportPrivateUsage]
            assert reads == 1
            assert len(calls.read_text().splitlines()) == len(before) + 1
            assert runner_get(runner, HarnessSets).current is selected
            assert runner_get(runner, HarnessSets).find(WorkerInvocation("lease_a", 1)) is None
            reads = 0
            assert stepper._context() is first  # pyright: ignore[reportPrivateUsage]
            assert reads == 0

        answer.write_text("2.1.0")
        clock.advance(31)
        reads = 0
        second = stepper._context()  # pyright: ignore[reportPrivateUsage]
        assert reads == 1
        assert second is not first
        assert runner_get(runner, HarnessSets).current.registry is selected.registry
        assert runner_get(runner, HarnessSets).current.health is selected.health
        assert not runner_get(runner, HarnessSets).current.pending_recovery
        recovered = runner_get(runner, HarnessSets).lookup(WorkerInvocation("lease_a", 1))
        assert "opencode_v2" in type(recovered.selection.of("opencode")).__module__
        assert "opencode" not in runner_get(runner, HarnessSets).current.registry.known_harnesses
        reads = 0
        assert stepper._context() is second  # pyright: ignore[reportPrivateUsage]
        assert reads == 0
    finally:
        graph.close()


def test_registration_keeps_pass_snapshot_across_a_write_and_retries_failed_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"sqlite:///{tmp_path / 'host.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"', runner="agents = 3\n")
    host = load_host_config(tmp_path)
    base = make_store(url, TEST_RUNNER_ID)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, host.runners[0].name, datetime.now(UTC))
    )
    ready, halted = seed_runners(host, clock=SystemClock())
    assert not halted
    graph = build_host_process(host, ready)
    runner = host_runners(graph)[0]
    stepper = stepper_of(runner)
    hub = FakeHub(default_runner_id=TEST_RUNNER_ID)
    settings = runner_get(runner, RunnerStores).settings
    reader = runner_child(runner).resolver.get(RunnerSettingsReader | None)
    assert reader is not None

    def write(values: dict[str, object]) -> None:
        with runner_settings_unit(settings) as tx:
            settings.write(
                Change("edit", sets=values),
                if_match=settings.snapshot().revision,
                validate=reader.validate,
                door="api",
                actor="test",
                transaction=tx,
            )

    unbuilt = fixed_status_settings()()

    def register_twice(ctx: LoopContext) -> None:
        ctx = replace(ctx, hub=hub)
        Registration(ctx).run()
        if len(hub.registered) == 1:
            write({"agents": 1, "name": "renamed"})
            assert stepper.status_settings(unbuilt).agents == 3
        Registration(ctx).run()

    monkeypatch.setattr(loop_wiring, "tick", register_twice)
    try:
        stepper.timed_tick()
        assert hub.registered_agents == [3, 3]
        assert hub.registered[0][0] == hub.registered[1][0] == host.runners[0].name
        stepper.timed_tick()
        assert hub.registered_agents[-2:] == [1, 1]
        assert stepper.status_settings(unbuilt).agents == 1
        assert [name for name, _ in hub.registered[-2:]] == ["renamed", "renamed"]

        missing = tmp_path / "prompt.txt"
        write({"runner_prompt_file": str(missing), "agents": 2})
        failed = settings.snapshot().revision
        stepper.timed_tick()
        assert stepper.failed_revision == failed
        assert hub.registered_agents[-2:] == [1, 1]
        assert stepper.status_settings(unbuilt).agents == 1
        missing.write_text("ready")
        stepper.timed_tick()
        assert stepper.failed_revision is None
        assert hub.registered_agents[-2:] == [2, 2]
        assert stepper.status_settings(unbuilt).agents == 2
    finally:
        stepper.close()
        graph.close()


def test_stored_launch_settings_reach_replacement_harness_without_mutating_old_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"sqlite:///{tmp_path / 'host.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"')
    host = load_host_config(tmp_path)
    base = make_store(url, TEST_RUNNER_ID)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, host.runners[0].name, datetime.now(UTC))
    )
    ready, halted = seed_runners(host, clock=SystemClock())
    assert not halted
    graph = build_host_process(host, ready)
    runner = host_runners(graph)[0]
    stepper = stepper_of(runner)
    try:
        before = stepper._context()  # pyright: ignore[reportPrivateUsage]
        old = before.harnesses.lifecycle(CLAUDE_CODE_HARNESS_ID).launch_settings()
        reader = runner_child(runner).resolver.get(RunnerSettingsReader | None)
        assert reader is not None
        with runner_settings_unit(runner_get(runner, RunnerStores).settings) as tx:
            runner_get(runner, RunnerStores).settings.write(
                Change("edit", sets={"claude_code.binary": "/new/claude", "worker.shell": "/bin/sh"}),
                if_match=runner_get(runner, RunnerStores).settings.snapshot().revision,
                validate=reader.validate,
                door="api",
                actor="test",
                transaction=tx,
            )
        after = stepper._context()  # pyright: ignore[reportPrivateUsage]
        current = after.harnesses.lifecycle(CLAUDE_CODE_HARNESS_ID).launch_settings()
        assert current.binary == "/new/claude"
        assert current.environment.shell == "/bin/sh"
        assert before.harnesses.lifecycle(CLAUDE_CODE_HARNESS_ID).launch_settings() == old
    finally:
        stepper.close()
        graph.close()


def test_registration_not_a_read_seeds_and_a_later_start_preserves_unset_after_file_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"sqlite:///{tmp_path / 'host.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"', runner="agents = 3\n")
    host = load_host_config(tmp_path)
    entry = host.runners[0]
    assert entry.own is not None
    base = make_store(url, TEST_RUNNER_ID)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    ready, halted = seed_runners(host, clock=SystemClock())
    assert ready and not halted and ready[0].config.agents == 3
    settings = RunnerSettingsStore(base.connections, SystemClock())
    assert settings.snapshot().entries == {}
    assert RunnerIdentityStore(base.connections).runner_identity() is None
    graph = build_host_process(host, ready)
    runner = host_runners(graph)[0]
    stepper = stepper_of(runner)
    try:
        reader = runner_child(runner).resolver.get(RunnerSettingsReader | None)
        assert reader is not None
        assert reader.snapshot()[1].agents == 3
        assert settings.snapshot().entries == {}
        RunnerIdentityStore(base.connections).record_runner_identity(
            RunnerIdentity(TEST_RUNNER_ID, entry.name, datetime.now(UTC))
        )
        assert reader.snapshot()[1].agents == 3
        assert reader.snapshot_with_provenance()[0].revision == 0
        assert settings.snapshot().revision == 0 and settings.changes(limit=1) == ()
        ctx = stepper._context()  # pyright: ignore[reportPrivateUsage]
        Registration(replace(ctx, hub=FakeHub(default_runner_id=TEST_RUNNER_ID))).run()
        assert settings.snapshot().entries["agents"] == Entry(3)
    finally:
        stepper.close()
        graph.close()
    ready, halted = seed_runners(host, clock=SystemClock())
    assert not halted and ready[0].config.agents == 3
    settings = RunnerSettingsStore(base.connections, SystemClock())
    snapshot = settings.snapshot()
    assert snapshot.entries["agents"] == Entry(3)
    write_minimal_host(tmp_path, top=f'db_url = "{url}"', runner='agents = "invalid"\n')
    edited = load_host_config(tmp_path)
    ready, halted = seed_runners(edited, clock=SystemClock())
    assert not halted and ready[0].config.agents == 3
    with runner_settings_unit(settings) as tx:
        settings.write(
            Change("edit", unsets=frozenset({"agents"})),
            if_match=snapshot.revision,
            validate=lambda _: {},
            door="cli",
            actor="test",
            transaction=tx,
        )
    write_minimal_host(tmp_path, top=f'db_url = "{url}"', runner='agents = "invalid"\n')
    edited = load_host_config(tmp_path)
    ready, halted = seed_runners(edited, clock=SystemClock())
    assert not halted and ready[0].config.agents == 0
    assert settings.snapshot().entries["agents"] == Entry(None, at_default=True)


def test_an_invalid_initial_seed_is_refused_and_an_unserved_subscription_is_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"sqlite:///{tmp_path / 'host.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"', runner='agents = "invalid"\n')
    host = load_host_config(tmp_path)
    base = make_store(url, TEST_RUNNER_ID)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, host.runners[0].name, datetime.now(UTC))
    )
    ready, halted = seed_runners(host, clock=SystemClock())
    assert not ready and "agents" in halted[0].errors[0]
    assert not RunnerSettingsStore(base.connections, SystemClock()).snapshot().entries

    write_minimal_host(tmp_path, top=f'db_url = "{url}"', runner="agents = 3\n")
    host = load_host_config(tmp_path)
    assert seed_runners(host, clock=SystemClock())[0]
    write_minimal_host(tmp_path, top=f'db_url = "{url}"', runner='agents = "invalid"\nsubscription = "missing"\n')
    host = load_host_config(tmp_path)
    ready, halted = seed_runners(host, clock=SystemClock())
    # A subscription the host does not serve halts nothing: the runner resolves as naming none.
    assert not halted and ready[0].config.subscriptions == ()


def test_seed_validates_related_authored_settings_as_one_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"sqlite:///{tmp_path / 'host.db'}"
    write_minimal_host(
        tmp_path, top=f'db_url = "{url}"', runner="[runner.throttle.budget]\nusd = 5\nwindow_hours = 12\n"
    )
    host = load_host_config(tmp_path)
    base = make_store(url, TEST_RUNNER_ID)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, host.runners[0].name, datetime.now(UTC))
    )
    ready, halted = seed_runners(host, clock=SystemClock())
    assert not halted
    assert ready[0].config.throttle is not None
    assert ready[0].config.throttle.budget is not None
    assert ready[0].config.throttle.budget.usd == 5
    assert ready[0].config.throttle.budget.window_hours == 12


def test_stored_worker_profiles_may_diverge_without_changing_host_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"sqlite:///{tmp_path / 'host.db'}"
    (tmp_path / "blizzard-host.toml").write_text(
        f'db_url = "{url}"\nhost_token = "host-token"\n'
        '[[workspace]]\nid = "ws"\n'
        '[[runner]]\nid = "rn_one"\nname = "r-one"\nprojects = []\n'
        '[runner.worker]\npath_prepend = ["/file"]\nenv_passthrough = ["FILE_VAR"]\n'
        '[[runner]]\nid = "rn_two"\nname = "r-two"\nprojects = []\n'
        '[runner.worker]\npath_prepend = ["/file"]\nenv_passthrough = ["FILE_VAR"]\n'
    )
    host = load_host_config(tmp_path)
    for entry in host.runners:
        assert entry.id is not None
        base = make_store(url, entry.id)
        seal_runner_token(tmp_path, url, entry.id, f"test-{entry.name}")
        RunnerIdentityStore(base.connections).record_runner_identity(
            RunnerIdentity(entry.id, entry.name, datetime.now(UTC))
        )
    ready, halted = seed_runners(host, clock=SystemClock())
    assert len(ready) == 2 and not halted
    for entry, path in zip(host.runners, ("/stored-one", "/stored-two"), strict=True):
        assert entry.id is not None
        settings = RunnerSettingsStore(make_store(url, entry.id).connections, SystemClock())
        with runner_settings_unit(settings) as tx:
            settings.write(
                Change("edit", sets={"worker.path_prepend": [path]}),
                if_match=settings.snapshot().revision,
                validate=lambda _: {},
                door="api",
                actor="test",
                transaction=tx,
            )
    reloaded = load_host_config(tmp_path)
    ready, halted = seed_runners(reloaded, clock=SystemClock())
    assert not halted
    assert [runner.config.worker_path_prepend for runner in ready] == [("/stored-one",), ("/stored-two",)]
    assert reloaded.host_view().worker_path_prepend == ("/file",)
    assert reloaded.host_view().worker_env_passthrough == ("FILE_VAR",)


def _hosted(url: str) -> HostHostedRunnerStore:
    return HostHostedRunnerStore(make_store(url).connections)


def test_an_upgraded_store_is_hosted_from_its_file_once_and_runs_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"sqlite:///{tmp_path / 'host.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"', runner="agents = 3\n")
    host = load_host_config(tmp_path)
    base = make_store(url, TEST_RUNNER_ID)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    RunnerIdentityStore(base.connections).record_runner_identity(
        RunnerIdentity(TEST_RUNNER_ID, host.runners[0].name, datetime.now(UTC))
    )
    assert _hosted(url).hosted_runner_ids() == frozenset()

    first, halted = seed_runners(host, clock=SystemClock())
    again, _ = seed_runners(host, clock=SystemClock())

    assert not halted
    assert [(item.id, item.config.name, item.config.agents) for item in first] == [
        (TEST_RUNNER_ID, host.runners[0].name, 3)
    ]
    assert [(item.id, item.config.agents) for item in again] == [(TEST_RUNNER_ID, 3)]
    assert [(fact.op, fact.door, fact.actor) for fact in _hosted(url).facts(TEST_RUNNER_ID)] == [
        (HostedRunnerOp.ADDED, SEED, SEED)
    ]


def test_a_retired_runners_file_entry_is_warned_about_and_not_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    url = f"sqlite:///{tmp_path / 'host.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"')
    host = load_host_config(tmp_path)
    make_store(url, TEST_RUNNER_ID)
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    connections = make_store(url).connections
    host_in_unit(connections, [TEST_RUNNER_ID], HostingFact(actor=SEED, door=SEED, at=datetime.now(UTC)))
    append_hosted_fact(
        connections, TEST_RUNNER_ID, HostedRunnerOp.RETIRED, HostingFact(actor=OPERATOR, door=CLI, at=datetime.now(UTC))
    )

    ready, halted = seed_runners(host, clock=SystemClock())

    assert ready == [] and halted == []
    assert (
        f"runner runner-local ({TEST_RUNNER_ID}) is retired; its `[[runner]]` is no longer read — remove it"
        in capsys.readouterr().out
    )
    assert [fact.op for fact in _hosted(url).facts(TEST_RUNNER_ID)] == [HostedRunnerOp.ADDED, HostedRunnerOp.RETIRED]


def test_a_hosted_runner_the_file_never_names_is_seeded_from_its_stored_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"sqlite:///{tmp_path / 'host.db'}"
    write_minimal_host(tmp_path, top=f'db_url = "{url}"')
    host = load_host_config(tmp_path)
    store = make_store(url, "rn_store_only")
    seal_runner_token(tmp_path, url, TEST_RUNNER_ID, "test-token")
    with host_hub_tokens(tmp_path, url) as tokens:
        tokens.seal_if_absent("rn_store_only", SecretValue("store-only-token"))
    now = datetime.now(UTC)
    admit_runner(
        store.engine,
        RunnerAdmission(
            identity=RunnerIdentity("rn_store_only", "night-1", now),
            entries={"name": Entry("night-1"), "projects": Entry([]), "agents": Entry(2)},
            actor="ada",
            door="api",
            at=now,
        ),
        SealedValue(key_id="unused", ciphertext=b"unused", nonce=b"unused"),
        SystemClock(),
    )

    ready, halted = seed_runners(host, clock=SystemClock())

    assert not halted
    assert [(item.id, item.config.name, item.config.runner_id) for item in ready] == [
        (TEST_RUNNER_ID, "runner-local", TEST_RUNNER_ID),
        ("rn_store_only", "night-1", "rn_store_only"),
    ]
    assert ready[1].config.agents == 2
    assert ready[1].config.hub_token == "store-only-token"

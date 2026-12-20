"""The runner selftest and capability health against the engine-backed ``mock-opencode-2``, service tier: the binding
the production OpenCode 2 declaration composes, each selftest turn a driver on the service the mock registers under an
isolated home. The mock answers the selftest's prose past its fence — the fence variable in the worker passthrough and a
marker in the scratch repo's ancestry, carried by ``TMPDIR``."""

from __future__ import annotations

import subprocess
import tempfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests.support.child_launch import CHILDREN, tool_env, version_probe
from tests.support.mock_fleet import require_mock_fleet, service_gate
from winter_fleet.foundation.clock import SystemClock, SystemMonotonicClock
from winter_fleet.runner.harness.adapter import IHarnessHealthProbe, IHarnessSelfTestSeam
from winter_fleet.runner.harness.autonomy import Autonomy
from winter_fleet.runner.harness.declaration import SharedHarnessInputs
from winter_fleet.runner.harness.internal.committed_corpus import CommittedCorpus
from winter_fleet.runner.harness.internal.process_launcher import ProcessLauncher
from winter_fleet.runner.harness.opencode.section import OpenCodeSection
from winter_fleet.runner.harness.opencode_v2.declaration import OPENCODE_V2_DECLARATION
from winter_fleet.runner.harness.registry import HarnessAssembly
from winter_fleet.runner.lifecycle.judgement.internal.elicitation_files import ElicitationFiles
from winter_fleet.runner.process.child_env import AllowlistedEnv
from winter_fleet.runner.process.internal.linux_process_probe import LinuxProcessProbe
from winter_fleet.runner.selftest.checks import SelfTest
from winter_fleet.runner.selftest.internal.subprocess_scratch_git import SubprocessScratchGit

pytestmark = [pytest.mark.service, service_gate]

_FENCE_VAR = "BLIZZARD_MOCK_HARNESS_FENCE"
_TIERS = (("tier:deep", "openai/gpt-6-luna"),)


@pytest.fixture
def engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The emitted engine, under a home of its own that the runner, its drivers, and the service all resolve, and a
    ``TMPDIR`` holding the fence marker so every scratch repo minted under it is fenced; the service is stopped after."""
    bin_dir = require_mock_fleet()
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("[user]\n\tname = selftest\n\temail = selftest@example.invalid\n")
    scratch = tmp_path / "runner-tmp"
    scratch.mkdir()
    (scratch / ".blizzard-mock-harness-fence").write_text("")
    for name in ("XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv(_FENCE_VAR, "1")
    monkeypatch.setenv("TMPDIR", str(scratch))
    monkeypatch.setattr(tempfile, "tempdir", None)  # re-read TMPDIR
    binary = tmp_path / "engine" / "opencode"
    binary.parent.mkdir()
    subprocess.run(
        [str(bin_dir / "mock-opencode-2"), "emit-engine", "--out", str(binary)],
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )
    yield binary
    subprocess.run([str(binary), "service", "stop"], capture_output=True, text=True, timeout=60)


@pytest.fixture
def executor() -> Iterator[ThreadPoolExecutor]:
    pool = ThreadPoolExecutor(max_workers=1)
    yield pool
    pool.shutdown(wait=True)


def _section(binary: Path, *, efforts: tuple[tuple[str, str], ...] = ()) -> OpenCodeSection:
    return OpenCodeSection(enabled=True, binary=str(binary), model_aliases=_TIERS, effort_aliases=efforts)


def _shared(root: Path) -> SharedHarnessInputs:
    return SharedHarnessInputs(
        root=root,
        autonomy=Autonomy.Dangerous,
        config_dir=None,
        worker_env=AllowlistedEnv.of((_FENCE_VAR,)),
        transcripts_root="",
        runner_id="run_selftest",
    )


def _assembly(
    binary: Path, root: Path, executor: ThreadPoolExecutor, **section: tuple[tuple[str, str], ...]
) -> HarnessAssembly:
    process = LinuxProcessProbe()
    return OPENCODE_V2_DECLARATION.assemble(
        _section(binary, **section),
        _shared(root),
        process=process,
        launcher=ProcessLauncher(process, executor=executor, children=CHILDREN),
        children=CHILDREN,
        clock=SystemClock(),
        monotonic_clock=SystemMonotonicClock(),
        health_roots=(str(root),),
        corpus=CommittedCorpus(),
        versions=version_probe(),
    )


def _adapter(binary: Path, root: Path, executor: ThreadPoolExecutor) -> IHarnessSelfTestSeam:
    adapter = _assembly(binary, root, executor).binding.adapter
    assert adapter is not None
    return adapter


def _probe(
    binary: Path, root: Path, executor: ThreadPoolExecutor, **section: tuple[tuple[str, str], ...]
) -> IHarnessHealthProbe:
    (probe,) = _assembly(binary, root, executor, **section).health_probes
    return probe


def test_the_selftest_passes_every_check_against_the_mock_opencode_2(
    engine: Path, tmp_path: Path, executor: ThreadPoolExecutor
) -> None:
    adapter = _adapter(engine, tmp_path / "runner", executor)
    checks = SelfTest(
        adapter,
        SubprocessScratchGit(children=CHILDREN, env=tool_env()),
        LinuxProcessProbe(),
        SystemMonotonicClock(),
        ElicitationFiles(root=""),
    ).run()

    assert len(checks) == 7
    assert [c for c in checks if not c.passed] == []


def test_health_starts_the_service_and_passes_every_check_on_its_listing(
    engine: Path, tmp_path: Path, executor: ThreadPoolExecutor
) -> None:
    probe = _probe(engine, tmp_path / "runner", executor, efforts=(("high", "high"),))
    assert probe.binary_present() and probe.probe_authentication()
    assert probe.config_conflicts() == ()
    status = subprocess.run([str(engine), "service", "status"], capture_output=True, text=True, timeout=30)
    assert status.returncode == 0, "the probe started the managed service"


def test_health_names_a_variant_the_configured_model_does_not_offer(
    engine: Path, tmp_path: Path, executor: ThreadPoolExecutor
) -> None:
    (conflict,) = _probe(engine, tmp_path / "runner", executor, efforts=(("max", "max"),)).config_conflicts()
    assert conflict == "tier tier:deep's model openai/gpt-6-luna offers no variant max"


def test_health_names_a_disabled_service_and_never_starts_it(
    engine: Path, tmp_path: Path, executor: ThreadPoolExecutor
) -> None:
    subprocess.run([str(engine), "service", "set", "disabled", "true"], check=True, capture_output=True, timeout=30)
    (conflict,) = _probe(engine, tmp_path / "runner", executor).config_conflicts()
    assert "disabled" in conflict
    status = subprocess.run([str(engine), "service", "status"], capture_output=True, text=True, timeout=30)
    assert status.returncode != 0, "no service was started"

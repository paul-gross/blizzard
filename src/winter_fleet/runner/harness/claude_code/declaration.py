"""The Claude Code binding's declaration — the one approved site constructing
:class:`ClaudeCodeAdapter` and its health probe (``tests/guards/test_layering.py``)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from winter_fleet.foundation.clock import IClock, IMonotonicClock
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.harness.autonomy import Autonomy
from winter_fleet.runner.harness.binding_selection import IVersionProbe
from winter_fleet.runner.harness.bundle import HarnessLayout, HarnessSource
from winter_fleet.runner.harness.claude_code.adapter import ClaudeCodeAdapter
from winter_fleet.runner.harness.claude_code.ambient import user_config_dir
from winter_fleet.runner.harness.claude_code.ambient_conflicts import (
    claude_code_ambient_sources,
    claude_code_config_conflicts,
    claude_code_permission_mode,
)
from winter_fleet.runner.harness.claude_code.bundle import (
    CLAUDE_CODE_BUNDLE_LAYOUT,
    ClaudeCodeBundleDelivery,
    claude_code_bundle_layout,
)
from winter_fleet.runner.harness.claude_code.health import ClaudeCodeHealthProbe
from winter_fleet.runner.harness.claude_code.normalizer import NORMALIZER_VERSION
from winter_fleet.runner.harness.claude_code.section import (
    CLAUDE_CODE_HARNESS_ID,
    CLAUDE_CONFIG_DIR_VARIABLE,
    WORKER_SETTINGS_FILENAME,
    ClaudeCodeSection,
)
from winter_fleet.runner.harness.claude_code.sentinel import CLAUDE_SENTINEL
from winter_fleet.runner.harness.claude_code.telemetry_plan import CLAUDE_CODE_TELEMETRY_NAMES, plan_harness_telemetry
from winter_fleet.runner.harness.claude_code.transcript import ClaudeCodeTranscriptSource
from winter_fleet.runner.harness.claude_code.worker_settings import WorkerSettings
from winter_fleet.runner.harness.declaration import SharedHarnessInputs
from winter_fleet.runner.harness.harness_telemetry_plan import HarnessTelemetryNames, HarnessTelemetryPlan
from winter_fleet.runner.harness.offline_compatibility import ICompatibilityCorpus
from winter_fleet.runner.harness.process_launch import IProcessLauncher
from winter_fleet.runner.harness.registry import HarnessAssembly, HarnessBinding
from winter_fleet.runner.harness.sentinel import SentinelLaunch
from winter_fleet.runner.harness.transcript import TranscriptErrorFactory
from winter_fleet.runner.process.child_processes import IChildProcesses
from winter_fleet.runner.process.probe import IProcessProbe


def _config_home(shared: SharedHarnessInputs) -> Path:
    return user_config_dir(shared.worker_env.variables) or Path.home() / ".claude"


@domain_model
@dataclass(frozen=True)
class ClaudeCodeDeclaration:
    """Claude Code, declared once."""

    @property
    def harness_id(self) -> str:
        return CLAUDE_CODE_HARNESS_ID

    @property
    def sign_in_env(self) -> tuple[str, ...]:
        return (
            CLAUDE_CONFIG_DIR_VARIABLE,
            "ANTHROPIC_API_KEY",
            "ANTHROPIC_AUTH_TOKEN",
            "ANTHROPIC_BASE_URL",
            "CLAUDE_CODE_OAUTH_TOKEN",
        )

    @property
    def sentinel_launch(self) -> SentinelLaunch:
        return CLAUDE_SENTINEL

    @property
    def service_version(self) -> bool:
        return False

    @property
    def normalizer_version(self) -> str:
        return NORMALIZER_VERSION

    @property
    def bundle_layout(self) -> HarnessLayout:
        return CLAUDE_CODE_BUNDLE_LAYOUT

    @property
    def telemetry_names(self) -> HarnessTelemetryNames:
        return CLAUDE_CODE_TELEMETRY_NAMES

    def telemetry_plan(self, section: ClaudeCodeSection, shared: SharedHarnessInputs) -> HarnessTelemetryPlan:
        return plan_harness_telemetry(
            section,
            worker_env=shared.worker_env,
            bundle=shared.bundle,
            runner_environ=shared.runner_environ,
            enabled=shared.harness_telemetry_enabled,
        )

    def assemble(
        self,
        section: ClaudeCodeSection,
        shared: SharedHarnessInputs,
        *,
        process: IProcessProbe,
        launcher: IProcessLauncher,
        children: IChildProcesses,
        clock: IClock,
        monotonic_clock: IMonotonicClock,
        health_roots: tuple[str, ...],
        corpus: ICompatibilityCorpus,
        versions: IVersionProbe,
    ) -> HarnessAssembly:
        # Claude Code admits by its own version range, not a committed corpus — `corpus` goes unread.
        del clock, monotonic_clock, corpus
        configured_home = shared.worker_env.variables.get(CLAUDE_CONFIG_DIR_VARIABLE)
        if configured_home and not Path(configured_home).is_absolute():
            raise ValueError("worker CLAUDE_CONFIG_DIR must be an absolute path")
        projects_root = shared.transcripts_root or str(_config_home(shared) / "projects")
        transcript_source = ClaudeCodeTranscriptSource(
            projects_root,
            TranscriptErrorFactory(get_logger("winter_fleet.runner.harness.transcript")),
            section.transcript_limits,
        )
        adapter = ClaudeCodeAdapter(
            binary=section.binary,
            settings_path=section.worker_settings_path,
            bundle=ClaudeCodeBundleDelivery.of(shared.bundle),
            autonomy=shared.autonomy,
            permission_mode=section.permission_mode,
            model=section.default_model,
            worker_env=shared.worker_env,
            model_aliases=section.model_aliases,
            effort_aliases=section.effort_aliases,
            supported_models=section.supported_models,
            transcript_source=transcript_source,
            transcript_root=projects_root,
            bundle_path=str(shared.bundle.path) if shared.bundle is not None else None,
            process=process,
            launcher=launcher,
            versions=versions,
            harness_telemetry=self.telemetry_plan(section, shared),
        )
        probes = tuple(
            ClaudeCodeHealthProbe(
                binary=section.binary,
                credentials_path=section.credentials_path or str(_config_home(shared) / ".credentials.json"),
                ambient_sources=claude_code_ambient_sources(shared.worker_env, spawn_root=root),
                permission_mode=claude_code_permission_mode(shared.autonomy, section.permission_mode),
                versions=versions,
            )
            for root in health_roots
        )
        return HarnessAssembly(
            binding=HarnessBinding(adapter=adapter, transcript_source=transcript_source, execution_observation=adapter),
            health_probes=probes,
        )

    @property
    def health_varies_by_spawn_root(self) -> bool:
        return True

    def publish_layout(self, section: ClaudeCodeSection, *, autonomy: Autonomy, runtime_root: Path) -> HarnessLayout:
        return claude_code_bundle_layout(claude_code_permission_mode(autonomy, section.permission_mode))

    def scaffold_runtime(self, section: ClaudeCodeSection, root: Path, *, worker_shell: str) -> None:
        # Written idempotently: the content is versioned with the runner, so re-running
        # `init` refreshes it to head.
        (root / WORKER_SETTINGS_FILENAME).write_text(WorkerSettings.of().json)

    def diagnostics(
        self, section: ClaudeCodeSection, shared: SharedHarnessInputs, *, spawn_root: str
    ) -> tuple[str, ...]:
        if not section.enabled:
            return ()
        conflicts = claude_code_config_conflicts(
            shared.worker_env, autonomy=shared.autonomy, override=section.permission_mode, spawn_root=spawn_root
        )
        return tuple(f"claude-code config conflict: {conflict}" for conflict in conflicts)

    def unbundled_status(self, section: ClaudeCodeSection) -> tuple[str, ...]:
        return (f"worker settings file in effect: {section.worker_settings_path}",)

    def snapshot_status(self, snapshot: Path, sources: tuple[HarnessSource, ...]) -> tuple[str, ...]:
        source = next((s for s in sources if s.dirname == CLAUDE_CODE_BUNDLE_LAYOUT.dirname), None)
        if source is None:
            return ()
        delivery = ClaudeCodeBundleDelivery.at(snapshot / source.dirname, source.entry_points)
        return (
            f"claude-code effective settings: {delivery.settings}",
            f"claude-code flags: {' '.join(delivery.argv())}",
        )


CLAUDE_CODE_DECLARATION = ClaudeCodeDeclaration()

__all__ = ["CLAUDE_CODE_DECLARATION", "ClaudeCodeDeclaration"]

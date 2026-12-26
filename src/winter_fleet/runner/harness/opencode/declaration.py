"""The OpenCode 1 binding's declaration — the one approved site constructing
:class:`OpenCodeAdapter` and its health probe (``tests/guards/test_layering.py``)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from winter_fleet.foundation.clock import IClock, IMonotonicClock
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.harness.admission import version_admitted
from winter_fleet.runner.harness.autonomy import Autonomy
from winter_fleet.runner.harness.binding_selection import IVersionProbe
from winter_fleet.runner.harness.bundle import BundleSnapshot, HarnessLayout, HarnessSource
from winter_fleet.runner.harness.declaration import SharedHarnessInputs
from winter_fleet.runner.harness.harness_telemetry_plan import HarnessTelemetryNames, HarnessTelemetryPlan
from winter_fleet.runner.harness.offline_compatibility import ICompatibilityCorpus
from winter_fleet.runner.harness.opencode.adapter import OpenCodeAdapter
from winter_fleet.runner.harness.opencode.bundle import OPENCODE_BUNDLE_LAYOUT, opencode_bundle_layout
from winter_fleet.runner.harness.opencode.compatibility.probe import ADMITTED_OPENCODE_RANGE
from winter_fleet.runner.harness.opencode.health import OpenCodeHealthProbe
from winter_fleet.runner.harness.opencode.model_limits import FileOpenCodeModelLimitsCatalog
from winter_fleet.runner.harness.opencode.paths import resolve_opencode_auth_path, resolve_opencode_store_path
from winter_fleet.runner.harness.opencode.permissions.permission_resolver import SubprocessOpenCodePermissionResolver
from winter_fleet.runner.harness.opencode.plugin import (
    PLUGIN_DIRNAME,
    PLUGIN_FILENAME,
    plugin_reference,
    write_plugin,
)
from winter_fleet.runner.harness.opencode.section import OPENCODE_HARNESS_ID, OpenCodeSection
from winter_fleet.runner.harness.opencode.transcript.export import SubprocessOpenCodeExporter
from winter_fleet.runner.harness.opencode.transcript.normalizer import NORMALIZER_VERSION
from winter_fleet.runner.harness.opencode.transcript.transcript_source import OpenCodeTranscriptSource
from winter_fleet.runner.harness.opencode.usage.descendant_usage import OpenCodeDescendantUsage
from winter_fleet.runner.harness.opencode.usage.price_cache import FileOpenCodePriceCatalog, resolve_price_cache_path
from winter_fleet.runner.harness.opencode.version import normalize_opencode_version
from winter_fleet.runner.harness.opencode.worker_config import write_worker_config
from winter_fleet.runner.harness.process_launch import IProcessLauncher
from winter_fleet.runner.harness.registry import HarnessAssembly, HarnessBinding
from winter_fleet.runner.harness.transcript import TranscriptErrorFactory
from winter_fleet.runner.process.child_processes import IChildProcesses
from winter_fleet.runner.process.probe import IProcessProbe


def _bundled_source(bundle: BundleSnapshot | None) -> HarnessSource | None:
    """The injected snapshot's ``opencode`` directory, or ``None`` when the bundle supplies none. ``compose`` writes
    ``opencode.json`` into every published ``opencode/`` directory, whatever entry points the operator supplied."""
    if bundle is None:
        return None
    return next((source for source in bundle.harnesses if source.dirname == OPENCODE_BUNDLE_LAYOUT.dirname), None)


@domain_model
@dataclass(frozen=True)
class OpenCodeDeclaration:
    """OpenCode, declared once."""

    @property
    def harness_id(self) -> str:
        return OPENCODE_HARNESS_ID

    @property
    def sign_in_env(self) -> tuple[str, ...]:
        return ("XDG_DATA_HOME",)

    @property
    def sentinel_launch(self) -> None:
        return None

    @property
    def service_version(self) -> bool:
        return False

    @property
    def normalizer_version(self) -> str:
        return NORMALIZER_VERSION

    @property
    def bundle_layout(self) -> HarnessLayout:
        return OPENCODE_BUNDLE_LAYOUT

    @property
    def telemetry_names(self) -> HarnessTelemetryNames | None:
        return None

    def telemetry_plan(self, section: OpenCodeSection, shared: SharedHarnessInputs) -> HarnessTelemetryPlan:
        return HarnessTelemetryPlan()

    def version_binary(self, section: OpenCodeSection) -> str:
        return section.binary

    def admits_version(self, raw: str | None) -> bool:
        version = normalize_opencode_version(raw)
        return version is not None and version_admitted(version, ADMITTED_OPENCODE_RANGE)

    def assemble(
        self,
        section: OpenCodeSection,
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
        """Build the adapter over the one runner-owned ``process``/``launcher`` pair every binding
        receives, and the one health probe every root shares."""
        del clock, health_roots
        worker_env = shared.worker_env
        tool_env = worker_env.tool()
        exporter = SubprocessOpenCodeExporter(binary=section.binary, children=children, env=tool_env)
        transcript_source = OpenCodeTranscriptSource(
            exporter,
            TranscriptErrorFactory(get_logger("winter_fleet.runner.harness.transcript")),
        )
        cache_path = resolve_price_cache_path(worker_env.variables)
        price_catalog = FileOpenCodePriceCatalog(cache_path) if cache_path is not None else None
        source = _bundled_source(shared.bundle)
        adapter = OpenCodeAdapter(
            binary=section.binary,
            worker_env=worker_env,
            model_aliases=section.model_aliases,
            effort_aliases=section.effort_aliases,
            supported_models=section.supported_models,
            worker_config_path=(
                str(source.effective_dir / "opencode.json") if source is not None else section.worker_config_path
            ),
            effective_config_dir=str(source.effective_dir) if source is not None else None,
            autonomy=shared.autonomy,
            transcript_source=transcript_source,
            transcript_root=shared.transcripts_root,
            bundle_path=str(shared.bundle.path) if shared.bundle is not None else None,
            price_catalog=price_catalog,
            limits_catalog=FileOpenCodeModelLimitsCatalog(cache_path) if cache_path is not None else None,
            descendant_usage=OpenCodeDescendantUsage(exporter),
            permission_resolver=SubprocessOpenCodePermissionResolver(binary=section.binary, children=children),
            process=process,
            launcher=launcher,
            versions=versions,
            monotonic_clock=monotonic_clock,
        )
        # The file a spawned worker would read: its allowlisted env, not the daemon's own.
        auth_path = (
            Path(section.auth_path)
            if section.auth_path is not None
            else resolve_opencode_auth_path(shared.worker_env.variables)
        )
        probe = OpenCodeHealthProbe(
            binary=section.binary,
            auth_path=auth_path,
            corpus=corpus,
            versions=versions,
            store_path=resolve_opencode_store_path(shared.worker_env.variables),
        )
        return HarnessAssembly(
            binding=HarnessBinding(adapter=adapter, transcript_source=transcript_source, execution_observation=adapter),
            health_probes=(probe,),
        )

    @property
    def health_varies_by_spawn_root(self) -> bool:
        return False

    def publish_layout(self, section: OpenCodeSection, *, autonomy: Autonomy, runtime_root: Path) -> HarnessLayout:
        return opencode_bundle_layout(section.worker_config_at(runtime_root))

    def scaffold_runtime(self, section: OpenCodeSection, root: Path, *, worker_shell: str) -> None:
        # The runner-owned plugin and the permission/plugin document referencing it, never
        # inside a project repository.
        plugin_path = root / PLUGIN_DIRNAME / PLUGIN_FILENAME
        write_plugin(plugin_path)
        write_worker_config(
            section.worker_config_at(root), shell=worker_shell, plugins=(plugin_reference(plugin_path),)
        )

    def diagnostics(self, section: OpenCodeSection, shared: SharedHarnessInputs, *, spawn_root: str) -> tuple[str, ...]:
        return ()

    def unbundled_status(self, section: OpenCodeSection) -> tuple[str, ...]:
        return (f"opencode worker config in effect: {section.worker_config_path}",)

    def snapshot_status(self, snapshot: Path, sources: tuple[HarnessSource, ...]) -> tuple[str, ...]:
        return ()


OPENCODE_DECLARATION = OpenCodeDeclaration()

__all__ = ["OPENCODE_DECLARATION", "OpenCodeDeclaration"]

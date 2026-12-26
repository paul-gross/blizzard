"""A harness declaration in two halves: its config section — what a binding reads from the TOML,
emits, scaffolds, and whether it is enabled (:class:`IHarnessSectionKind`, :class:`HarnessSection`) —
and its construction, what a binding builds or reports from that section plus the runner-wide inputs
every binding shares (:class:`IHarnessDeclaration`). A consumer iterates
:func:`~winter_fleet.runner.harness.wiring.harness_catalog` and never names a binding; adding a harness is
one adapter package under ``harness/`` declaring both halves, and one entry in :mod:`.wiring`."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypeVar, runtime_checkable

from winter_fleet.foundation.clock import IClock, IMonotonicClock
from winter_fleet.foundation.config_keys import ConfigKey, ConfigView
from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.harness.autonomy import Autonomy
from winter_fleet.runner.harness.bundle import BundleSnapshot, HarnessLayout, HarnessSource
from winter_fleet.runner.harness.harness_telemetry_plan import HarnessTelemetryNames, HarnessTelemetryPlan
from winter_fleet.runner.harness.offline_compatibility import ICompatibilityCorpus
from winter_fleet.runner.harness.process_launch import IProcessLauncher
from winter_fleet.runner.harness.registry import HarnessAssembly
from winter_fleet.runner.harness.sentinel import SentinelLaunch
from winter_fleet.runner.process.child_env import AllowlistedEnv
from winter_fleet.runner.process.child_processes import IChildProcesses
from winter_fleet.runner.process.probe import IProcessProbe

if TYPE_CHECKING:
    from winter_fleet.runner.harness.binding_selection import IVersionProbe


@domain_model
@dataclass(frozen=True)
class RuntimeFile:
    """One file a binding's ``scaffold_runtime`` writes under the host root: its ``path`` and what it ``holds``."""

    path: str
    holds: str


@domain_model
@dataclass(frozen=True)
class RunnerPathKey:
    """A key of a ``[[runner]]`` that names a file or directory: its path under the runner, such as
    ``("harness", "config_dir")``, and the parsed field it fills, as ``<class>.<field>``."""

    key: tuple[str, ...]
    field: str


class HarnessSection(Protocol):
    """One binding's parsed config section — the facts a consumer reads off it without
    knowing which binding it is."""

    @property
    def harness_id(self) -> str: ...

    @property
    def binary(self) -> str:
        """Configured executable for this harness."""
        ...

    @property
    def enabled(self) -> bool:
        """False excludes the binding from new work and advertisement; active sessions may require recovery."""
        ...

    @property
    def configured_tiers(self) -> tuple[tuple[str, str], ...]:
        """The operator's tier -> native model mapping this binding was configured with."""
        ...

    def autonomy_override(self) -> str | None:
        """The name of a legacy key overriding ``[harness] autonomy`` for this binding;
        ``None`` when the shared posture applies unaltered."""
        ...

    def root_toml(self) -> str:
        """The section's legacy top-level lines, emitted among the root keys."""
        ...

    def table_toml(self) -> str:
        """The section's own tables, emitted after the shared ones."""
        ...

    def settings_values(self) -> dict[str, object]:
        """Parsed values keyed by their runner settings record paths."""
        ...


class IHarnessSectionKind(Protocol):
    """How one binding's section is read, defaulted, and scaffolded."""

    @property
    def harness_id(self) -> str: ...

    @property
    def table(self) -> str:
        """The TOML table the section lives under."""
        ...

    @property
    def keys(self) -> tuple[ConfigKey, ...]:
        """Every key the section reads, relative to a ``[[runner]]`` — its own table's and any legacy root keys."""
        ...

    @property
    def runtime_files(self) -> tuple[RuntimeFile, ...]:
        """Every file the binding's ``scaffold_runtime`` writes under the host root, across its family."""
        ...

    @property
    def path_keys(self) -> tuple[RunnerPathKey, ...]:
        """The ``[[runner]]`` keys of the binding's section that name a file or directory."""
        ...

    def parse(self, document: ConfigView, *, root: Path, path: Path) -> HarnessSection:
        """Read the section from the whole ``[[runner]]`` ``document`` — a binding may claim legacy root
        keys — raising :class:`ConfigError` on a conflict among them."""
        ...

    def default(self) -> HarnessSection: ...

    def scaffold(self, root: Path, environ: Mapping[str, str]) -> HarnessSection:
        """The section a fresh ``runner init`` at ``root`` writes, seeded from ``environ``."""
        ...


SectionT_contra = TypeVar("SectionT_contra", bound=HarnessSection, contravariant=True)


@domain_model
@dataclass(frozen=True)
class SharedHarnessInputs:
    """The runner-wide knobs every binding reads — never carried by a binding's own section."""

    #: The runner runtime root.
    root: Path
    #: `[harness] autonomy`, the approval posture each binding translates into its own terms.
    autonomy: Autonomy
    #: `[harness] config_dir`, the operator's bundle; `None` is no bundle.
    config_dir: Path | None
    #: The one allowlisted env every runner-spawned child is built from.
    worker_env: AllowlistedEnv
    #: Where the harness writes session transcripts; empty is the binding's own default.
    transcripts_root: str
    #: The snapshot this process published at startup, when it published one.
    bundle: BundleSnapshot | None = None
    #: `[tracing] harness_telemetry` together with platform tracing — whether a binding captures its telemetry.
    harness_telemetry_enabled: bool = False
    #: The runner's own environ, where a binding finds whether it has a destination to capture a signal to.
    runner_environ: Mapping[str, str] = field(default_factory=dict[str, str])
    #: The id the runner is served under, which a binding stamps on what it creates.
    runner_id: str = ""


class IHarnessDeclaration(Protocol[SectionT_contra]):
    """One harness binding, declared in one place; ``bzh:pluggable-seams`` owns its selection lifetime."""

    @property
    def harness_id(self) -> str: ...

    @property
    def sign_in_env(self) -> tuple[str, ...]:
        """Worker environment names needed for this binding's sign-in."""
        ...

    @property
    def sentinel_launch(self) -> SentinelLaunch | None:
        """Only a binding that supplies a restricted launch can be offered sentinel work."""
        return None

    @property
    def service_version(self) -> bool:
        """Whether advertised versions also depend on an answering service."""
        ...

    @property
    def normalizer_version(self) -> str:
        """The version stamped on every transcript segment this binding's normalizer emits."""
        ...

    @property
    def bundle_layout(self) -> HarnessLayout:
        """The binding's bundle directory and entry points, without runner composition."""
        ...

    @property
    def telemetry_names(self) -> HarnessTelemetryNames | None:
        """What the binding's own telemetry arrives under; ``None`` for a binding that exports none."""
        ...

    def telemetry_plan(self, section: SectionT_contra, shared: SharedHarnessInputs) -> HarnessTelemetryPlan:
        """What the binding does with each telemetry signal's exporter under ``section`` and ``shared``."""
        ...

    @property
    def health_varies_by_spawn_root(self) -> bool:
        """Whether this binding's health reads anything of the root its workers start in; one that does not is probed
        once for every root, so a check reaching a service runs once per evaluation."""
        ...

    def assemble(
        self,
        section: SectionT_contra,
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
        """The binding's adapter and transcript source, and one health probe per root of ``health_roots`` in its
        order, built once for one harness set so what they share is one object; ``launcher`` starts its worker, judge
        and resume children, ``children`` every other child it runs (version probes, exports, resolvers), ``clock`` is
        the runner's and ``monotonic_clock`` measures its deadlines. Building runs nothing: no child, no service, no
        health evaluation."""
        ...

    def publish_layout(self, section: SectionT_contra, *, autonomy: Autonomy, runtime_root: Path) -> HarnessLayout:
        """The bundle layout with this binding's runner wiring composed in at publish."""
        ...

    def scaffold_runtime(self, section: SectionT_contra, root: Path, *, worker_shell: str) -> None:
        """Write the runner-owned files ``runner init`` keeps current under ``root``; idempotent. ``worker_shell`` is
        the runner's ``[worker] shell``, for a harness that carries it in a file."""
        ...

    def diagnostics(self, section: SectionT_contra, shared: SharedHarnessInputs, *, spawn_root: str) -> tuple[str, ...]:
        """Lines naming each ambient setting that defeats the runner's wiring."""
        ...

    def unbundled_status(self, section: SectionT_contra) -> tuple[str, ...]:
        """Lines naming the runner-owned files in effect with no bundle."""
        ...

    def snapshot_status(self, snapshot: Path, sources: tuple[HarnessSource, ...]) -> tuple[str, ...]:
        """Lines naming what a worker is delivered from the published ``snapshot``."""
        ...


@runtime_checkable
class IVersionSelectedDeclaration(IHarnessDeclaration[SectionT_contra], Protocol[SectionT_contra]):
    """A declaration one of several sharing a harness id, chosen by the version its configured binary reports."""

    def version_binary(self, section: SectionT_contra) -> str:
        """The binary whose ``--version`` chooses among the harness id's declarations."""
        ...

    def admits_version(self, raw: str | None) -> bool:
        """Whether one raw ``--version`` output is a version this declaration binds."""
        ...


__all__ = [
    "HarnessSection",
    "IHarnessDeclaration",
    "IHarnessSectionKind",
    "IVersionSelectedDeclaration",
    "SharedHarnessInputs",
]

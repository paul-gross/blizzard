"""The one harness module naming the adapter packages, :mod:`.claude_code`, :mod:`.opencode` and :mod:`.opencode_v2`
(``bzh:pluggable-seams``). :data:`HARNESS_SECTION_KINDS` declares the harness order once; :func:`harness_families`
pairs each section kind with its declarations by id, several where the binary's version chooses, and a
:class:`BindingSelection` names the one each runner composes. A declaration's own graph loads on first use."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import Executor
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from winter_fleet.foundation.clock import IClock, IMonotonicClock
from winter_fleet.foundation.config_keys import ConfigView
from winter_fleet.foundation.registry.interface import Lifetime, Ref, Registry, port, unsupplied
from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.config_table import ConfigError
from winter_fleet.runner.harness.adapter import EverySpawnRootProbe, IHarnessHealthProbe
from winter_fleet.runner.harness.autonomy import Autonomy
from winter_fleet.runner.harness.binding_selection import (
    BindingSelection,
    HarnessFamilies,
    IVersionProbe,
    select_bindings,
)
from winter_fleet.runner.harness.bundle import (
    BundleSnapshot,
    HarnessBundleNotPublished,
    HarnessLayout,
    HarnessSource,
)
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_SECTION
from winter_fleet.runner.harness.claude_code.telemetry import RUNNER_OWNED_NAMES
from winter_fleet.runner.harness.declaration import (
    HarnessSection,
    IHarnessDeclaration,
    IHarnessSectionKind,
    IVersionSelectedDeclaration,
    SharedHarnessInputs,
)
from winter_fleet.runner.harness.harness_set import HarnessSets
from winter_fleet.runner.harness.harness_shared import IDENTITY_VARIABLES, TRACEPARENT_VARIABLE, WINTER_OTEL_PREFIX
from winter_fleet.runner.harness.harness_telemetry_plan import HarnessTelemetryNames, HarnessTelemetryPlan
from winter_fleet.runner.harness.health import HarnessHealthResult
from winter_fleet.runner.harness.health_cache import IReadHarnessHealth
from winter_fleet.runner.harness.internal.bundle_publisher import (
    inspect_bundle,
    load_published_bundle,
    publish_bundle,
    published_snapshot,
)
from winter_fleet.runner.harness.internal.process_launcher import ProcessLauncher
from winter_fleet.runner.harness.internal.version_probe import VersionProbe
from winter_fleet.runner.harness.offline_compatibility import ICompatibilityCorpus
from winter_fleet.runner.harness.opencode.section import OPENCODE_CONFIG_VARIABLES, OPENCODE_SECTION
from winter_fleet.runner.harness.registry import (
    HarnessBinding,
    HarnessRegistry,
    ICurrentHarnessRegistry,
    IHarnessKnownRegistry,
    IHarnessRegistry,
    IHarnessSelfTestRegistry,
)
from winter_fleet.runner.harness.selftest_result import IReadSelfTestResultRepository, IWriteSelfTestResultRepository
from winter_fleet.runner.harness.workspace_prompts import (
    IReadWorkspacePromptRepository,
    IWriteWorkspacePromptRepository,
)
from winter_fleet.runner.process.child_env import (
    CLAUDE_CODE_SHELL_VARIABLE,
    FLEET_SESSION_NAMES,
    PATH_VARIABLE,
    AllowlistedEnv,
    ChildEnv,
)
from winter_fleet.runner.process.child_processes import IChildProcesses
from winter_fleet.runner.process.probe import IProcessProbe

#: The catalog order: Claude Code first.
HARNESS_SECTION_KINDS: tuple[IHarnessSectionKind, ...] = (CLAUDE_CODE_SECTION, OPENCODE_SECTION)

#: Each file ``scaffold_runtime`` writes under the host root — its path there and what it holds — across the catalog.
HARNESS_RUNTIME_FILES: tuple[tuple[str, str], ...] = tuple(
    (file.path, file.holds) for kind in HARNESS_SECTION_KINDS for file in kind.runtime_files
)


@domain_model
@dataclass(frozen=True)
class HarnessSections:
    """Every binding's parsed section, in catalog order."""

    sections: tuple[HarnessSection, ...]

    @classmethod
    def defaults(cls) -> HarnessSections:
        return cls(tuple(kind.default() for kind in HARNESS_SECTION_KINDS))

    @classmethod
    def scaffold(cls, root: Path, environ: Mapping[str, str]) -> HarnessSections:
        return cls(tuple(kind.scaffold(root, environ) for kind in HARNESS_SECTION_KINDS))

    @classmethod
    def parse(cls, document: ConfigView, *, root: Path, path: Path) -> HarnessSections:
        """Every section read from ``document``; refuses a document enabling no binding."""
        parsed = cls(tuple(kind.parse(document, root=root, path=path) for kind in HARNESS_SECTION_KINDS))
        if not any(section.enabled for section in parsed):
            tables = " and ".join(f"'[{kind.table}].enabled'" for kind in HARNESS_SECTION_KINDS)
            quantity = "both" if len(HARNESS_SECTION_KINDS) == 2 else "all"
            raise ConfigError(f"{tables} are {quantity} false; enable at least one")
        return parsed

    def of(self, harness_id: str) -> HarnessSection:
        """The section for ``harness_id``; a binding absent here reads as its default section."""
        for section in self.sections:
            if section.harness_id == harness_id:
                return section
        return next(kind.default() for kind in HARNESS_SECTION_KINDS if kind.harness_id == harness_id)

    def replaced(self, section: HarnessSection) -> HarnessSections:
        """These sections with ``section`` standing in for its binding's own."""
        return HarnessSections(
            tuple(
                section if kind.harness_id == section.harness_id else self.of(kind.harness_id)
                for kind in HARNESS_SECTION_KINDS
            )
        )

    def __iter__(self) -> Iterator[HarnessSection]:
        return iter(self.of(kind.harness_id) for kind in HARNESS_SECTION_KINDS)


@domain_model
@dataclass(frozen=True)
class HarnessSettings:
    """The runner-wide values every binding is built from: the runner ``root``, the worker
    ``autonomy``, the operator bundle's ``config_dir``, the allowlisted ``worker_env``, the
    ``transcripts_root``, every binding's parsed ``sections``, and the ``runner_id`` it is served under."""

    root: Path
    autonomy: Autonomy
    config_dir: Path | None
    worker_env: AllowlistedEnv
    transcripts_root: str
    sections: HarnessSections
    #: The id the runner is served under.
    runner_id: str = ""


@cache
def harness_families() -> HarnessFamilies:
    """Each harness id's declarations in catalog order, the first chosen unless the binary's version names another —
    each adapter's graph loads on the first call."""
    from winter_fleet.runner.harness.claude_code.declaration import CLAUDE_CODE_DECLARATION
    from winter_fleet.runner.harness.opencode.declaration import OPENCODE_DECLARATION
    from winter_fleet.runner.harness.opencode_v2.declaration import OPENCODE_V2_DECLARATION

    families: dict[str, tuple[IHarnessDeclaration[Any], ...]] = {}
    for declaration in (CLAUDE_CODE_DECLARATION, OPENCODE_DECLARATION, OPENCODE_V2_DECLARATION):
        families[declaration.harness_id] = (*families.get(declaration.harness_id, ()), declaration)
    if set(families) != {kind.harness_id for kind in HARNESS_SECTION_KINDS}:
        raise RuntimeError("every harness section kind needs a declaration, and every declaration a section")
    if any(
        len(family) > 1 and not all(isinstance(member, IVersionSelectedDeclaration) for member in family)
        for family in families.values()
    ):
        raise RuntimeError("every declaration sharing a harness id must be chosen by its binary's version")
    return {kind.harness_id: families[kind.harness_id] for kind in HARNESS_SECTION_KINDS}


def harness_catalog() -> tuple[IHarnessDeclaration[Any], ...]:
    """Every harness declaration, in catalog order — each version-chosen declaration among them."""
    return tuple(declaration for family in harness_families().values() for declaration in family)


def select_harness_bindings(
    sections: HarnessSections,
    *,
    versions: IVersionProbe,
) -> BindingSelection:
    """Select declarations for ``sections`` using version evidence shared by the assembly.

    See ``bzh:pluggable-seams`` for selection ownership."""
    by_id = {section.harness_id: section for section in sections}
    return select_bindings(harness_families(), by_id, versions)


def version_probe(children: IChildProcesses, env: ChildEnv) -> IVersionProbe:
    """Each binary's ``--version``, run under ``env`` by ``children``."""
    return VersionProbe(children, env)


def first_bindings() -> BindingSelection:
    """Each harness id's first declaration — the explicit choice of a caller composing no runner, which probes no
    binary. A caller composing a runner passes the selection made for it instead."""
    return BindingSelection.first(harness_families())


def declared(
    sections: HarnessSections, selection: BindingSelection
) -> Iterator[tuple[IHarnessDeclaration[Any], HarnessSection]]:
    """Each chosen declaration paired with its parsed section, in catalog order."""
    for harness_id in harness_families():
        yield selection.of(harness_id), sections.of(harness_id)


def enabled(
    sections: HarnessSections, selection: BindingSelection
) -> Iterator[tuple[IHarnessDeclaration[Any], HarnessSection]]:
    """:func:`declared`, narrowed to the bindings their sections enable."""
    return ((declaration, section) for declaration, section in declared(sections, selection) if section.enabled)


def declared_normalizer_versions() -> tuple[str, ...]:
    """Every binding's transcript normalizer version, in catalog order."""
    return tuple(declaration.normalizer_version for declaration in harness_catalog())


def configured_tiers(sections: HarnessSections) -> dict[str, tuple[tuple[str, str], ...]]:
    """Each binding's configured tier mapping, keyed by harness id."""
    return {section.harness_id: section.configured_tiers for section in sections}


def bundle_layouts(selection: BindingSelection) -> tuple[HarnessLayout, ...]:
    """Each harness id's bundle layout under ``selection``, without runner composition."""
    return tuple(selection.of(harness_id).bundle_layout for harness_id in harness_families())


def bundle_composition_inputs(sections: HarnessSections, *, autonomy: Autonomy, root: Path) -> tuple[Path, ...]:
    """External compose inputs for all declarations that could be selected for these sections."""
    return tuple(
        dict.fromkeys(
            path
            for section in sections
            for declaration in harness_families()[section.harness_id]
            for path in declaration.publish_layout(section, autonomy=autonomy, runtime_root=root).composition_inputs
        )
    )


def declared_telemetry_names() -> tuple[HarnessTelemetryNames, ...]:
    """The names every binding's own telemetry arrives under, in catalog order — enabled or not.

    Catalog-wide on purpose: the telemetry receiver admitting these names is one host-level singleton,
    built before any runner and serving every runner's leases, so it cannot narrow to one runner's
    enabled bindings. :func:`combined_telemetry_plan` is the per-runner, enabled-only status read."""
    named = (declaration.telemetry_names for declaration in harness_catalog())
    return tuple(dict.fromkeys(names for names in named if names is not None))


def combined_telemetry_plan(
    settings: HarnessSettings,
    *,
    selection: BindingSelection,
    bundle: BundleSnapshot | None = None,
    harness_telemetry_enabled: bool = False,
    runner_environ: Mapping[str, str] | None = None,
) -> HarnessTelemetryPlan:
    """What the enabled bindings together do with each telemetry signal, the most engaged outcome per signal.

    Per runner and enabled bindings only, so it reads off for a runner with no enabled binding that ships
    telemetry — even though the host's receiver still admits that binding's names
    (:func:`declared_telemetry_names`, catalog-wide). The two answer different questions; neither is wrong."""
    shared = shared_inputs(
        settings,
        bundle=bundle,
        harness_telemetry_enabled=harness_telemetry_enabled,
        runner_environ=runner_environ,
    )
    return HarnessTelemetryPlan.combine(
        declaration.telemetry_plan(section, shared) for declaration, section in enabled(settings.sections, selection)
    )


def shared_inputs(
    settings: HarnessSettings,
    *,
    bundle: BundleSnapshot | None = None,
    harness_telemetry_enabled: bool = False,
    runner_environ: Mapping[str, str] | None = None,
) -> SharedHarnessInputs:
    """The runner-wide inputs ``settings`` hands every binding."""
    return SharedHarnessInputs(
        root=settings.root,
        autonomy=settings.autonomy,
        config_dir=settings.config_dir,
        worker_env=settings.worker_env,
        transcripts_root=settings.transcripts_root,
        bundle=bundle,
        harness_telemetry_enabled=harness_telemetry_enabled,
        runner_environ=runner_environ or {},
        runner_id=settings.runner_id,
    )


def build_production_harnesses(
    settings: HarnessSettings,
    *,
    selection: BindingSelection,
    executor: Executor,
    process: IProcessProbe,
    children: IChildProcesses,
    clock: IClock,
    monotonic_clock: IMonotonicClock,
    spawn_roots: Sequence[str],
    corpus: ICompatibilityCorpus,
    bundle: BundleSnapshot | None = None,
    harness_telemetry_enabled: bool = False,
    runner_environ: Mapping[str, str] | None = None,
    versions: IVersionProbe,
) -> tuple[HarnessRegistry, dict[str, IHarnessHealthProbe]]:
    """Assemble every enabled binding ``selection`` chose for one harness set, over one shared probe/launcher pair:
    its registry, and each binding's health probe by harness id. The process graph owns the injected executor and
    probe for the lifetime of every child launch. A binding whose health reads the spawn root is probed at every
    distinct root of ``spawn_roots`` — the empty root when there is none — and one that does not at the first alone;
    each admits versions against ``corpus``. ``bundle`` is the snapshot this process published at startup;
    ``harness_telemetry_enabled`` and ``runner_environ`` are what each binding derives its own telemetry plan from.
    Insertion follows the catalog order."""
    launcher = ProcessLauncher(process, executor=executor, children=children)
    shared = shared_inputs(
        settings,
        bundle=bundle,
        harness_telemetry_enabled=harness_telemetry_enabled,
        runner_environ=runner_environ,
    )
    if settings.config_dir is not None and bundle is None:
        raise ValueError("a harness config_dir is set but no bundle snapshot was supplied; publish or load it first")
    roots = tuple(dict.fromkeys(spawn_roots)) or ("",)
    bindings: dict[str, HarnessBinding] = {}
    probes: dict[str, IHarnessHealthProbe] = {}
    for declaration, section in enabled(settings.sections, selection):
        health_roots = roots if declaration.health_varies_by_spawn_root else roots[:1]
        assembly = declaration.assemble(
            section,
            shared,
            process=process,
            launcher=launcher,
            children=children,
            clock=clock,
            monotonic_clock=monotonic_clock,
            health_roots=health_roots,
            corpus=corpus,
            versions=versions,
        )
        if len(assembly.health_probes) != len(health_roots):
            raise RuntimeError(
                f"harness {declaration.harness_id!r} assembled {len(assembly.health_probes)} health probes "
                f"for {len(health_roots)} spawn roots; it owes one per root"
            )
        bindings[declaration.harness_id] = assembly.binding
        each = assembly.health_probes
        probes[declaration.harness_id] = each[0] if len(each) == 1 else EverySpawnRootProbe(each)
    return HarnessRegistry(bindings), probes


def publish_harness_bundle(
    config_dir: Path,
    runtime_root: Path,
    *,
    selection: BindingSelection,
    autonomy: Autonomy = Autonomy.Dangerous,
    sections: HarnessSections | None = None,
) -> BundleSnapshot:
    """Load ``config_dir`` against every binding's layout and publish it under ``runtime_root``,
    composing each binding's runner wiring in from its own section (each defaulted when
    ``sections`` is absent) and the shared ``autonomy``."""
    parsed = sections or HarnessSections.defaults()
    layouts = tuple(
        declaration.publish_layout(section, autonomy=autonomy, runtime_root=runtime_root)
        for declaration, section in declared(parsed, selection)
    )
    return publish_bundle(config_dir, runtime_root, layouts)


def inspect_harness_bundle(config_dir: Path, selection: BindingSelection) -> tuple[HarnessSource, ...]:
    """Validate ``config_dir`` against each chosen binding's layout without publishing."""
    return inspect_bundle(config_dir, bundle_layouts(selection))


def load_published_harness_bundle(
    config_dir: Path, runtime_root: Path, *, selection: BindingSelection
) -> BundleSnapshot:
    """The already-published snapshot of ``config_dir`` for a verb that composes bindings without serving: read-only,
    never moving ``current`` under a live daemon. Refuses a bundle with no published snapshot
    (:class:`~winter_fleet.runner.harness.bundle.HarnessBundleNotPublished`)."""
    snapshot = load_published_bundle(config_dir, runtime_root, bundle_layouts(selection))
    if snapshot is None:
        raise HarnessBundleNotPublished(config_dir)
    return snapshot


def published_harness_snapshot(runtime_root: Path) -> Path | None:
    """The snapshot ``runtime_root``'s ``current`` resolves to, or ``None`` when nothing is published."""
    return published_snapshot(runtime_root)


# The names a worker-only value (`[worker] env`, `[worker] env_file`) may not state: every name the runner writes into
# a worker's environment itself, whose value would silently replace the operator's. Each layer's names are imported
# from the module that writes them, so a name the runner starts writing is refused without a second edit.

#: The exact names the runner writes: ``PATH`` from ``path_prepend``, the worker shell, OpenCode's config, the trace
#: carrier, the names that point a worker's telemetry at the runner's receiver, every per-spawn identity name in both
#: spellings — enumerated, since the runner's own settings share the ``WR_`` prefix — and a fleet session's mark and
#: hub credential.
REFUSED_NAMES = frozenset(
    {
        PATH_VARIABLE,
        CLAUDE_CODE_SHELL_VARIABLE,
        TRACEPARENT_VARIABLE,
        *OPENCODE_CONFIG_VARIABLES,
        *RUNNER_OWNED_NAMES,
        *IDENTITY_VARIABLES,
        *FLEET_SESSION_NAMES,
    }
)
#: The families the runner writes: the deprecated ``BLIZZARD_`` names, and winter's own exporter.
REFUSED_PREFIXES = ("BLIZZARD_", WINTER_OTEL_PREFIX)
#: The names that override the model a resumed session restores.
MODEL_OVERRIDES = re.compile(r"^ANTHROPIC_(\w+_)?MODEL$")


def is_model_override(name: str) -> bool:
    return MODEL_OVERRIDES.match(name) is not None


def worker_env_refusal(name: str) -> str | None:
    """Why ``name`` may not be stated as a worker-only value, or ``None`` when it may."""
    if name in REFUSED_NAMES or name.startswith(REFUSED_PREFIXES):
        return "is written by the runner itself"
    if is_model_override(name):
        return "overrides the model a resumed session restores"
    return None


__all__ = [
    "HARNESS_RUNTIME_FILES",
    "HARNESS_SECTION_KINDS",
    "MODEL_OVERRIDES",
    "REFUSED_NAMES",
    "REFUSED_PREFIXES",
    "HarnessSections",
    "HarnessSettings",
    "build_production_harnesses",
    "bundle_layouts",
    "combined_telemetry_plan",
    "configured_tiers",
    "declared",
    "declared_normalizer_versions",
    "declared_telemetry_names",
    "enabled",
    "first_bindings",
    "harness_catalog",
    "harness_families",
    "inspect_harness_bundle",
    "is_model_override",
    "load_published_harness_bundle",
    "publish_harness_bundle",
    "published_harness_snapshot",
    "select_harness_bindings",
    "shared_inputs",
    "version_probe",
    "worker_env_refusal",
]


def register_host_store_ports(
    registry: Registry,
    workspace_prompt: Ref[IWriteWorkspacePromptRepository],
) -> None:
    """Alias this area's host ports onto the adapters handed by the process root."""
    registry.alias(port(IReadWorkspacePromptRepository), workspace_prompt)
    registry.alias(port(IWriteWorkspacePromptRepository), workspace_prompt)


def register_runner_store_ports(
    registry: Registry,
    selftest_results: Ref[IWriteSelfTestResultRepository],
) -> None:
    """Alias this area's runner ports onto the runner's adapters handed by the process root."""
    registry.alias(port(IReadSelfTestResultRepository), selftest_results)
    registry.alias(port(IWriteSelfTestResultRepository), selftest_results)


class _CurrentHarnessHealth:
    """Read the health of the published harness set, not the boot-time set."""

    def __init__(self, sets: HarnessSets) -> None:
        self._sets = sets

    def get(self, harness_id: str) -> HarnessHealthResult | None:
        return self._sets.current.health.get(harness_id)

    def displayed_version(self, harness_id: str) -> str | None:
        return self._sets.current.health.displayed_version(harness_id)

    def admitted_range(self, harness_id: str) -> str | None:
        return self._sets.current.health.admitted_range(harness_id)


class _CurrentHarnessRegistry:
    def __init__(self, sets: HarnessSets) -> None:
        self._sets = sets

    def snapshot(self) -> tuple[IHarnessKnownRegistry, IReadHarnessHealth]:
        selected = self._sets.current
        return selected.registry, selected.health


def current_harnesses(sets: HarnessSets) -> ICurrentHarnessRegistry:
    return _CurrentHarnessRegistry(sets)


def known_harnesses(sets: HarnessSets) -> IHarnessKnownRegistry:
    """The harnesses a runner knows: its boot-selected set's registry, taken as its child opens."""
    return sets.current.registry


def self_test_harnesses(sets: HarnessSets) -> IHarnessSelfTestRegistry:
    """The harnesses a runner self-tests: its boot-selected set's registry, taken as its child opens."""
    return sets.current.registry


def current_harness_health(sets: HarnessSets) -> IReadHarnessHealth:
    return _CurrentHarnessHealth(sets)


def register_runner_services(registry: Registry) -> None:
    """Each runner child's boot-selected registries and the registry and health of the set published now."""
    registry.factory(known_harnesses, lifetime=Lifetime.RUNNER)
    registry.factory(current_harnesses, lifetime=Lifetime.RUNNER)
    registry.factory(self_test_harnesses, lifetime=Lifetime.RUNNER)
    registry.factory(current_harness_health, lifetime=Lifetime.RUNNER)


def no_harnesses() -> IHarnessRegistry:
    """The harness registry of a runner child that knows no harness."""
    return HarnessRegistry({})


def registry_known_harnesses(harnesses: IHarnessRegistry) -> IHarnessKnownRegistry:
    return harnesses


class _FixedHarnessSnapshot:
    def __init__(self, harnesses: IHarnessRegistry, health: IReadHarnessHealth) -> None:
        self._harnesses = harnesses
        self._health = health

    def snapshot(self) -> tuple[IHarnessKnownRegistry, IReadHarnessHealth]:
        return self._harnesses, self._health


def registry_current_harnesses(harnesses: IHarnessRegistry, health: IReadHarnessHealth) -> ICurrentHarnessRegistry:
    return _FixedHarnessSnapshot(harnesses, health)


def registry_self_test_harnesses(harnesses: IHarnessRegistry) -> IHarnessSelfTestRegistry:
    return harnesses


def register_host_free(registry: Registry) -> None:
    """Each runner child's harnesses on the graph an app built without a host root serves from: a registry knowing
    none and no health cache."""
    registry.factory(no_harnesses, lifetime=Lifetime.RUNNER)
    registry.factory(registry_known_harnesses, lifetime=Lifetime.RUNNER)
    registry.factory(registry_current_harnesses, lifetime=Lifetime.RUNNER)
    registry.factory(registry_self_test_harnesses, lifetime=Lifetime.RUNNER)
    registry.factory(unsupplied(IReadHarnessHealth, label=HARNESS_HEALTH_ABSENT), lifetime=Lifetime.RUNNER)


#: What answers a resolution of a host-free runner child's harness health.
HARNESS_HEALTH_ABSENT = "harness health cache"

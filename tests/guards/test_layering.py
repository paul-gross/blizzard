from __future__ import annotations

import ast
import builtins
import functools
import importlib.util
import json
import os
import re
import subprocess
import sys
import textwrap
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.support.loaded_modules import loaded_after_running
from tests.support.repo_files import repo_root, scan_test_tree
from winter_fleet.runner.harness.wiring import HARNESS_SECTION_KINDS


def _production_files(root: Path) -> list[Path]:
    """Every module under ``root`` bar the store-migration tests colocated beside their revisions, which are test code
    held to the standards of ``tests/``."""
    return sorted(
        path
        for path in (scan_test_tree(root, "*.py") if root.name == "tests" else root.rglob("*.py"))
        if path.parent.name != "tests" or path.parent.parent.name != "migrations"
    )


_REPO_ROOT = repo_root()
_SRC_DIR = _REPO_ROOT / "src" / "winter_fleet"
_TESTS_DIR = _REPO_ROOT / "tests"
_FOUNDATION_DIR = _SRC_DIR / "foundation"
_HUB_DIR = _SRC_DIR / "hub"
_RUNNER_DIR = _SRC_DIR / "runner"
_HUB_STORE_INTERNAL_DIR = _HUB_DIR / "store" / "internal"
_HUB_STORE_ERRORS_FILE = _HUB_DIR / "store" / "errors.py"
_RUNNER_STORE_DIR = _RUNNER_DIR / "store"
_WIRE_DIR = _SRC_DIR / "wire"
_AUTH_CORE_DIR = _SRC_DIR / "auth_core"

#: ``bzh:shared-kernel`` — the packages both daemons import and that import no daemon.
_KERNEL_DIRS = (_FOUNDATION_DIR, _WIRE_DIR, _AUTH_CORE_DIR)
_NON_KERNEL_PACKAGES = ("winter_fleet.hub", "winter_fleet.runner", "winter_fleet.cli", "winter_fleet.tools")

_MOVED_HOMES = {
    "ColumnSpec": "winter_fleet.hub.domain.observability.egress.ports",
    "ColumnType": "winter_fleet.hub.domain.observability.egress.ports",
    "DatasetSchema": "winter_fleet.hub.domain.observability.egress.ports",
    "EgressBatch": "winter_fleet.hub.domain.observability.egress.ports",
    "EgressFailure": "winter_fleet.hub.domain.observability.egress.ports",
    "EgressFailureCause": "winter_fleet.hub.domain.observability.egress.ports",
    "EgressPass": "winter_fleet.hub.domain.observability.egress.ports",
    "EgressValues": "winter_fleet.hub.domain.observability.egress.ports",
    "FilesWritten": "winter_fleet.hub.domain.observability.egress.ports",
    "IEgressWriter": "winter_fleet.hub.domain.observability.egress.ports",
    "ManifestCommitted": "winter_fleet.hub.domain.observability.egress.ports",
    "PlacedFile": "winter_fleet.hub.domain.observability.egress.ports",
    "rfc3339_utc": "winter_fleet.hub.domain.observability.egress.ports",
    "IWorkClosers": "winter_fleet.hub.domain.chunk.ports.work_sources",
    "IWorkAnnotators": "winter_fleet.hub.domain.chunk.ports.work_sources",
    "IWorkCloser": "winter_fleet.hub.domain.chunk.ports.work_sources",
    "IWorkAnnotator": "winter_fleet.hub.domain.chunk.ports.work_sources",
    "WorkCloseError": "winter_fleet.hub.domain.chunk.ports.work_sources",
    "WorkItemGoneError": "winter_fleet.hub.domain.chunk.ports.work_sources",
    "WorkAnnotateError": "winter_fleet.hub.domain.chunk.ports.work_sources",
    "WorkStatusMarker": "winter_fleet.hub.domain.chunk.status_marker",
    "RenewalFailureReason": "winter_fleet.foundation.credential_renewal",
    "RenewalResult": "winter_fleet.foundation.credential_renewal",
    "SampleMissReason": "winter_fleet.foundation.subscription_miss",
    "OperatorWindow": "winter_fleet.foundation.operator_window",
    "WindowFault": "winter_fleet.foundation.operator_window",
    "fault_message": "winter_fleet.foundation.operator_window",
    "EgressState": "winter_fleet.foundation.egress_state",
    "IdentityState": "winter_fleet.foundation.runner_identity_state",
    "HostRegistrationState": "winter_fleet.foundation.host_registration_state",
    "HostRunnerState": "winter_fleet.foundation.host_runner_state",
    "HOST_TOKEN_VARIABLE": "winter_fleet.foundation.runner_token_names",
    "runner_prefix": "winter_fleet.runner.route_paths",
    "is_api_path": "winter_fleet.runner.route_paths",
    "within_runner": "winter_fleet.runner.route_paths",
    "RUNNER_ROUTE_PREFIX": "winter_fleet.runner.route_paths",
    "RUNNERS_SEGMENT": "winter_fleet.runner.route_paths",
    "OTLP_PATHS": "winter_fleet.runner.route_paths",
    "PublicOrigins": "winter_fleet.runner.public_origins",
    "RedactingExporter": "winter_fleet.foundation.platform_tracing.redaction",
    "redacted": "winter_fleet.foundation.platform_tracing.redaction",
    "EnabledReceivedTelemetryExport": "winter_fleet.runner.tracing.internal.received_pipeline",
    "TenantState": "winter_fleet.foundation.tenants",
    "TenantDeletionState": "winter_fleet.foundation.tenants",
    "TENANT_NAME_MAX_LENGTH": "winter_fleet.foundation.tenants",
    "TENANT_NAME_PATTERN": "winter_fleet.foundation.tenants",
    "is_tenant_name": "winter_fleet.foundation.tenants",
    "HUB_PERMISSIONS": "winter_fleet.hub.auth.permissions",
    "permissions_for": "winter_fleet.hub.auth.permissions",
    "Permission": "winter_fleet.auth_core",
    "ROLE_PERMISSIONS": "winter_fleet.hub.auth.permissions",
    "expand": "winter_fleet.hub.auth.permissions",
    "PRE_CLAIM_STATUSES": "winter_fleet.hub.domain.chunk.model",
    "CLI_ATTRIBUTES": "winter_fleet.runner.tracing.receiver",
    "MEMBERSHIP_ROLES": "winter_fleet.hub.auth.memberships",
    "HubEventKind": "winter_fleet.hub.domain.observability.hub_events",
    "HUB_EVENT_SEVERITY": "winter_fleet.hub.domain.observability.hub_events",
    "narrow_hub_event_kind": "winter_fleet.hub.domain.observability.hub_events",
    "RESERVED_HUB_SOURCE_NAME": "winter_fleet.hub.domain.kernel.hub_source",
    "KNOWN_WORK_SOURCE_PROVIDERS": "winter_fleet.hub.domain.config.work_sources",
    "ROUTE_TOKEN_WARN": "winter_fleet.hub.domain.execution.auth.route",
    "ROUTE_TOKEN_ENFORCE": "winter_fleet.hub.domain.execution.auth.route",
    "PRODUCES_WARN": "winter_fleet.hub.domain.execution.auth.produces",
    "PRODUCES_ENFORCE": "winter_fleet.hub.domain.execution.auth.produces",
    "ENV_FORGE_URL": "winter_fleet.hub.domain.config.legacy_keys",
    "ENV_FORGE_OWNER": "winter_fleet.hub.domain.config.legacy_keys",
    "ENV_FORGE_BASE_BRANCH": "winter_fleet.hub.domain.config.legacy_keys",
    "ENV_FORGE_TOKEN": "winter_fleet.hub.domain.config.legacy_keys",
    "LEGACY_FORGE_VARIABLES": "winter_fleet.hub.domain.config.legacy_keys",
    "WorkSourceConfig": "winter_fleet.hub.domain.config.legacy_keys",
    "LegacyKeys": "winter_fleet.hub.domain.config.legacy_keys",
    "EgressConfig": "winter_fleet.hub.domain.observability.egress.config",
    "EGRESS_DATASETS": "winter_fleet.hub.domain.observability.egress.config",
    "ChunkStatus": "winter_fleet.foundation.chunk_status",
    "TERMINAL_STATUSES": "winter_fleet.foundation.chunk_status",
    "ArtifactKind": "winter_fleet.foundation.artifacts",
    "ArtifactScope": "winter_fleet.foundation.artifacts",
    "Executor": "winter_fleet.foundation.node_steps",
    "JudgedBy": "winter_fleet.foundation.node_steps",
    "SessionMode": "winter_fleet.foundation.node_steps",
    "LEASE_MINTED": "winter_fleet.foundation.fact_kinds",
    "ESCALATION_RECORDED": "winter_fleet.foundation.fact_kinds",
    "QUESTION_ASKED": "winter_fleet.foundation.fact_kinds",
    "ANSWER_DELIVERED": "winter_fleet.foundation.fact_kinds",
    "RUNNER_LOCALLY_PAUSED": "winter_fleet.foundation.fact_kinds",
    "RUNNER_LOCALLY_RESUMED": "winter_fleet.foundation.fact_kinds",
    "USAGE_RECORDED": "winter_fleet.foundation.fact_kinds",
    "EVENT_RECORDED": "winter_fleet.foundation.fact_kinds",
    "EXTERNAL_SUBSCRIPTION_USAGE_SAMPLED": "winter_fleet.foundation.fact_kinds",
    "EXTERNAL_SUBSCRIPTION_USAGE_MISSED": "winter_fleet.foundation.fact_kinds",
    "TIER_PREFIX": "winter_fleet.foundation.node_steps",
    "ApplyOutcome": "winter_fleet.foundation.node_steps",
    "ChunkChangeCause": "winter_fleet.foundation.hub_event_types",
    "ActivityChunkChangeCause": "winter_fleet.foundation.hub_event_types",
    "RunnerChangeKind": "winter_fleet.foundation.hub_event_types",
    "LeaseChangeCause": "winter_fleet.foundation.runner_event_types",
    "AskChangeCause": "winter_fleet.foundation.runner_event_types",
    "EscalationChangeCause": "winter_fleet.foundation.runner_event_types",
    "TakeoverChangeCause": "winter_fleet.foundation.runner_event_types",
    "EnvironmentChangeCause": "winter_fleet.foundation.runner_event_types",
    "TokenHash": "winter_fleet.foundation.tokens",
    "EventLogKind": "winter_fleet.foundation.event_log",
    "EventLogSeverity": "winter_fleet.foundation.event_log",
    "EVENT_LOG_SEVERITY": "winter_fleet.foundation.event_log",
    "RunMode": "winter_fleet.foundation.run_mode",
    "PROVIDER_ANTHROPIC": "winter_fleet.runner.subscriptions.subscription_sampler",
    "PROVIDER_OPENAI": "winter_fleet.runner.subscriptions.subscription_sampler",
    "Coverage": "winter_fleet.foundation.completion_gates",
    "ChecksGate": "winter_fleet.foundation.completion_gates",
    "SpanEvent": "winter_fleet.foundation.trace_spans",
    "FinishedSpan": "winter_fleet.foundation.trace_spans",
    "SpanLink": "winter_fleet.foundation.trace_spans",
    "SpanKind": "winter_fleet.foundation.trace_spans",
    "SpanStatus": "winter_fleet.foundation.trace_spans",
    "AttributeValue": "winter_fleet.foundation.trace_spans",
    "Attributes": "winter_fleet.foundation.trace_spans",
    "GENAI_SEMCONV_VERSION": "winter_fleet.foundation.trace_attributes",
    "SHARED_ATTRIBUTES": "winter_fleet.foundation.trace_attributes",
    "genai_usage": "winter_fleet.foundation.trace_attributes",
    "service_name": "winter_fleet.foundation.trace_attributes",
    "ITraceExporter": "winter_fleet.foundation.trace_export.exporter",
    "TracingSettings": "winter_fleet.foundation.trace_export.settings",
    "TracingState": "winter_fleet.foundation.trace_export.settings",
    "endpoint_origin": "winter_fleet.foundation.trace_export.settings",
    "OtlpTraceExporter": "winter_fleet.foundation.trace_export.internal.otlp",
    "TracingConfig": "winter_fleet.foundation.trace_export.config",
    "JumpReason": "winter_fleet.foundation.trace_export.cursor",
    "CursorJump": "winter_fleet.foundation.trace_export.cursor",
    "first_pass_jump": "winter_fleet.foundation.trace_export.cursor",
    "lag_cap_jump": "winter_fleet.foundation.trace_export.cursor",
    "SecretValue": "winter_fleet.foundation.secrets.value",
    "SecretValueBlank": "winter_fleet.foundation.secrets.value",
    "KeyGeneration": "winter_fleet.foundation.secrets.sealing",
    "SealedValue": "winter_fleet.foundation.secrets.sealing",
    "SealedSecret": "winter_fleet.foundation.secrets.sealing",
    "Reseal": "winter_fleet.foundation.secrets.sealing",
    "SecretUnreadable": "winter_fleet.foundation.secrets.sealing",
    "SecretRotationConflict": "winter_fleet.foundation.secrets.sealing",
    "ISecretCipher": "winter_fleet.foundation.secrets.sealing",
    "ISealedSecretRepository": "winter_fleet.foundation.secrets.sealing",
    "IResealSecretRepository": "winter_fleet.foundation.secrets.sealing",
    "IKeyProvider": "winter_fleet.foundation.secrets.sealing",
    "IRotatableKeyProvider": "winter_fleet.foundation.secrets.sealing",
    "stale_seals": "winter_fleet.foundation.secrets.sealing",
    "uncovered_key_ids": "winter_fleet.foundation.secrets.sealing",
    "AesGcmSecretCipher": "winter_fleet.foundation.secrets.internal.aes_gcm",
    "EnvKeyProvider": "winter_fleet.foundation.secrets.internal.env_keys",
    "DirectoryKeyProvider": "winter_fleet.foundation.secrets.internal.directory_keys",
    "KeyVariables": "winter_fleet.foundation.secrets.key_variables",
    "RotationResult": "winter_fleet.foundation.secrets.rotation",
    "BACKOFF_CAP": "winter_fleet.foundation.lane_retry",
    "OutageLatch": "winter_fleet.foundation.lane_retry",
    "WorkItemPriority": "winter_fleet.foundation.work_items",
    "WorkItemClosure": "winter_fleet.foundation.work_items",
    "MigrationMode": "winter_fleet.foundation.chunk_migration",
    "GardenProposalOrigin": "winter_fleet.foundation.garden_proposals",
    "GardenProposalClosureKind": "winter_fleet.foundation.garden_proposals",
    "GardenProposalItemOutcome": "winter_fleet.foundation.garden_proposals",
    "LeaseState": "winter_fleet.foundation.leases",
    "TurnKind": "winter_fleet.foundation.transcripts",
    "TranscriptUnavailable": "winter_fleet.foundation.transcripts",
    "TranscriptProvenance": "winter_fleet.foundation.transcripts",
    # ``IProcessProbe`` is left out: the leases domain declares its own narrower protocol by that name.
    "LinuxProcessProbe": "winter_fleet.runner.process.internal.linux_process_probe",
    "HarnessTelemetryPlan": "winter_fleet.runner.harness.harness_telemetry_plan",
    "HEARTBEAT_HOOK_COMMAND": "winter_fleet.runner.harness.worker_hooks",
    "SESSION_END_HOOK_COMMAND": "winter_fleet.runner.harness.worker_hooks",
}


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None and node.level == 0:
            modules.add(node.module)
    return modules


def _violations(root: Path, forbidden_prefixes: tuple[str, ...]) -> list[str]:
    return _file_violations(_production_files(root), forbidden_prefixes)


def _file_violations(paths: Iterable[Path], forbidden_prefixes: tuple[str, ...]) -> list[str]:
    violations: list[str] = []
    for path in paths:
        for module in sorted(_imported_modules(path)):
            if any(module == prefix or module.startswith(f"{prefix}.") for prefix in forbidden_prefixes):
                violations.append(f"{path.relative_to(_REPO_ROOT)} imports {module}")
    return violations


def _misrouted_moved_names(root: Path) -> list[str]:
    violations: list[str] = []
    for path in _production_files(root):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            for alias in node.names:
                home = _MOVED_HOMES.get(alias.name)
                if home is None:
                    continue
                misrouted = node.level > 0 or (node.module is not None and node.module.startswith("winter_fleet"))
                if misrouted and node.module != home:
                    origin = f"{'.' * node.level}{node.module or ''}"
                    shown = path.relative_to(_REPO_ROOT) if path.is_relative_to(_REPO_ROOT) else path
                    violations.append(f"{shown} imports {alias.name} from {origin}")
    return violations


def test_kernel_imports_no_non_kernel_blizzard_package() -> None:
    violations = [v for root in _KERNEL_DIRS for v in _violations(root, _NON_KERNEL_PACKAGES)]
    assert not violations, f"A — wire/, foundation/ and auth_core/ must import no daemon, CLI or tool: {violations}"


#: Kernel modules that stay shared despite one side reaching them, each with the reason — an entry the check no longer
#: needs fails it (``bzh:shared-kernel``).
_SINGLE_SIDE_KERNEL_ALLOWLIST: dict[str, str] = {
    "winter_fleet.foundation.secrets.rotation": (
        "only the hub reaches it until the host rotates the key its runners' tokens are sealed under"
    ),
    "winter_fleet.foundation.store.write_transaction": (
        "the write twin of read_transaction; only the runner reaches it until the hub's unit of work opens through it"
    ),
}


def _defines_nothing(tree: ast.Module) -> bool:
    """Whether a module body is only a docstring and ``from __future__ import annotations``."""
    for node in tree.body:
        is_docstring = isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        is_future = isinstance(node, ast.ImportFrom) and node.module == "__future__"
        if not (is_docstring or is_future):
            return False
    return True


def _module_name(path: Path, src_root: Path) -> str:
    return ".".join(path.relative_to(src_root).with_suffix("").parts).removesuffix(".__init__")


def _reaching_sides(src_root: Path) -> tuple[dict[str, set[str]], dict[str, Path]]:
    """For every production module under ``src_root/blizzard``, the tags of what reaches it — ``hub``, ``runner``,
    ``wire`` — and the module's path. A hub or runner module is its own side; a wire, foundation, auth_core or cli
    module passes on the tags of whatever imports it, a wire module adding ``wire``; a tool is no side. An import
    names the longest dotted prefix that is a module, so ``from pkg import name`` reaches ``pkg`` and
    ``from pkg import sub`` reaches ``pkg.sub``, never both."""
    files = {_module_name(path, src_root): path for path in _production_files(src_root / "winter_fleet")}
    imports: dict[str, set[str]] = {name: set() for name in files}
    for name, path in files.items():
        for _, bound in _import_statements(path, src_root):
            for segments in bound:
                reached = next(
                    (m for m in (".".join(segments[:n]) for n in range(len(segments), 0, -1)) if m in files), None
                )
                if reached is not None and reached != name:
                    imports[name].add(reached)
    tags: dict[str, set[str]] = {name: set() for name in files}
    fixed = {"winter_fleet.hub": "hub", "winter_fleet.runner": "runner"}
    for name in files:
        for prefix, side in fixed.items():
            if name == prefix or name.startswith(f"{prefix}."):
                tags[name].add(side)
        if name.startswith("winter_fleet.wire"):
            tags[name].add("wire")
    passes_on = {n for n in files if n.split(".")[1:2] in (["wire"], ["foundation"], ["auth_core"], ["cli"])}
    changed = True
    while changed:
        changed = False
        for name, reached in imports.items():
            if name.startswith("winter_fleet.tools"):
                continue
            for target in reached:
                if target in passes_on and not tags[name] <= tags[target]:
                    tags[target] |= tags[name]
                    changed = True
    return tags, files


def _single_side_kernel_modules(src_root: Path, allowlist: Mapping[str, str]) -> list[str]:
    """The ``foundation/`` and ``auth_core/`` modules reached by neither a ``wire/`` module nor both daemons, bar the
    ``allowlist``, and the allowlist entries that name no such module or would pass without the entry
    (``bzh:shared-kernel``). ``internal/`` modules and docstring-only ``__init__`` modules are not judged."""
    tags, files = _reaching_sides(src_root)
    judged = [
        name
        for name, path in files.items()
        if name.split(".")[:2] in (["winter_fleet", "foundation"], ["winter_fleet", "auth_core"])
        and "internal" not in name.split(".")
        and not _defines_nothing(ast.parse(path.read_text(), filename=str(path)))
    ]
    problems: list[str] = []
    for name in judged:
        reach = tags[name]
        shared = "wire" in reach or {"hub", "runner"} <= reach
        if name in allowlist:
            if shared:
                problems.append(f"{name} is on the allowlist but is shared — drop the entry")
        elif not shared:
            sides = " and ".join(sorted(reach - {"wire"})) or "no"
            problems.append(
                f"{name} is reached by the {sides} side only and by no wire module — move it or allowlist it"
            )
    problems.extend(
        f"{name} is on the allowlist but is no judged kernel module" for name in allowlist if name not in judged
    )
    return problems


def test_every_kernel_module_is_shared_by_both_sides_or_the_wire() -> None:
    """``bzh:shared-kernel`` — a ``foundation/`` or ``auth_core/`` module only one daemon reaches belongs to that
    daemon, unless the wire reaches it."""
    problems = _single_side_kernel_modules(_SRC_DIR.parent, _SINGLE_SIDE_KERNEL_ALLOWLIST)
    assert not problems, f"G — a kernel module only one side uses must move into that side: {problems}"


def _plant_kernel(tmp_path: Path, files: Mapping[str, str]) -> Path:
    """A planted ``blizzard`` tree: each of ``files`` (keyed by path under ``blizzard/``) written, every package given an
    ``__init__.py``."""
    root = tmp_path / "src"
    for rel, text in files.items():
        path = root / "winter_fleet" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    for package in {p for path in root.rglob("*.py") for p in path.parents if p != root.parent and root in p.parents}:
        (package / "__init__.py").touch()
    return root


_SHARED = "from winter_fleet.foundation import shared\n"


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        pytest.param({"hub/a.py": _SHARED, "foundation/shared.py": "X = 1\n"}, 1, id="one-sided"),
        pytest.param(
            {"hub/a.py": _SHARED, "runner/b.py": _SHARED, "foundation/shared.py": "X = 1\n"}, 0, id="two-sided"
        ),
        pytest.param({"wire/w.py": _SHARED, "foundation/shared.py": "X = 1\n"}, 0, id="wire-reached"),
        pytest.param(
            {
                "wire/w.py": "from winter_fleet.foundation import mid\n",
                "foundation/mid.py": "from winter_fleet.foundation import shared\n",
                "foundation/shared.py": "X = 1\n",
            },
            0,
            id="reached-through-a-wire-reached-module",
        ),
        pytest.param(
            {
                "hub/h.py": "from winter_fleet.cli import drive\n",
                "runner/r.py": "from winter_fleet.cli import drive\n",
                "cli/drive.py": _SHARED,
                "foundation/shared.py": "X = 1\n",
            },
            0,
            id="through-a-cli-module-driving-both",
        ),
        pytest.param(
            {
                "hub/h.py": "from winter_fleet.cli import drive\n",
                "cli/drive.py": _SHARED,
                "foundation/shared.py": "X = 1\n",
            },
            1,
            id="through-a-cli-module-driving-one",
        ),
        pytest.param(
            {"cli/drive.py": _SHARED, "foundation/shared.py": "X = 1\n"}, 1, id="through-an-unreached-cli-module"
        ),
        pytest.param({"tools/t.py": _SHARED, "foundation/shared.py": "X = 1\n"}, 1, id="reached-only-by-a-tool"),
        pytest.param(
            {"hub/a.py": "from winter_fleet.foundation import shared\n", "foundation/shared.py": "X = 1\n"},
            1,
            id="a-symbol-import-names-the-module-not-its-package",
        ),
        pytest.param(
            {"hub/a.py": _SHARED, "foundation/shared.py": "X = 1\n", "foundation/internal/impl.py": "Y = 1\n"},
            1,
            id="an-internal-module-is-not-judged",
        ),
        pytest.param(
            {"hub/a.py": "from winter_fleet.foundation.pkg import sub\n", "foundation/pkg/sub.py": "Z = 1\n"},
            1,
            id="a-docstring-only-package-init-is-not-judged",
        ),
    ],
)
def test_the_single_side_check_judges_each_planted_module(
    tmp_path: Path, files: Mapping[str, str], expected: int
) -> None:
    root = _plant_kernel(tmp_path, files)
    assert len(_single_side_kernel_modules(root, {})) == expected, _single_side_kernel_modules(root, {})


def test_the_single_side_check_fails_a_stale_allowlist_entry(tmp_path: Path) -> None:
    shared = {"hub/a.py": _SHARED, "runner/b.py": _SHARED, "foundation/shared.py": "X = 1\n"}
    root = _plant_kernel(tmp_path, shared)
    assert _single_side_kernel_modules(root, {"winter_fleet.foundation.shared": "no longer one-sided"}) == [
        "winter_fleet.foundation.shared is on the allowlist but is shared — drop the entry"
    ]
    assert _single_side_kernel_modules(root, {"winter_fleet.foundation.gone": "deleted"}) == [
        "winter_fleet.foundation.gone is on the allowlist but is no judged kernel module"
    ]


def test_the_single_side_check_admits_an_allowlisted_one_sided_module(tmp_path: Path) -> None:
    root = _plant_kernel(tmp_path, {"hub/a.py": _SHARED, "foundation/shared.py": "X = 1\n"})
    assert _single_side_kernel_modules(root, {"winter_fleet.foundation.shared": "kept low on purpose"}) == []


def test_hub_does_not_import_runner() -> None:
    violations = _violations(_HUB_DIR, ("winter_fleet.runner",))
    assert not violations, f"B — hub must not import the runner: {violations}"


def test_runner_does_not_import_hub() -> None:
    violations = _violations(_RUNNER_DIR, ("winter_fleet.hub",))
    assert not violations, f"C — the runner must not import the hub: {violations}"


def test_runner_hub_client_port_does_not_import_wire() -> None:
    path = _RUNNER_DIR / "hub" / "client.py"
    violations = [
        f"{path.relative_to(_REPO_ROOT)}:{line} imports {'.'.join(name)}"
        for line, names in _import_statements(path, _SRC_DIR.parent)
        for name in names
        if name[:2] == ["winter_fleet", "wire"]
    ]
    assert not violations, f"runner hub client port must not import wire: {violations}"


def _kernel_modules() -> list[str]:
    return [
        ".".join(path.relative_to(_SRC_DIR.parent).with_suffix("").parts).removesuffix(".__init__")
        for root in _KERNEL_DIRS
        for path in _production_files(root)
    ]


def _loaded_after_importing_all(modules: list[str]) -> set[str]:
    return _loaded_after_importing(", ".join(modules))


def _loaded_non_kernel(loaded: set[str], prefixes: tuple[str, ...]) -> list[str]:
    return sorted(m for m in loaded if any(m == p or m.startswith(f"{p}.") for p in prefixes))


def test_kernel_loads_no_non_kernel_blizzard_module_transitively() -> None:
    """A, transitively: a static scan sees only a module's own imports, not what they pull in."""
    loaded = _loaded_after_importing_all(_kernel_modules())
    leaked = _loaded_non_kernel(loaded, _NON_KERNEL_PACKAGES)
    assert not leaked, f"A — importing the kernel loaded: {leaked}"


def test_neither_daemon_root_loads_the_other_daemon() -> None:
    """B and C, transitively: no composition root drags in the other daemon through the kernel."""
    hub_roots = ["winter_fleet.hub.app", "winter_fleet.hub.composition"]
    runner_roots = ["winter_fleet.runner.app", "winter_fleet.runner.composition", "winter_fleet.runner.loop_wiring"]
    leaks = [
        f"{root} loads {m}"
        for root in hub_roots
        for m in _loaded_non_kernel(_loaded_after_importing(root), ("winter_fleet.runner",))
    ]
    leaks += [
        f"{root} loads {m}"
        for root in runner_roots
        for m in _loaded_non_kernel(_loaded_after_importing(root), ("winter_fleet.hub",))
    ]
    assert not leaks, f"B/C — a daemon root loaded the other daemon: {leaks}"


@pytest.mark.parametrize(
    ("text", "misrouted"),
    [
        ("from winter_fleet.runner.subscriptions.credential_renewer import RenewalFailureReason\n", True),
        ("from winter_fleet.runner.subscriptions.subscription_sampler import SampleMissReason\n", True),
        ("from winter_fleet.runner.subscriptions.credential_renewer import RenewalResult\n", True),
        ("from winter_fleet.foundation.credential_renewal import RenewalFailureReason, RenewalResult\n", False),
        ("from winter_fleet.foundation.subscription_miss import SampleMissReason\n", False),
    ],
)
def test_moved_vocabulary_check_fails_a_runner_module_reexporting_a_kernel_name(
    tmp_path: Path, text: str, misrouted: bool
) -> None:
    root = _plant_kernel(tmp_path, {"runner/consumer.py": text})
    assert bool(_misrouted_moved_names(root)) is misrouted


def test_moved_vocabulary_has_exactly_one_importable_home() -> None:
    violations = _misrouted_moved_names(_SRC_DIR) + _misrouted_moved_names(_TESTS_DIR)
    assert not violations, f"D — imported from somewhere other than its declared foundation home: {violations}"


def _docstring_ids(tree: ast.Module) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                ids.add(id(body[0].value))
    return ids


def _daemon_named_strings(root: Path, forbidden_prefixes: tuple[str, ...]) -> list[str]:
    violations: list[str] = []
    for path in _production_files(root):
        tree = ast.parse(path.read_text(), filename=str(path))
        docstring_ids = _docstring_ids(tree)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            if id(node) in docstring_ids:
                continue  # a docstring's bare-pointer prose (bzh:comment-encapsulation) is not a live dependency
            if any(prefix in node.value for prefix in forbidden_prefixes):
                violations.append(f"{path.relative_to(_REPO_ROOT)}:{node.lineno} names {node.value!r}")
    return violations


def test_foundation_names_neither_daemon_in_a_string_literal() -> None:
    """A-C only see imports; a module path threaded as a string is invisible to them,
    so this walker catches a daemon named by string inside foundation."""
    violations = _daemon_named_strings(_FOUNDATION_DIR, ("winter_fleet.hub.", "winter_fleet.runner."))
    assert not violations, f"N — foundation must not name either daemon, even as a string: {violations}"


def _bare_engine_accesses(root: Path, *, exempt: frozenset[Path] = frozenset()) -> list[str]:
    violations: list[str] = []
    for path in _production_files(root):
        if path in exempt:
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Attribute):
                continue
            if node.attr == "_engine" and isinstance(node.value, ast.Name) and node.value.id == "self":
                violations.append(f"{path.relative_to(_REPO_ROOT)}:{node.lineno} acquires self._engine")
    return violations


def test_hub_acquires_no_connection_outside_the_store_seam() -> None:
    """Every adapter under ``hub/`` takes
    ``HubStoreConnections`` in place of ``Engine`` — none may acquire a connection
    directly. Retires the narrower ``hub/store/internal/``-only assertion this replaces."""
    violations = _bare_engine_accesses(_HUB_DIR, exempt=frozenset({_HUB_STORE_ERRORS_FILE}))
    assert not violations, f"E — hub/ must route every connection through HubStoreConnections: {violations}"


_TENANT_GUARD_MODULE = "winter_fleet.hub.store.tenant_guard"
_HUB_SCOPED_NAMES = frozenset({"HUB_SCOPED_OPTION", "blizzard_hub_scoped"})


def _tenant_seam_breaches(src_root: Path) -> list[str]:
    """Each place under ``src_root`` (a ``blizzard`` package root) that reaches the tenant seam from outside it: an
    import of the statement guard outside ``hub/store/`` and the composition module that installs it; the hub-scoped
    exemption named — as an import, a name, an attribute, a keyword argument or a string — anywhere but its own
    holders (:func:`_holds_hub_scoped_exemption`); ``ScopedConnections`` constructed outside ``hub/store/`` rather
    than opened through ``HubStoreConnections.scoped``."""
    store_dir = src_root / "hub" / "store"
    guard_importers = (src_root / "hub" / "composition.py",)
    breaches: list[str] = []
    for path in _production_files(src_root):
        in_store = path.is_relative_to(store_dir)
        holds_exemption = _holds_hub_scoped_exemption(path, src_root)
        where = path.relative_to(src_root.parent)
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if not holds_exemption and _HUB_SCOPED_NAMES.intersection(_names_spelled(node)):
                breaches.append(f"{where}:{getattr(node, 'lineno', '?')} names the hub-scoped exemption")
            if in_store:
                continue
            if isinstance(node, ast.Import | ast.ImportFrom) and path not in guard_importers:
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                else:
                    base = _absolute_module(path, src_root, node)
                    modules = [base, *(f"{base}.{alias.name}" for alias in node.names)]
                if _TENANT_GUARD_MODULE in modules:
                    breaches.append(f"{where}:{node.lineno} imports {_TENANT_GUARD_MODULE}")
            if isinstance(node, ast.Call) and _terminal(node.func) == "ScopedConnections":
                breaches.append(f"{where}:{node.lineno} constructs ScopedConnections")
    return breaches


def _holds_hub_scoped_exemption(path: Path, src_root: Path) -> bool:
    """Whether ``path`` is one of the few modules that may name the hub-scoped exemption: the tenant primitives that
    declare it, the statement guard that honours it, the ``HubScopedReads`` modules (``hub/store/internal/
    hub_scoped_*.py``), the invariant checker's hub half (its cross-tenant audit), and the hub's migrations."""
    internal = src_root / "hub" / "store" / "internal"
    holders = (src_root / "hub" / "tenancy.py", src_root / "hub" / "store" / "tenant_guard.py")
    return (
        path in (*holders, internal / "invariants.py")
        or (path.parent == internal and path.name.startswith("hub_scoped_"))
        or path.is_relative_to(src_root / "hub" / "store" / "migrations")
    )


def _names_spelled(node: ast.AST) -> list[str]:
    """The identifiers or string a node spells: an imported name, a bare name, an attribute, a keyword argument's
    name, a string literal."""
    if isinstance(node, ast.ImportFrom):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.keyword):
        return [node.arg] if node.arg is not None else []
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, ast.Attribute):
        return [node.attr]
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    return []


def test_the_tenant_seam_is_reached_only_through_its_own_doors() -> None:
    """``bzh:tenant-scoped-store`` and ``bzh:hub-scoped-reads-confined``: the statement guard is installed by the hub
    composition module alone, a scoped connections object is opened only through ``HubStoreConnections.scoped``, and
    the exemption that lets a statement past the guard is named only by the tenant primitives, the guard,
    ``HubScopedReads``, the invariant checker's cross-tenant audits, and migrations."""
    breaches = _tenant_seam_breaches(_SRC_DIR)
    assert not breaches, f"tenant seam — reached from outside its own doors: {breaches}"


def _plant_tenant_seam(tmp_path: Path, rel: str, text: str) -> list[str]:
    src = tmp_path / "winter_fleet"
    (src / rel).parent.mkdir(parents=True, exist_ok=True)
    (src / rel).write_text(text)
    return _tenant_seam_breaches(src)


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        ("hub/domain/x.py", "from winter_fleet.hub.store.tenant_guard import install_tenant_guard\n"),
        ("hub/domain/x.py", "import winter_fleet.hub.store.tenant_guard\n"),
        ("hub/domain/x.py", "from winter_fleet.hub.store import tenant_guard\n"),
        ("hub/app.py", "from .store.tenant_guard import install_tenant_guard\n"),
        ("hub/cli/runtime.py", "import winter_fleet.hub.store.tenant_guard as guard\n"),
        ("hub/domain/x.py", "from winter_fleet.hub.tenancy import HUB_SCOPED_OPTION\n"),
        ("hub/api/x.py", "import winter_fleet.hub.tenancy as t\nOPTIONS = {t.HUB_SCOPED_OPTION: True}\n"),
        ("hub/api/x.py", 'OPTIONS = {"blizzard_hub_scoped": True}\n'),
        ("hub/domain/x.py", "conn = ScopedConnections(engine, errors, scope)\n"),
        ("hub/composition.py", "conn = scoped.ScopedConnections(engine, errors, scope)\n"),
        ("hub/api/x.py", "with conns.read(op) as c:\n    c = c.execution_options(blizzard_hub_scoped=True)\n"),
        ("hub/store/internal/chunks_store.py", "from winter_fleet.hub.tenancy import HUB_SCOPED_OPTION\n"),
        ("hub/store/internal/chunks_store.py", "OPTIONS = {tenancy.HUB_SCOPED_OPTION: True}\n"),
        ("hub/store/scoped.py", "from winter_fleet.hub.tenancy import HUB_SCOPED_OPTION\n"),
        ("hub/store/errors.py", 'conn.execution_options(**{"blizzard_hub_scoped": True})\n'),
    ],
)
def test_tenant_seam_check_catches_every_breach(tmp_path: Path, rel: str, text: str) -> None:
    assert _plant_tenant_seam(tmp_path, rel, text)


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        ("hub/composition.py", "from .store.tenant_guard import install_tenant_guard\n"),
        ("hub/store/scoped.py", "ScopedConnections(e, r, s)\n"),
        ("hub/store/internal/x.py", "from winter_fleet.hub.store.tenant_guard import install_tenant_guard\n"),
        ("hub/store/internal/hub_scoped_reads.py", "from winter_fleet.hub.tenancy import HUB_SCOPED_OPTION\n"),
        ("hub/store/tenant_guard.py", "from winter_fleet.hub.tenancy import HUB_SCOPED_OPTION\n"),
        ("hub/store/migrations/versions/x.py", "from winter_fleet.hub.tenancy import HUB_SCOPED_OPTION\n"),
        ("hub/tenancy.py", 'HUB_SCOPED_OPTION = "blizzard_hub_scoped"\n'),
        ("hub/store/internal/invariants.py", "from winter_fleet.hub.tenancy import HUB_SCOPED_OPTION\n"),
        ("hub/domain/x.py", "connections = core.connections.scoped(scope)\n"),
    ],
)
def test_tenant_seam_check_admits_its_own_doors(tmp_path: Path, rel: str, text: str) -> None:
    assert _plant_tenant_seam(tmp_path, rel, text) == []


_HUB_SCOPED_SEAM_NAMES = frozenset({"HubScopedReads", "build_hub_scoped_reads"})


def _hub_scoped_member_imports(src_root: Path) -> list[str]:
    """Each import under ``src_root``, outside the ``HubScopedReads`` modules themselves, that takes from them anything
    but the aggregate and its factory — a member group, the marking helper, or a module whole. A holder that imported
    one would re-export it to every module that imports the holder, past ``bzh:hub-scoped-reads-confined``."""
    internal = src_root / "hub" / "store" / "internal"
    imports: list[str] = []
    for path in _production_files(src_root):
        if path.parent == internal and path.name.startswith("hub_scoped_"):
            continue
        where = path.relative_to(src_root.parent)
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if not isinstance(node, ast.ImportFrom):
                continue
            from_seam = (node.module or "").rsplit(".", 1)[-1].startswith("hub_scoped_")
            for alias in node.names:
                if alias.name.startswith("hub_scoped_") or (from_seam and alias.name not in _HUB_SCOPED_SEAM_NAMES):
                    imports.append(f"{where}:{node.lineno} imports {alias.name} from the hub-scoped seam")
    return imports


def test_the_hub_scoped_seam_is_taken_whole() -> None:
    """``bzh:hub-scoped-reads-confined``: the modules allowed to hold ``HubScopedReads`` take the aggregate and its
    factory and nothing else, so no member group lands in a namespace another module can import it from."""
    imports = _hub_scoped_member_imports(_SRC_DIR)
    assert not imports, f"hub-scoped seam — a member taken apart from its aggregate: {imports}"


@pytest.mark.parametrize(
    ("text", "taken_apart"),
    [
        ("from winter_fleet.hub.store.internal.hub_scoped_reads import HubScopedReads, TenantStateReads\n", True),
        ("from .store.internal.hub_scoped_reads import hub_scoped_read\n", True),
        ("from winter_fleet.hub.store.internal import hub_scoped_reads\n", True),
        (
            "from winter_fleet.hub.store.internal.hub_scoped_reads import HubScopedReads, build_hub_scoped_reads\n",
            False,
        ),
    ],
)
def test_hub_scoped_seam_check_refuses_a_member_taken_apart(tmp_path: Path, text: str, taken_apart: bool) -> None:
    src = tmp_path / "winter_fleet"
    (src / "hub").mkdir(parents=True)
    (src / "hub" / "composition.py").write_text(text)

    assert bool(_hub_scoped_member_imports(src)) is taken_apart


_RUNNER_SCOPED_NAMES = frozenset({"RUNNER_UNSCOPED_OPTION", "blizzard_runner_unscoped"})
#: ``HostStores``' guard-exempt member, in its own module: the invariant audit.
_HOST_EXEMPT_MEMBER_MODULES = frozenset({"host_runner_audit.py"})
#: The single cross-kind write: a host-scoped sample and its runner-scoped outbound report in one transaction —
#: (host module, method, the runner table it may name there).
_CROSS_KIND_WRITE = ("host_external_usage_store.py", "record_external_usage_attempt", "outbound_buffer")


def _declared_table_scopes(schema_file: Path) -> dict[str, str]:
    """Each table ``schema_file`` declares, by its module-level name, mapped to its ``info={"scope": ...}`` — read
    statically, so a planted tree needs no importable schema."""
    scopes: dict[str, str] = {}
    for node in ast.parse(schema_file.read_text(), filename=str(schema_file)).body:
        if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)):
            continue
        if _terminal(node.value.func) != "Table" or not isinstance(node.targets[0], ast.Name):
            continue
        for keyword in node.value.keywords:
            if keyword.arg == "info" and isinstance(keyword.value, ast.Dict):
                for key, value in zip(keyword.value.keys, keyword.value.values, strict=True):
                    if isinstance(key, ast.Constant) and key.value == "scope" and isinstance(value, ast.Constant):
                        scopes[node.targets[0].id] = str(value.value)
    return scopes


def _table_names_in(tree: ast.AST) -> Iterator[tuple[ast.AST, str, str | None]]:
    """Every identifier ``tree`` spells (an imported name, a bare name, an attribute), with the function it sits in."""

    def walk(node: ast.AST, function: str | None) -> Iterator[tuple[ast.AST, str, str | None]]:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            function = node.name
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                yield node, alias.name, function
        elif isinstance(node, ast.Name):
            yield node, node.id, function
        elif isinstance(node, ast.Attribute):
            yield node, node.attr, function
        for child in ast.iter_child_nodes(node):
            yield from walk(child, function)

    yield from walk(tree, None)


def _host_store_breaches(src_root: Path) -> list[str]:
    """Each place under ``src_root`` (a ``blizzard`` package root) that reaches across the runner store's two kinds:
    a runner adapter module (``runner/store/internal/`` but not ``host_*``) naming a host-scoped table; a host adapter
    module naming a runner-scoped table, bar :data:`_CROSS_KIND_WRITE`'s outbound report (the exempt member, which
    audits runner rows by design, is confined by :func:`_runner_seam_breaches` instead); and the runner-scoped
    exemption named anywhere but the seam that declares it, the guard that honours it, the exempt member's module, and
    runner migrations."""
    store = src_root / "runner" / "store"
    internal = store / "internal"
    scopes = _declared_table_scopes(store / "schema.py")
    breaches: list[str] = []
    for path in sorted(internal.glob("*.py")) if internal.is_dir() else []:
        host_module = path.name.startswith("host_")
        if path.name in _HOST_EXEMPT_MEMBER_MODULES:
            continue
        foreign = "runner" if host_module else "host"
        where = path.relative_to(src_root.parent)
        tree = ast.parse(path.read_text(), filename=str(path))
        if not host_module:
            # A host module's exempt statements are reached through its HostStores member, handed in by composition.
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and ".internal.host_" in f".{node.module or ''}":
                    breaches.append(f"{where}:{node.lineno} — a runner adapter imports the host module {node.module}")
        seen: set[tuple[int, str]] = set()
        for node, name, function in _table_names_in(tree):
            if scopes.get(name) != foreign:
                continue
            module, method, table = _CROSS_KIND_WRITE
            if host_module and (path.name, name) == (module, table) and function in (method, None):
                continue
            line = getattr(node, "lineno", 0)
            if (line, name) not in seen:
                seen.add((line, name))
                kind = "host adapter" if host_module else "runner adapter"
                breaches.append(f"{where}:{line} — a {kind} names the {foreign}-scoped table {name}")
    breaches += _runner_seam_breaches(src_root)
    return breaches


def _runner_seam_breaches(src_root: Path) -> list[str]:
    """Each place under ``src_root`` that names the runner-scoped exemption outside its own holders: the seam that
    declares it (``src/winter_fleet/runner/store/scoped.py``), the guard (``src/winter_fleet/runner/store/runner_guard.py``), ``HostStores``' exempt
    members' modules, and runner migrations — mirroring :func:`_tenant_seam_breaches`."""
    store = src_root / "runner" / "store"
    holders = {store / "scoped.py", store / "runner_guard.py"} | {
        store / "internal" / name for name in _HOST_EXEMPT_MEMBER_MODULES
    }
    breaches: list[str] = []
    for path in _production_files(src_root):
        if path in holders or path.is_relative_to(store / "migrations"):
            continue
        where = path.relative_to(src_root.parent)
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if _RUNNER_SCOPED_NAMES.intersection(_names_spelled(node)):
                breaches.append(f"{where}:{getattr(node, 'lineno', '?')} names the runner-scoped exemption")
    return breaches


@pytest.mark.skipif(
    "MUTANT_UNDER_TEST" in os.environ,
    reason="sweeps the source tree, where mutmut's copy of a host adapter also carries every generated mutant body, "
    "renamed away from the cross-kind write this sweep exempts by method name",
)
def test_host_tables_are_reached_only_through_the_host_stores() -> None:
    """``bzh:host-stores-confined``: a runner adapter names no host-scoped table and a host adapter no runner-scoped
    one, bar the single cross-kind write (``record_external_usage_attempt``'s outbound report); the exemption from the
    runner statement guard is named only by its seam, the guard, ``HostStores``' exempt member, and runner
    migrations — the invariant checker reaches the store through the audit member, never spelling it."""
    breaches = _host_store_breaches(_SRC_DIR)
    assert not breaches, f"host stores — a store kind reached from outside its own doors: {breaches}"


_PLANTED_SCHEMA = (
    'leases = Table("leases", metadata, info={"scope": "runner"})\n'
    'outbound_buffer = Table("outbound_buffer", metadata, info={"scope": "runner"})\n'
    'daemon_liveness = Table("daemon_liveness", metadata, info={"scope": "host"})\n'
    'external_usage_samples = Table("external_usage_samples", metadata, info={"scope": "host"})\n'
)


def _plant_host_store(tmp_path: Path, rel: str, text: str) -> list[str]:
    src = tmp_path / "winter_fleet"
    (src / "runner" / "store").mkdir(parents=True)
    (src / "runner" / "store" / "schema.py").write_text(_PLANTED_SCHEMA)
    (src / rel).parent.mkdir(parents=True, exist_ok=True)
    (src / rel).write_text(text)
    return _host_store_breaches(src)


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        ("runner/store/internal/pause_store.py", "from winter_fleet.runner.store.schema import daemon_liveness\n"),
        ("runner/store/internal/usage_store.py", "rows = schema.external_usage_samples.select()\n"),
        (
            "runner/store/internal/host_daemon_liveness_store.py",
            "from winter_fleet.runner.store.schema import leases\n",
        ),
        (
            "runner/store/internal/host_external_usage_store.py",
            "def prune_external_usage_samples(self):\n    return outbound_buffer.delete()\n",
        ),
        ("tools/invariants.py", "from winter_fleet.runner.store.scoped import RUNNER_UNSCOPED_OPTION\n"),
        ("runner/store/internal/pause_store.py", 'OPTIONS = {"blizzard_runner_unscoped": True}\n'),
        (
            "runner/store/internal/identity_store.py",
            "from winter_fleet.runner.store.internal.host_runner_audit import RunnerAudit\n",
        ),
        (
            "runner/store/internal/host_daemon_liveness_store.py",
            "conn.execution_options(**{RUNNER_UNSCOPED_OPTION: 1})\n",
        ),
        ("runner/composition.py", "from winter_fleet.runner.store.scoped import RUNNER_UNSCOPED_OPTION\n"),
    ],
)
def test_host_store_check_catches_every_breach(tmp_path: Path, rel: str, text: str) -> None:
    assert _plant_host_store(tmp_path, rel, text)


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        ("runner/store/internal/pause_store.py", "from winter_fleet.runner.store.schema import leases\n"),
        ("runner/store/internal/host_daemon_liveness_store.py", "rows = daemon_liveness.select()\n"),
        (
            "runner/store/internal/host_external_usage_store.py",
            "from winter_fleet.runner.store.schema import outbound_buffer\n"
            "def record_external_usage_attempt(self):\n    return outbound_buffer.insert()\n",
        ),
        ("runner/store/internal/host_runner_audit.py", "OPTIONS = {RUNNER_UNSCOPED_OPTION: True}\nleases\n"),
        (
            "runner/store/internal/host_runner_audit.py",
            "from winter_fleet.runner.store.scoped import RUNNER_UNSCOPED_OPTION\n",
        ),
        ("runner/store/runner_guard.py", "from winter_fleet.runner.store.scoped import RUNNER_UNSCOPED_OPTION\n"),
        ("runner/store/scoped.py", 'RUNNER_UNSCOPED_OPTION = "blizzard_runner_unscoped"\n'),
        (
            "runner/store/migrations/versions/x.py",
            "from winter_fleet.runner.store.scoped import RUNNER_UNSCOPED_OPTION\n",
        ),
    ],
)
def test_host_store_check_admits_its_own_doors(tmp_path: Path, rel: str, text: str) -> None:
    assert _plant_host_store(tmp_path, rel, text) == []


_HOST_ADAPTER_PREFIX = "winter_fleet.runner.store.internal.host_"


def _host_construction_breaches(src_root: Path) -> list[str]:
    """Each place ``src/winter_fleet/runner/store/wiring.py`` builds a host adapter around ``HostStores``: a class of a
    ``store/internal/host_*`` module constructed outside ``host_stores`` and the registered provider of that one class
    (the one annotated to return it), or ``build_runner_audit``, itself such a provider, called outside
    ``host_stores``."""
    path = src_root / "runner" / "store" / "wiring.py"
    tree = ast.parse(path.read_text(), filename=str(path))
    bindings = _wiring_bindings(path, src_root, tree)
    providers = {
        node.args[0].id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _REGISTERED_BUILDERS
        and node.args
        and isinstance(node.args[0], ast.Name)
    }
    breaches: list[str] = []
    for statement in tree.body:
        owner = statement.name if isinstance(statement, ast.FunctionDef) else None
        if owner == "host_stores":
            continue
        provided = (
            _wiring_target(statement.returns, bindings)
            if isinstance(statement, ast.FunctionDef) and owner in providers and statement.returns
            else None
        )
        for node in ast.walk(statement):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Name) and node.func.id == "build_runner_audit":
                breaches.append(f"{owner}:{node.lineno} calls build_runner_audit")
                continue
            target = _wiring_target(node.func, bindings) or ""
            name = target.rpartition(".")[2]
            if target.startswith(_HOST_ADAPTER_PREFIX) and name[:1].isupper() and target != provided:
                breaches.append(f"{owner}:{node.lineno} constructs {name}")
    return breaches


def test_the_store_wiring_takes_host_members_from_the_host_stores() -> None:
    breaches = _host_construction_breaches(_SRC_DIR)
    assert not breaches, f"bzh:host-stores-confined — a host member built around HostStores: {breaches}"


_PLANTED_HOST_IMPORTS = (
    "from winter_fleet.runner.store.internal.host_hosted_runner_store import HostHostedRunnerStore\n"
    "from winter_fleet.runner.store.internal import host_hub_token_store\n"
)


def _plant_store_wiring(tmp_path: Path, text: str) -> list[str]:
    src = tmp_path / "winter_fleet"
    (src / "runner" / "store").mkdir(parents=True)
    (src / "runner" / "store" / "wiring.py").write_text(_PLANTED_HOST_IMPORTS + text)
    return _host_construction_breaches(src)


@pytest.mark.parametrize(
    "text",
    [
        "def runner_admission_store(c):\n    return Admission(c, hosted=HostHostedRunnerStore(c))\n",
        "def runner_admission_store(c):\n    return host_hub_token_store.HostHubTokenStore(c)\n",
        "def runner_transfer_store(c):\n    return Transfer(build_runner_audit(c).named_runners)\n",
        "registry.factory(build, lifetime=x)\ndef build(c):\n    return build_runner_audit(c)\n",
        "TOKENS = HostHostedRunnerStore(None)\n",
        "def admissions(c) -> Admissions:\n    return Admissions(lambda r: HostHostedRunnerStore(c))\n"
        "registry.factory(admissions, lifetime=x)\n",
        "def hosted(c) -> HostHostedRunnerStore:\n    return host_hub_token_store.HostHubTokenStore(c)\n"
        "registry.factory(hosted, lifetime=x)\n",
    ],
)
def test_host_construction_check_catches_a_member_built_around_the_bundle(tmp_path: Path, text: str) -> None:
    assert _plant_store_wiring(tmp_path, text)


@pytest.mark.parametrize(
    "text",
    [
        "def host_stores(c):\n    return HostStores(HostHostedRunnerStore(c), build_runner_audit(c))\n",
        "def bound(c) -> HostHostedRunnerStore:\n    return HostHostedRunnerStore(c)\n"
        "registry.factory(bound, lifetime=x)\n",
        "def register(registry):\n    registry.service(HostHostedRunnerStore, lifetime=x)\n",
    ],
)
def test_host_construction_check_admits_the_bundle_builder_and_a_members_own_provider(
    tmp_path: Path, text: str
) -> None:
    assert _plant_store_wiring(tmp_path, text) == []


#: ``(importing module, imported module)`` pairs of runner-store adapters admitted to import one another, each a declared
#: exception of ``bzh:sibling-adapter-independence``. None is admitted.
_SIBLING_ADAPTER_IMPORTS: frozenset[tuple[str, str]] = frozenset()


def _sibling_adapter_breaches(src_root: Path, admitted: frozenset[tuple[str, str]]) -> list[str]:
    """Each import under ``src_root``'s ``runner/store/internal/`` of one ``*_store`` adapter module by another, bar
    ``admitted``'s pairs; and each admitted pair no longer imported, so the list holds only live exceptions. A shared
    helper module (one not named ``*_store``) is not an adapter, so importing it is no breach."""
    internal = src_root / "runner" / "store" / "internal"
    prefix = "winter_fleet.runner.store.internal."
    seen: set[tuple[str, str]] = set()
    breaches: list[str] = []
    for path in sorted(internal.glob("*_store.py")) if internal.is_dir() else []:
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or not (node.module or "").startswith(prefix):
                continue
            imported = (node.module or "").removeprefix(prefix)
            if not imported.endswith("_store") or imported == path.stem:
                continue
            pair = (path.stem, imported)
            seen.add(pair)
            if pair not in admitted:
                where = path.relative_to(src_root.parent)
                breaches.append(f"{where}:{node.lineno} — the adapter imports its sibling adapter {node.module}")
    breaches += [f"{a} no longer imports {b}; drop the admitted pair" for a, b in sorted(admitted - seen)]
    return breaches


def test_runner_store_adapters_do_not_import_one_another() -> None:
    """``bzh:sibling-adapter-independence``: a runner-store adapter coordinates another repository through the domain's
    unit, which hands each adapter the same transaction, never by importing the sibling adapter's module."""
    breaches = _sibling_adapter_breaches(_SRC_DIR, _SIBLING_ADAPTER_IMPORTS)
    assert not breaches, f"runner-store adapters importing one another: {breaches}"


def _plant_adapter(tmp_path: Path, name: str, text: str) -> Path:
    src = tmp_path / "winter_fleet"
    internal = src / "runner" / "store" / "internal"
    internal.mkdir(parents=True, exist_ok=True)
    (internal / name).write_text(text)
    return src


_SIBLING_IMPORT = "from winter_fleet.runner.store.internal.host_hosted_runner_store import host_locked\n"


def test_the_sibling_adapter_check_catches_an_adapter_importing_another(tmp_path: Path) -> None:
    src = _plant_adapter(tmp_path, "host_ingest_store.py", _SIBLING_IMPORT)
    assert _sibling_adapter_breaches(src, frozenset())


def test_the_sibling_adapter_check_admits_a_shared_helper_and_a_declared_pair(tmp_path: Path) -> None:
    src = _plant_adapter(
        tmp_path, "host_ingest_store.py", "from winter_fleet.runner.store.internal.row_transfer import remapped\n"
    )
    assert _sibling_adapter_breaches(src, frozenset()) == []
    _plant_adapter(tmp_path, "identity_store.py", _SIBLING_IMPORT)
    assert _sibling_adapter_breaches(src, frozenset({("identity_store", "host_hosted_runner_store")})) == []


def test_the_sibling_adapter_check_fails_a_stale_declared_pair(tmp_path: Path) -> None:
    src = _plant_adapter(tmp_path, "identity_store.py", "")
    assert _sibling_adapter_breaches(src, frozenset({("identity_store", "host_hosted_runner_store")}))


_WRITE_BUILDERS = frozenset({"insert", "update", "delete", "insert_rows", "insert_from_select"})
_SEAM_WRITERS = frozenset(
    {"insert_outbox_row", "insert_outbox_rows", "insert_fact_row", "replace_keyed_row", "carry_outbox_rows"}
)
_OUTBOX_SEAM_WRITERS = frozenset({"insert_outbox_row", "insert_outbox_rows", "carry_outbox_rows"})
_OWNED_OUTBOX_TABLES = frozenset({"outbound_buffer", "transcript_outbound_buffer", "host_outbound_buffer"})
_SQLALCHEMY_RECEIVERS = frozenset({"sa", "sqlalchemy"})
_MAYBE_SET_UPDATE = "update?"

#: ``(module, function)`` pairs under ``src/winter_fleet/runner/store/internal/`` whose writes the owner guard does not
#: judge: the seam's own helpers, which write the table their caller names; the lock-row writer; and the declared bulk
#: exception of ``decision:runner-transactions/bulk-transfer-exception`` — the transfer copy, the removal, and the host
#: merge the copy reaches, with the private writers it calls; and the own-area writers handed their table at run time
#: (a host record kind's rows and facts, a usage-limit prune). Each still writes, or the entry is stale.
_ADMITTED_WRITERS: frozenset[tuple[str, str]] = frozenset(
    {
        ("base", "insert_outbox_rows"),
        ("base", "insert_outbox_row"),
        ("base", "insert_fact_row"),
        ("base", "replace_keyed_row"),
        ("base", "_advance_counter"),
        ("base", "carry_outbox_rows"),
        ("transactions", "lock_leases"),
        ("runner_transfer_store", "RunnerTransferStore.copy_runner_tables"),
        ("runner_transfer_store", "RunnerTransferStore._insert"),
        ("runner_transfer_store", "RunnerRowRemovalStore.remove_runner_rows"),
        ("host_ingest_store", "_merge_by_key"),
        ("host_ingest_store", "_append"),
        ("host_ingest_store", "_carry_workspace_rows"),
        ("host_record_store", "_HostRecordStore._apply"),
        ("host_record_store", "_HostRecordStore._append_fact"),
        ("host_usage_limit_store", "_prune"),
        ("usage_limit_store", "RunnerUsageLimitStore._prune_floor_facts"),
    }
)


def _declared_table_owners(schema_file: Path) -> dict[str, str]:
    """Each table ``schema_file`` declares, by its module-level name, mapped to its ``info={"owner": ...}`` area."""
    owners: dict[str, str] = {}
    for node in ast.parse(schema_file.read_text(), filename=str(schema_file)).body:
        if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)):
            continue
        if _terminal(node.value.func) != "Table" or not isinstance(node.targets[0], ast.Name):
            continue
        owners[node.targets[0].id] = ""
        for keyword in node.value.keywords:
            if keyword.arg == "info" and isinstance(keyword.value, ast.Dict):
                for key, value in zip(keyword.value.keys, keyword.value.values, strict=True):
                    if isinstance(key, ast.Constant) and key.value == "owner" and isinstance(value, ast.Constant):
                        owners[node.targets[0].id] = str(value.value)
    return owners


def _module_area(tree: ast.Module) -> str | None:
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and [_terminal(target) for target in node.targets] == ["AREA"]
            and isinstance(node.value, ast.Constant)
        ):
            return str(node.value.value)
    return None


def _write_sites(tree: ast.Module) -> Iterator[tuple[ast.Call, str, str | None, ast.expr | None]]:
    """Each write ``tree`` issues, as ``(call, helper, qualified function, target expression)``: an ``insert``,
    ``update`` or ``delete`` builder — on the table (``t.insert()``), on a store or ``sqlalchemy`` (``store.insert(t)``,
    ``sa.delete(t)``), or a builder imported from ``sqlalchemy`` — or a seam-helper call, whose target is its
    ``table`` argument (the third positional). ``helper`` is the seam helper's name, else ``""`` — or :data:`_MAYBE_SET_UPDATE` for an
    ``update(...)`` on a receiver that is neither ``sqlalchemy`` nor a store, which is a builder only when handed a
    schema table (``set.update`` and ``dict.update`` are not)."""
    imported = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "sqlalchemy"
        for alias in node.names
        if alias.name in _WRITE_BUILDERS
    }

    def site(call: ast.Call, function: str | None) -> tuple[ast.Call, str, str | None, ast.expr | None] | None:
        func = call.func
        if isinstance(func, ast.Name) and func.id in _SEAM_WRITERS:
            named = {keyword.arg: keyword.value for keyword in call.keywords}
            return call, func.id, function, named.get("table", call.args[2] if len(call.args) > 2 else None)
        if isinstance(func, ast.Name) and func.id in imported:
            return call, "", function, call.args[0] if call.args else None
        if isinstance(func, ast.Attribute) and func.attr in _WRITE_BUILDERS:
            receiver = _terminal(func.value) or ""
            if not call.args and not call.keywords:
                return call, "", function, func.value
            target = call.args[0] if call.args else None
            if func.attr != "update" or receiver in _SQLALCHEMY_RECEIVERS or receiver.endswith("store"):
                return call, "", function, target
            return call, _MAYBE_SET_UPDATE, function, target
        return None

    def walk(node: ast.AST, scope: tuple[str, ...]) -> Iterator[tuple[ast.Call, str, str | None, ast.expr | None]]:
        if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            scope = (*scope, node.name)
        if isinstance(node, ast.Call):
            found = site(node, ".".join(scope) or None)
            if found:
                yield found
        for child in ast.iter_child_nodes(node):
            yield from walk(child, scope)

    yield from walk(tree, ())


def _resolve_table(expr: ast.expr | None, aliases: Mapping[str, str], owners: Mapping[str, str]) -> str | None:
    name = _terminal(expr) if isinstance(expr, ast.Name | ast.Attribute) else None
    name = aliases.get(name or "", name)
    return name if name in owners else None


def _table_aliases(tree: ast.Module, owners: Mapping[str, str]) -> dict[str, str]:
    """Each other name ``tree`` binds a schema table to: ``from schema import t as u`` and a plain ``u = t``."""
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            aliases |= {alias.asname: alias.name for alias in node.names if alias.asname and alias.name in owners}
        elif (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Name | ast.Attribute)
            and _terminal(node.value) in owners
        ):
            aliases[node.targets[0].id] = str(_terminal(node.value))
    return aliases


def _table_owner_breaches(src_root: Path, admitted: frozenset[tuple[str, str]]) -> list[str]:
    """Each write under ``src_root``'s ``runner/store/internal/`` to a table its module's ``AREA`` does not own, read
    against ``src/winter_fleet/runner/store/schema.py``'s ``info["owner"]``: a builder's target, or the table a seam helper
    is handed, attributed to the calling module. An outbox table handed to an outbox seam helper is admitted from any area. A write whose target
    the scan cannot resolve to a schema table is a breach unless its ``(module, function)`` is in ``admitted``, whose
    every write is left unjudged; and each admitted entry that no longer writes is itself a breach."""
    store = src_root / "runner" / "store"
    internal = store / "internal"
    owners = _declared_table_owners(store / "schema.py")
    seen: set[tuple[str, str]] = set()
    breaches = [f"schema table {table} declares no owner" for table, owner in owners.items() if not owner]
    for path in sorted(internal.glob("*.py")) if internal.is_dir() else []:
        tree = ast.parse(path.read_text(), filename=str(path))
        area = _module_area(tree)
        aliases = _table_aliases(tree, owners)
        where = path.relative_to(src_root.parent)
        for call, helper, function, target in _write_sites(tree):
            if (path.stem, function or "") in admitted:
                seen.add((path.stem, function or ""))
                continue
            table = _resolve_table(target, aliases, owners)
            if table is None and helper == _MAYBE_SET_UPDATE:
                continue
            if table is None:
                breaches.append(f"{where}:{call.lineno} — a write whose table the scan cannot resolve")
            elif helper in _OUTBOX_SEAM_WRITERS and table in _OWNED_OUTBOX_TABLES:
                continue
            elif owners[table] != area:
                breaches.append(f"{where}:{call.lineno} — area {area} writes {table}, owned by {owners[table]}")
    breaches += [f"{m}.{f} no longer writes; drop the admitted writer" for m, f in sorted(admitted - seen)]
    return breaches


def test_runner_adapters_write_their_own_tables() -> None:
    """``bzh:sibling-adapter-independence``: every runner-store write lands on a table its module's area owns, through
    a builder or the seam; a cross-area write composes the owning adapters in the domain's unit instead. The seam's
    helpers, the lock-row writer, and the bulk transfer copy and removal are the declared exceptions."""
    breaches = _table_owner_breaches(_SRC_DIR, _ADMITTED_WRITERS)
    assert not breaches, f"runner-store writes outside their area: {breaches}"


def _runner_protocols(src_root: Path) -> set[str]:
    """Each ``Protocol`` class declared under ``src_root``'s ``runner/``."""
    return {
        node.name
        for path in _production_files(src_root / "runner")
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path)))
        if isinstance(node, ast.ClassDef) and any(_terminal(base) == "Protocol" for base in node.bases)
    }


def _annotation_names(annotation: ast.expr) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(annotation):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            names |= _annotation_names(ast.parse(node.value, mode="eval").body)
        elif isinstance(node, ast.Name | ast.Attribute):
            names.add(str(_terminal(node)))
    return names


def _repository_port_breaches(src_root: Path) -> list[str]:
    """Each ``__init__`` parameter of an adapter module under ``src_root``'s ``runner/store/internal/`` annotated with
    a ``Protocol`` declared under ``runner/`` — an adapter handed another repository's port.
    ``src/winter_fleet/runner/store/internal/transactions.py`` opens the units rather than adapting a repository, so it is
    not judged; a foundation protocol (``IClock``) is not a runner one."""
    internal = src_root / "runner" / "store" / "internal"
    protocols = _runner_protocols(src_root)
    breaches: list[str] = []
    for path in sorted(internal.glob("*.py")) if internal.is_dir() else []:
        if path.name == "transactions.py":
            continue
        where = path.relative_to(src_root.parent)
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if not (isinstance(node, ast.FunctionDef) and node.name == "__init__"):
                continue
            arguments = node.args
            for arg in (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs):
                for port in sorted(_annotation_names(arg.annotation) & protocols if arg.annotation else set()):
                    breaches.append(f"{where}:{arg.lineno} — the adapter takes the runner port {port} as {arg.arg}")
    return breaches


def test_runner_adapters_take_no_repository_port() -> None:
    """``bzh:sibling-adapter-independence``: a runner-store adapter is built from the store's connections alone; it
    reaches no other repository through a port handed to its constructor — the domain composes the two in its unit."""
    breaches = _repository_port_breaches(_SRC_DIR)
    assert not breaches, f"runner-store adapters handed a repository port: {breaches}"


#: The handle and locked-twin types the runner's transaction seam replaced; none may be spelled again.
_REMOVED_HANDLE_NAMES = frozenset(
    {
        "IAdmissionHandle",
        "AdmissionHandle",
        "admission_of",
        "IApplyHandle",
        "ApplyHandle",
        "apply_of",
        "IRunnerTransferHandle",
        "IRunnerRemovalHandle",
        "TransferHandle",
        "RemovalHandle",
        "handle_of",
        "removal_of",
        "ILockedBrakes",
        "_LockedBrakes",
        "_conn_of",
        "ILeaseUnit",
        "IWriteLeaseLock",
        "LeaseUnit",
        "unit_conn",
        "LeaseUnitMisuse",
        "ITakeoverUnit",
        "TakeoverUnit",
        "takeover_unit_conn",
        "TakeoverUnitMisuse",
        "IRecoveryUnit",
        "recovery_unit_conn",
        "lock_identity_row",
        "LeaseLockStore",
        "RunnerAdmissionStore",
        "HostSettingsApplyStore",
        "IRunnerAdmission",
        "IApplyHostSettings",
    }
)


def _handle_breaches(src_root: Path) -> list[str]:
    """Each place under ``src_root``'s ``runner/`` that spells a removed handle type, each ``def *_locked`` under
    ``runner/store/``, and each ``*_locked`` method of a ``Protocol`` class anywhere under ``runner/``."""
    runner = src_root / "runner"
    breaches: list[str] = []
    for path in _production_files(runner) if runner.is_dir() else []:
        where = path.relative_to(src_root.parent)
        in_store = path.is_relative_to(runner / "store")
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            line = getattr(node, "lineno", "?")
            spelled = _names_spelled(node)
            if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
                spelled = [node.name]
            for name in sorted(_REMOVED_HANDLE_NAMES.intersection(spelled)):
                breaches.append(f"{where}:{line} — spells the removed handle {name}")
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and in_store and node.name.endswith("_locked"):
                breaches.append(f"{where}:{line} — defines the locked twin {node.name}")
            if isinstance(node, ast.ClassDef) and any(_terminal(base) == "Protocol" for base in node.bases):
                breaches += [
                    f"{where}:{member.lineno} — the port {node.name} declares the locked twin {member.name}"
                    for member in node.body
                    if isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef) and member.name.endswith("_locked")
                ]
    return breaches


def test_runner_has_no_handle_or_locked_twin() -> None:
    """A runner write joins its caller's transaction through the unit it is handed: no handle type, and no
    ``*_locked`` twin of a store method or port member, carries a connection between repositories."""
    breaches = _handle_breaches(_SRC_DIR)
    assert not breaches, f"runner handles or locked twins: {breaches}"


def _plant_runner_store(tmp_path: Path, files: Mapping[str, str]) -> Path:
    src = tmp_path / "winter_fleet"
    (src / "runner" / "store").mkdir(parents=True, exist_ok=True)
    (src / "runner" / "store" / "schema.py").write_text(_PLANTED_OWNED_SCHEMA)
    for rel, text in files.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(text)
    return src


_PLANTED_OWNED_SCHEMA = (
    'leases = Table("leases", metadata, info={"scope": "runner", "owner": "leases"})\n'
    'requeues = Table("requeues", metadata, info={"scope": "runner", "owner": "requeues"})\n'
    'outbound_buffer = Table("outbound_buffer", metadata, info={"scope": "runner", "owner": "outbound"})\n'
)
_REQUEUE_AREA = 'from winter_fleet.runner.store.schema import leases, requeues\nAREA = "requeues"\n'
_REQUEUE_MODULE = "runner/store/internal/requeue_store.py"


@pytest.mark.parametrize(
    "body",
    [
        "def f(self, c):\n    c.execute(self._store.insert(leases))\n",
        "def f(self, c):\n    c.execute(self._store.update(leases).values(x=1))\n",
        "def f(c):\n    c.execute(sa.delete(schema.leases))\n",
        "def f(c):\n    c.execute(leases.update())\n",
        "def f(c):\n    c.execute(leases.delete())\n",
        "def f(self, c):\n    c.execute(self._dest.insert(leases))\n",
        "def f(self, c):\n    st.update(leases)\n",
        "from sqlalchemy import delete\ndef f(c):\n    c.execute(delete(leases))\n",
        "from winter_fleet.runner.store.schema import leases as ls\ndef f(self, c):\n    c.execute(self._store.insert(ls))\n",
        "def f(self, c):\n    events = leases\n    c.execute(self._store.delete(events))\n",
        "def f(self, c):\n    insert_fact_row(self._store, c, leases, lease_id='l')\n",
        "def f(self, c):\n    replace_keyed_row(self._store, c, table=leases, key='k')\n",
        "def f(self, c):\n    insert_outbox_row(self._store, c, leases, kind='k')\n",
        "def f(self, c, table):\n    c.execute(table.delete())\n",
        "def f(self, c):\n    c.execute(self._store.insert(self._of.rows))\n",
        "def f(self, c, table):\n    insert_fact_row(self._store, c, table)\n",
    ],
)
def test_the_owner_check_catches_every_foreign_or_unresolved_write(tmp_path: Path, body: str) -> None:
    src = _plant_runner_store(tmp_path, {_REQUEUE_MODULE: _REQUEUE_AREA + body})
    assert _table_owner_breaches(src, frozenset())


def test_the_owner_check_catches_a_writing_module_without_an_area_and_a_table_without_an_owner(tmp_path: Path) -> None:
    src = _plant_runner_store(tmp_path, {_REQUEUE_MODULE: "def f(c):\n    c.execute(requeues.insert())\n"})
    assert _table_owner_breaches(src, frozenset())
    src = _plant_runner_store(tmp_path, {})
    (src / "runner" / "store" / "schema.py").write_text(
        'requeues = Table("requeues", metadata, info={"scope": "runner"})\n'
    )
    assert _table_owner_breaches(src, frozenset())


@pytest.mark.parametrize(
    "body",
    [
        "def f(self, c):\n    c.execute(self._store.insert(requeues).values(x=1))\n",
        "def f(c):\n    c.execute(sa.update(schema.requeues))\n",
        "def f(c):\n    c.execute(requeues.delete())\n",
        "def f(self, c):\n    insert_fact_row(self._store, c, requeues, chunk_id='c')\n",
        "def f(self, c):\n    insert_outbox_row(self._store, c, outbound_buffer, kind='k')\n",
        "def f(self, c):\n    insert_outbox_rows(self._store, c, schema.outbound_buffer, [])\n",
        "def f(self, rows):\n    held = set()\n    held.update(rows)\n    self._cache.update(x=1)\n",
        "def f(self):\n    return self._store.select(leases)\n",
    ],
)
def test_the_owner_check_admits_own_area_writes_outbox_inserts_and_non_builders(tmp_path: Path, body: str) -> None:
    src = _plant_runner_store(tmp_path, {_REQUEUE_MODULE: _REQUEUE_AREA + body})
    assert _table_owner_breaches(src, frozenset()) == []


@pytest.mark.parametrize(
    ("rel", "text", "admitted"),
    [
        (
            "runner/store/internal/base.py",
            'AREA = "seam"\ndef insert_fact_row(store, conn, table):\n    conn.execute(store.insert(table))\n',
            ("base", "insert_fact_row"),
        ),
        (
            "runner/store/internal/transactions.py",
            'AREA = "locks"\ndef lock_leases(store, c, t):\n    c.execute(store.update(t))\n',
            ("transactions", "lock_leases"),
        ),
        (
            "runner/store/internal/runner_transfer_store.py",
            'AREA = "transfer"\nclass RunnerTransferStore:\n'
            "    def copy_runner_tables(self, c):\n        c.execute(self._destination.insert(leases))\n",
            ("runner_transfer_store", "RunnerTransferStore.copy_runner_tables"),
        ),
        (
            "runner/store/internal/runner_transfer_store.py",
            'AREA = "transfer"\nclass RunnerRowRemovalStore:\n'
            "    def remove_runner_rows(self, c):\n        for t in T:\n            c.execute(self._store.delete(t))\n",
            ("runner_transfer_store", "RunnerRowRemovalStore.remove_runner_rows"),
        ),
        (
            "runner/store/internal/host_ingest_store.py",
            'AREA = "host_ingest"\ndef _append(destination, table):\n    destination.execute(table.insert())\n',
            ("host_ingest_store", "_append"),
        ),
        (
            "runner/store/internal/host_record_store.py",
            'AREA = "host_settings"\nclass _HostRecordStore:\n'
            "    def _apply(self, c):\n        c.execute(self._of.rows.update())\n",
            ("host_record_store", "_HostRecordStore._apply"),
        ),
    ],
)
def test_the_owner_check_admits_each_declared_writer(
    tmp_path: Path, rel: str, text: str, admitted: tuple[str, str]
) -> None:
    src = _plant_runner_store(tmp_path, {rel: text})
    assert _table_owner_breaches(src, frozenset())
    assert _table_owner_breaches(src, frozenset({admitted})) == []


def test_the_owner_check_fails_a_stale_admitted_writer(tmp_path: Path) -> None:
    src = _plant_runner_store(
        tmp_path, {"runner/store/internal/base.py": 'AREA = "seam"\ndef insert_fact_row():\n    pass\n'}
    )
    assert _table_owner_breaches(src, frozenset({("base", "insert_fact_row")}))


_PLANTED_PORTS = (
    "from typing import Protocol\n"
    "class IWriteLeaseRecord(Protocol):\n    def write(self) -> None: ...\n"
    "class IHostLocks(Protocol):\n    def lock(self) -> None: ...\n"
)


@pytest.mark.parametrize(
    "init",
    [
        "def __init__(self, store: RunnerStoreConnections, leases: IWriteLeaseRecord) -> None: ...\n",
        "def __init__(self, *, leases: ports.IWriteLeaseRecord) -> None: ...\n",
        "def __init__(self, leases: IWriteLeaseRecord | None = None) -> None: ...\n",
        "def __init__(self, leases: 'IWriteLeaseRecord') -> None: ...\n",
        "def __init__(self, leases: Callable[[], IWriteLeaseRecord]) -> None: ...\n",
    ],
)
def test_the_port_check_catches_an_adapter_handed_a_runner_port(tmp_path: Path, init: str) -> None:
    src = _plant_runner_store(
        tmp_path,
        {"runner/ports.py": _PLANTED_PORTS, _REQUEUE_MODULE: "class RequeueStore:\n    " + init},
    )
    assert _repository_port_breaches(src)


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        (
            _REQUEUE_MODULE,
            "class RequeueStore:\n    def __init__(self, store: RunnerStoreConnections, clock: IClock): ...\n",
        ),
        (_REQUEUE_MODULE, "class RequeueStore:\n    def record(self, leases: IWriteLeaseRecord) -> None: ...\n"),
        (
            "runner/store/internal/transactions.py",
            "class Units:\n    def __init__(self, store: RunnerStoreConnections, locks: IHostLocks) -> None: ...\n",
        ),
        (
            "runner/domain/service.py",
            "class Service:\n    def __init__(self, leases: IWriteLeaseRecord) -> None: ...\n",
        ),
    ],
)
def test_the_port_check_admits_foundation_ports_methods_the_unit_seam_and_the_domain(
    tmp_path: Path, rel: str, text: str
) -> None:
    src = _plant_runner_store(
        tmp_path, {"runner/ports.py": _PLANTED_PORTS, "foundation/clock.py": "class IClock(Protocol): ...\n", rel: text}
    )
    assert _repository_port_breaches(src) == []


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        ("runner/hosting/admission.py", "from winter_fleet.runner.store.handles import AdmissionHandle\n"),
        ("runner/lifecycle/drain.py", "def f(unit):\n    return unit_conn(unit)\n"),
        ("runner/settings/apply.py", "class HostSettingsApplyStore:\n    pass\n"),
        ("runner/lifecycle/lease.py", "def f(x):\n    return x.handle_of\n"),
        ("runner/lifecycle/lease.py", "def f(*, unit: ILeaseUnit) -> None: ...\n"),
        ("runner/store/internal/lease_record_store.py", "class S:\n    def write_locked(self, conn): ...\n"),
        ("runner/store/wiring.py", "def host_locked(conn): ...\n"),
        (
            "runner/hosting/ports.py",
            "class IHosted(Protocol):\n    def host_locked(self, conn) -> None: ...\n",
        ),
    ],
)
def test_the_handle_check_catches_every_handle_and_locked_twin(tmp_path: Path, rel: str, text: str) -> None:
    assert _handle_breaches(_plant_runner_store(tmp_path, {rel: text}))


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        ("runner/host_root.py", "class Root:\n    def _attach_locked(self): ...\n"),
        ("runner/process/internal/scratch.py", "class Dirs:\n    def _locked(self): ...\n"),
        ("runner/hosting/ports.py", "class IHosted(Protocol):\n    def host(self, *, transaction) -> None: ...\n"),
        ("runner/transfer/rows.py", "class RowCopy:\n    issued: dict\n"),
        ("hub/store/handles.py", "class AdmissionHandle: ...\n"),
    ],
)
def test_the_handle_check_admits_private_locks_outside_the_store_and_code_outside_the_runner(
    tmp_path: Path, rel: str, text: str
) -> None:
    assert _handle_breaches(_plant_runner_store(tmp_path, {rel: text})) == []


_OUTBOX_TABLES = frozenset({"outbound_buffer", "transcript_outbound_buffer"})
_INSERT_BUILDERS = frozenset({"insert", "insert_rows", "insert_from_select"})
_FACT_TABLES = frozenset(
    {"env_bindings", "binding_releases", "pause_parks", "pause_park_resumes", "requeues", "leases"}
)
_FACT_INSERT_SQL = re.compile(
    r"insert\s+(or\s+\w+\s+)?into\s+\W*(env_bindings|binding_releases|pause_parks|pause_park_resumes|requeues|leases)\b",
    re.IGNORECASE,
)
_OUTBOX_INSERT_SQL = re.compile(r"insert\s+(or\s+\w+\s+)?into\s+\W*(transcript_)?outbound_buffer\b", re.IGNORECASE)
_OUTBOX_SEAM_FILE = Path("runner") / "store" / "internal" / "base.py"


def _insert_breaches(
    src_root: Path, tables: frozenset[str], raw_insert: re.Pattern[str], what: str, *, exempt: tuple[Path, ...] = ()
) -> list[str]:
    """Each place under ``src_root`` (a ``blizzard`` package root) that inserts into one of ``tables`` other than
    through the seam in ``src/winter_fleet/runner/store/internal/base.py``: an insert builder (``insert``, ``insert_rows``,
    ``insert_from_select``, called on a store, on ``sqlalchemy``, or on the table itself) given one, under any name it
    was imported as, or raw ``INSERT INTO`` text matching ``raw_insert``. Runner migrations write the tables as they
    were and are not judged, nor is anything under an ``exempt`` root."""
    breaches: list[str] = []
    for path in _production_files(src_root):
        relative = path.relative_to(src_root)
        if relative == _OUTBOX_SEAM_FILE or relative.is_relative_to(Path("runner") / "store" / "migrations"):
            continue
        if any(relative.is_relative_to(root) for root in exempt):
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        names = set(tables)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                names |= {alias.asname for alias in node.names if alias.name in tables and alias.asname}
        where = path.relative_to(src_root.parent)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _terminal(node.func) in _INSERT_BUILDERS:
                receiver = node.func.value if isinstance(node.func, ast.Attribute) else None
                if any(_terminal(arg) in names for arg in (receiver, *node.args)):
                    breaches.append(f"{where}:{node.lineno} inserts into {what} outside the seam")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and raw_insert.search(node.value):
                breaches.append(f"{where}:{node.lineno} inserts into {what} outside the seam")
    return breaches


def _outbox_insert_breaches(src_root: Path) -> list[str]:
    return _insert_breaches(src_root, _OUTBOX_TABLES, _OUTBOX_INSERT_SQL, "an outbox table")


def _fact_insert_breaches(src_root: Path) -> list[str]:
    # The hub store has a ``leases`` table of its own, with no sequence.
    return _insert_breaches(src_root, _FACT_TABLES, _FACT_INSERT_SQL, "a sequenced fact table", exempt=(Path("hub"),))


def test_every_outbox_row_is_inserted_through_the_seam() -> None:
    """Every outbox ``seq`` comes from the runner's durable counter (``src/winter_fleet/runner/store/internal/base.py``'s
    ``insert_outbox_rows``), advanced in the transaction that writes the rows: an adapter that inserts into
    ``outbound_buffer`` or ``transcript_outbound_buffer`` any other way would mint a ``seq`` the counter never saw."""
    breaches = _outbox_insert_breaches(_SRC_DIR)
    assert not breaches, f"outbox inserts — a row written around its counter: {breaches}"


def test_every_sequenced_fact_row_is_inserted_through_the_seam() -> None:
    """Every ``seq`` on a bind, release, park, resume, requeue or lease comes from the runner's durable fact counter
    (``src/winter_fleet/runner/store/internal/base.py``'s ``insert_fact_row``), advanced in the transaction that writes the
    row: an adapter that inserts into one of them any other way writes a row no closure can order."""
    breaches = _fact_insert_breaches(_SRC_DIR)
    assert not breaches, f"fact inserts — a row written around its counter: {breaches}"


#: Tables whose dialect-specific table option is an admitted exception in
#: blizzard-context:/standards/persistence.md — every other table stays inside the portable surface.
_DIALECT_OPTION_ALLOWLIST = {"in_flight_elicitations", "host_outbound_buffer"}


def _tables_with_dialect_options() -> set[str]:
    from winter_fleet.hub.store.schema import metadata as hub_metadata
    from winter_fleet.runner.store.schema import metadata as runner_metadata

    return {
        table.name for metadata in (runner_metadata, hub_metadata) for table in metadata.tables.values() if table.kwargs
    }


def test_dialect_table_options_are_all_admitted() -> None:
    """A table that sets a dialect-specific option (``sqlite_autoincrement``) must be named by the persistence
    standard's Exception, so the allowlist and the standard move together."""
    unadmitted = _tables_with_dialect_options() - _DIALECT_OPTION_ALLOWLIST
    assert not unadmitted, f"dialect-specific table options outside the persistence Exception: {sorted(unadmitted)}"
    assert _tables_with_dialect_options() == _DIALECT_OPTION_ALLOWLIST, (
        "the allowlist names a table that no longer sets one"
    )


def _plant_outbox_insert(tmp_path: Path, rel: str, text: str) -> list[str]:
    src = tmp_path / "winter_fleet"
    (src / rel).parent.mkdir(parents=True, exist_ok=True)
    (src / rel).write_text(text)
    return _outbox_insert_breaches(src)


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        (
            "runner/store/internal/pause_store.py",
            "def f(self, conn):\n    conn.execute(self._store.insert(outbound_buffer).values(kind='k'))\n",
        ),
        (
            "runner/store/internal/usage_store.py",
            "def f(self, conn):\n    conn.execute(sa.insert(schema.transcript_outbound_buffer))\n",
        ),
        ("runner/store/internal/usage_store.py", "def f(conn):\n    conn.execute(outbound_buffer.insert())\n"),
        (
            "runner/store/internal/usage_store.py",
            "from winter_fleet.runner.store.schema import outbound_buffer as ob\ndef f(s):\n    return s.insert_rows(ob, [])\n",
        ),
        ("runner/store/internal/usage_store.py", "SQL = 'INSERT INTO outbound_buffer (kind) VALUES (1)'\n"),
        ("tools/invariants.py", "def f(c):\n    c.execute(insert(transcript_outbound_buffer))\n"),
    ],
)
def test_outbox_insert_check_catches_a_bypass(tmp_path: Path, rel: str, text: str) -> None:
    assert _plant_outbox_insert(tmp_path, rel, text)


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        (
            "runner/store/internal/base.py",
            "def f(store, conn):\n    conn.execute(store.insert(outbound_buffer).values(seq=1))\n",
        ),
        (
            "runner/store/internal/pause_store.py",
            "def f(self, conn):\n    insert_outbox_row(self._store, conn, outbound_buffer, kind='k')\n",
        ),
        (
            "runner/store/internal/transcript_ledger_store.py",
            "def f(self, conn):\n"
            "    insert_outbox_rows(self._store, conn, transcript_outbound_buffer, [{'final': False}])\n",
        ),
        (
            "runner/store/internal/pause_store.py",
            "def f(self, conn):\n    conn.execute(self._store.insert(pause_parks))\n",
        ),
        (
            "runner/store/migrations/versions/x.py",
            "def upgrade(bind):\n    bind.execute(sa.insert(outbound_buffer))\n",
        ),
    ],
)
def test_outbox_insert_check_admits_the_seam_and_other_tables(tmp_path: Path, rel: str, text: str) -> None:
    assert _plant_outbox_insert(tmp_path, rel, text) == []


def _plant_fact_insert(tmp_path: Path, rel: str, text: str) -> list[str]:
    src = tmp_path / "winter_fleet"
    (src / rel).parent.mkdir(parents=True, exist_ok=True)
    (src / rel).write_text(text)
    return _fact_insert_breaches(src)


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        (
            "runner/store/internal/environment_store.py",
            "def f(self, conn):\n    conn.execute(self._store.insert(env_bindings).values(chunk_id='c'))\n",
        ),
        ("runner/store/internal/requeue_store.py", "def f(conn):\n    conn.execute(requeues.insert())\n"),
        (
            "runner/store/internal/lease_record_store.py",
            "from winter_fleet.runner.store.schema import leases as ls\ndef f(s):\n    return s.insert_rows(ls, [])\n",
        ),
        ("runner/store/internal/pause_store.py", "def f(c):\n    c.execute(sa.insert(schema.pause_park_resumes))\n"),
        ("runner/store/internal/pause_store.py", "SQL = 'INSERT INTO pause_parks (lease_id) VALUES (1)'\n"),
        ("tools/invariants.py", "def f(c):\n    c.execute(insert(binding_releases))\n"),
    ],
)
def test_fact_insert_check_catches_a_bypass(tmp_path: Path, rel: str, text: str) -> None:
    assert _plant_fact_insert(tmp_path, rel, text)


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        (
            "runner/store/internal/base.py",
            "def f(store, conn):\n    conn.execute(store.insert(requeues).values(seq=1))\n",
        ),
        (
            "runner/store/internal/requeue_store.py",
            "def f(self, conn):\n    insert_fact_row(self._store, conn, requeues, chunk_id='c')\n",
        ),
        (
            "runner/store/internal/pause_store.py",
            "def f(self, conn):\n    conn.execute(self._store.insert(outbound_buffer))\n",
        ),
        ("runner/store/migrations/versions/x.py", "def upgrade(bind):\n    bind.execute(sa.insert(leases))\n"),
    ],
)
def test_fact_insert_check_admits_the_seam_and_other_tables(tmp_path: Path, rel: str, text: str) -> None:
    assert _plant_fact_insert(tmp_path, rel, text) == []


_EVENT_LOG_SERVICE_FILE = _HUB_DIR / "domain" / "chunk" / "event_log.py"
_CHUNK_EVENTS_STORE_FILE = _HUB_DIR / "store" / "internal" / "chunk_events_store.py"


def _record_event_call_sites(root: Path) -> list[str]:
    violations: list[str] = []
    for path in _production_files(root):
        if path in (_EVENT_LOG_SERVICE_FILE, _CHUNK_EVENTS_STORE_FILE):
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "record_event":
                violations.append(f"{path.relative_to(_REPO_ROOT)}:{node.lineno} calls record_event")
    return violations


def test_record_event_is_called_only_through_event_log_service() -> None:
    """Recording an event is what publishes it (``bzh:operational-event-log``):
    ``EventLogService.record`` (``src/winter_fleet/hub/domain/chunk/event_log.py``) is the only caller of the write
    repository's ``record_event`` — every event-authoring call site takes the service
    instead, so a new one can never land a row that stays unbroadcast."""
    violations = _record_event_call_sites(_SRC_DIR)
    assert not violations, f"M — record_event must be called only from EventLogService: {violations}"


_RUNNER_STORE_CONNECTIONS_FILE = _RUNNER_STORE_DIR / "scoped.py"


def test_runner_acquires_no_connection_outside_the_store_seam() -> None:
    """(plan: structural gates over runner wiring): every ``runner/`` module takes
    ``RunnerStoreConnections`` in place of a bare ``Engine`` — none may acquire a
    connection directly outside the connections seam itself."""
    violations = _bare_engine_accesses(_RUNNER_DIR, exempt=frozenset({_RUNNER_STORE_CONNECTIONS_FILE}))
    assert not violations, f"K — runner/ must route every connection through RunnerStoreConnections: {violations}"


def test_hub_store_internal_holds_no_http_client() -> None:
    """``hub/store/internal/`` is the SQL adapters' home, as every module there states. An
    HTTP client belongs to the package owning its own seam — `hub/forge/internal/`,
    `hub/work_sources/internal/` — never beside them."""
    violations = _violations(_HUB_STORE_INTERNAL_DIR, ("httpx2",))
    assert not violations, f"E — hub/store/internal/ is SQL-only: {violations}"


def _protocol_declarations(root: Path) -> list[str]:
    violations: list[str] = []
    for path in _production_files(root):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            for base in node.bases:
                name = base.id if isinstance(base, ast.Name) else getattr(base, "attr", None)
                if name == "Protocol":
                    violations.append(f"{path.relative_to(_REPO_ROOT)} declares Protocol class {node.name}")
    return violations


def test_no_protocol_is_declared_under_runner_store() -> None:
    """AC1: every seam Protocol lives beside the concept that uses it —
    ``runner/store/`` holds only adapters, schema, and errors, never a Protocol."""
    violations = _protocol_declarations(_RUNNER_STORE_DIR)
    assert not violations, f"F — runner/store/ must declare no Protocol: {violations}"


_RUNNER_STORE_INTERNAL_DIR = _RUNNER_STORE_DIR / "internal"
_RUNNER_STORE_SCHEMA_FILE = _RUNNER_STORE_DIR / "schema.py"
_RUNNER_STORE_SCOPED_FILE = _RUNNER_STORE_DIR / "scoped.py"
_RUNNER_STORE_GUARD_FILE = _RUNNER_STORE_DIR / "runner_guard.py"
_RUNNER_STORE_MIGRATIONS_DIR = _RUNNER_STORE_DIR / "migrations"
_RUNNER_COMPOSITION_FILE = _RUNNER_DIR / "composition.py"
_RUNNER_APP_FILE = _RUNNER_DIR / "app.py"

# AC3: every file outside the store's own package that still
# names ``sqlalchemy`` — each an accepted, individually-justified exception, not the
# store surface this criterion polices. ``None`` allows every name from that import;
# a tuple narrows to only those names.
_SQLALCHEMY_EXCEPTIONS: dict[Path, tuple[str, ...] | None] = {
    # Engine only, for DI typing — shared with src/winter_fleet/hub/composition.py, permanently out of
    # scope (plan's "Out of scope": "Engine in a composition root"). ``src/winter_fleet/hub/app.py`` holds the
    # graph's engine only as the handle it hands its own callers to dispose.
    _RUNNER_COMPOSITION_FILE: ("Engine",),
    _RUNNER_APP_FILE: ("Engine",),
    _RUNNER_DIR / "store" / "wiring.py": ("Engine",),
    _RUNNER_DIR / "store" / "store_files.py": ("Engine",),
    # IntegrityError only, for the replay-check catch: the collision itself IS the
    # business-logic check, so this one name stays local instead of the table-bound form.
    _RUNNER_DIR / "store" / "internal" / "host_jti_cache_store.py": ("IntegrityError",),
}


def _sqlalchemy_import_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "sqlalchemy" or alias.name.startswith("sqlalchemy."):
                    names.add("*")
        elif (
            isinstance(node, ast.ImportFrom)
            and node.module is not None
            and (node.module == "sqlalchemy" or node.module.startswith("sqlalchemy."))
        ):
            names.update(alias.name for alias in node.names)
    return names


def test_sqlalchemy_is_imported_only_from_the_store_seam() -> None:
    """AC3: ``sqlalchemy`` is a name the store's own adapters,
    schema, errors, statement guard and migrations may hold — every other module takes the Protocol seam,
    never the driver underneath it, bar the individually-justified exceptions above."""
    violations: list[str] = []
    for path in _production_files(_RUNNER_DIR):
        if (
            path.is_relative_to(_RUNNER_STORE_INTERNAL_DIR)
            or path in (_RUNNER_STORE_SCHEMA_FILE, _RUNNER_STORE_SCOPED_FILE, _RUNNER_STORE_GUARD_FILE)
            or path.is_relative_to(_RUNNER_STORE_MIGRATIONS_DIR)
        ):
            continue
        names = _sqlalchemy_import_names(path)
        if not names:
            continue
        allowed = _SQLALCHEMY_EXCEPTIONS.get(path, ())
        if allowed is None:
            continue
        extra = names if allowed == () else names - set(allowed)
        if extra:
            violations.append(f"{path.relative_to(_REPO_ROOT)} imports sqlalchemy name(s) {sorted(extra)}")
    assert not violations, f"H — sqlalchemy must stay inside the store seam: {violations}"


#: The runner host's composition modules: the composition that composes each runner, and the host root over it.
_RUNNER_HOST_COMPOSITION = frozenset({_RUNNER_COMPOSITION_FILE, _RUNNER_DIR / "host_root.py"})
_REGISTRY_INTERFACE_MODULE = "winter_fleet.foundation.registry.interface"


def _is_runner_area_wiring(path: Path, runner_dir: Path) -> bool:
    """A runner area's wiring module: a module named ``wiring`` under ``runner_dir`` that declares through the
    registry interface."""
    if path.name != "wiring.py" or not path.is_relative_to(runner_dir):
        return False
    tree = ast.parse(path.read_text(), filename=str(path))
    return any(
        isinstance(node, ast.ImportFrom) and node.module == _REGISTRY_INTERFACE_MODULE for node in ast.walk(tree)
    )


def _concrete_runner_store_namers(src_root: Path) -> list[str]:
    runner_dir = src_root / "runner"
    store_dir = runner_dir / "store"
    internal = store_dir / "internal"
    host_root = runner_dir / "host_root.py"
    adapters: set[str] = set()
    for path in sorted(internal.glob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        adapters |= {node.name for node in tree.body if isinstance(node, ast.ClassDef) and node.name.endswith("Store")}
    violations: list[str] = []
    for path in _production_files(src_root):
        if path.is_relative_to(internal) or path == host_root or path == store_dir / "wiring.py":
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                hit = adapters & {alias.name for alias in node.names}
                if hit:
                    violations.append(f"{path.relative_to(src_root)} imports {sorted(hit)}")
    return violations


def test_the_host_composition_is_the_only_code_naming_a_concrete_runner_store_adapter() -> None:
    """A concrete ``store/internal/`` adapter is named only by the host root or the adapter package's own wiring module
    — every other collaborator, the runner composition's among them, takes a Protocol seam or the ``RunnerStores``
    bundle."""
    violations = _concrete_runner_store_namers(_SRC_DIR)
    assert not violations, f"I — only the host's composition may name a concrete runner-store adapter: {violations}"


#: The runner's process-graph collaborators, built once for each runner its composition composes.
_RUNNER_GRAPH_CONSTRUCTORS = frozenset({"runner_store_bundle", "build_production_harnesses", "HarnessHealthCache"})


def _called_names(tree: ast.AST) -> list[tuple[str, int]]:
    calls: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
            if name is not None:
                calls.append((name, node.lineno))
    return calls


def _runner_graph_constructions(src_root: Path) -> list[str]:
    runner_dir = src_root / "runner"
    admitted = {src_root / each.relative_to(_SRC_DIR) for each in _RUNNER_HOST_COMPOSITION}
    violations: list[str] = []
    for path in _production_files(src_root):
        if path in admitted or _is_runner_area_wiring(path, runner_dir):
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        for name, lineno in _called_names(tree):
            if name in _RUNNER_GRAPH_CONSTRUCTORS:
                violations.append(f"{path.relative_to(src_root)}:{lineno} calls {name}")
    return violations


def test_the_host_composition_is_the_only_code_constructing_the_runner_process_graph_collaborators() -> None:
    """I: the process-graph constructors are called from the host's composition modules or a runner area's
    wiring module, and nowhere else under ``src/`` — every other root takes the one ``RunnerProcess`` graph."""
    violations = _runner_graph_constructions(_SRC_DIR)
    assert not violations, f"I — only the host's composition may construct the runner process graph: {violations}"


def _plant_runner_tree(tmp_path: Path, files: Mapping[str, str]) -> Path:
    """A planted ``blizzard`` source tree holding a runner-store adapter and each of ``files``, keyed by path under
    ``blizzard/``."""
    root = tmp_path / "winter_fleet"
    planted = {
        "runner/store/internal/pause_store.py": "class PauseStore:\n    pass\n",
        "runner/store/internal/settings_store.py": "class RunnerSettingsStore:\n    pass\n",
        **files,
    }
    for relative, text in planted.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(text)
    return root


_NAMES_AN_ADAPTER = "from winter_fleet.runner.store.internal.pause_store import PauseStore\n"
_NAMES_THE_SETTINGS_ADAPTER = "from winter_fleet.runner.store.internal.settings_store import RunnerSettingsStore\n"
_BUILDS_STORES = "from winter_fleet.runner.store.wiring import runner_store_bundle\nstores = runner_store_bundle()\n"
_DECLARES = "from winter_fleet.foundation.registry.interface import Registry\n"


@pytest.mark.parametrize(
    ("relative", "text", "fails"),
    [
        ("runner/loop/steps.py", _NAMES_AN_ADAPTER, True),
        ("runner/throttle/wiring.py", _DECLARES + _NAMES_AN_ADAPTER, True),
        ("runner/composition.py", _NAMES_AN_ADAPTER, True),
        ("runner/composition.py", _NAMES_THE_SETTINGS_ADAPTER, True),
        ("runner/host_root.py", _NAMES_AN_ADAPTER, False),
        ("runner/store/wiring.py", _DECLARES + _NAMES_AN_ADAPTER, False),
    ],
)
def test_the_adapter_naming_guard_judges_each_planted_module(
    tmp_path: Path, relative: str, text: str, fails: bool
) -> None:
    root = _plant_runner_tree(tmp_path, {relative: text})
    assert bool(_concrete_runner_store_namers(root)) is fails


@pytest.mark.parametrize(
    ("relative", "text", "fails"),
    [
        ("runner/loop/steps.py", _BUILDS_STORES, True),
        ("runner/harness/wiring.py", _BUILDS_STORES, True),
        ("runner/composition.py", _BUILDS_STORES, False),
        ("runner/host_root.py", _BUILDS_STORES, False),
        ("runner/store/wiring.py", _DECLARES + _BUILDS_STORES, False),
    ],
)
def test_the_graph_construction_guard_judges_each_planted_module(
    tmp_path: Path, relative: str, text: str, fails: bool
) -> None:
    root = _plant_runner_tree(tmp_path, {relative: text})
    assert bool(_runner_graph_constructions(root)) is fails


# The one roster of composition roots: modules that wire adapters, and so may import any
# package's ``internal/`` (``bzh:internal-visibility``).
_COMPOSITION_ROOTS = frozenset(
    {
        _HUB_DIR / "app.py",
        _HUB_DIR / "composition.py",
        _HUB_DIR / "process_root.py",
        _HUB_DIR / "cli" / "__init__.py",
        _HUB_DIR / "cli" / "local_root.py",
        _RUNNER_DIR / "app.py",
        _RUNNER_DIR / "edge_wiring.py",
        _RUNNER_DIR / "host_root.py",
        _RUNNER_DIR / "loop_wiring.py",
        _RUNNER_DIR / "cli" / "local_root.py",
        _RUNNER_DIR / "cli" / "host_command_root.py",
        _RUNNER_DIR / "cli" / "runtime.py",
        _RUNNER_COMPOSITION_FILE,
        _RUNNER_DIR / "cli" / "children.py",
        _SRC_DIR / "cli" / "command_root.py",
        _SRC_DIR / "cli" / "dev.py",
        _SRC_DIR / "tools" / "invariants.py",
        _SRC_DIR / "tools" / "compat" / "cli.py",
    }
)

_RUNNER_COMPOSITION_MODULE = "winter_fleet.runner.composition"


def _resolved_imports(path: Path, tree: ast.Module, src_root: Path) -> list[tuple[int, str]]:
    package = list(path.relative_to(src_root.parent).with_suffix("").parts)[:-1]
    targets: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            targets += [(node.lineno, alias.name) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - (node.level - 1)] if node.level else []
            module = ".".join([*base, *(node.module.split(".") if node.module else [])])
            targets += [(node.lineno, module), *((node.lineno, f"{module}.{alias.name}") for alias in node.names)]
    return targets


def _runner_composition_imports(root: Path, *, exempt: frozenset[Path], src_root: Path = _SRC_DIR) -> list[str]:
    violations: list[str] = []
    for path in _production_files(root):
        if path in exempt:
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        lines = {
            lineno
            for lineno, module in _resolved_imports(path, tree, src_root)
            if module == _RUNNER_COMPOSITION_MODULE or module.startswith(f"{_RUNNER_COMPOSITION_MODULE}.")
        }
        shown = path.relative_to(src_root.parent.parent)
        violations += [f"{shown}:{lineno} imports {_RUNNER_COMPOSITION_MODULE}" for lineno in sorted(lines)]
    return violations


def test_only_the_composition_roots_import_the_runner_composition_module() -> None:
    """`winter_fleet.runner.composition` is a wiring module, not a Protocol or a
    bundle seam — importing it in any form outside the composition roots means
    constructing runner stores outside their one approved wiring site
    (``bzh:dependency-injection``). Fail-closed: no name exemptions."""
    violations = _runner_composition_imports(_SRC_DIR, exempt=_COMPOSITION_ROOTS)
    assert not violations, (
        f"D5 — winter_fleet.runner.composition must only be imported at its composition roots: {violations}"
    )


#: What the hosting area, and the edge module seeding its runners, never import: the CLI framework and the CLI.
_HOSTING_REFUSED_IMPORTS = ("click", "winter_fleet.runner.cli")
_IMPORT_CALLS = frozenset({"import_module", "__import__"})


def _hosting_area_files(src_root: Path) -> list[Path]:
    seeding = src_root / "runner" / "host_seeding.py"
    return [*_production_files(src_root / "runner" / "hosting"), *([seeding] if seeding.exists() else [])]


def _hosting_cli_imports(src_root: Path) -> list[str]:
    """Each import of ``click`` or ``winter_fleet.runner.cli`` under ``src/winter_fleet/runner/hosting/`` or in
    ``src/winter_fleet/runner/host_seeding.py``: a plain, aliased, from-, relative or deferred import, or a string import
    through ``importlib``."""
    violations: list[str] = []
    for path in _hosting_area_files(src_root):
        tree = ast.parse(path.read_text(), filename=str(path))
        targets = _resolved_imports(path, tree, src_root)
        targets += [
            (node.lineno, node.args[0].value)
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and (node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None))
            in _IMPORT_CALLS
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ]
        shown = path.relative_to(src_root.parent).as_posix()
        violations += [
            f"{shown}:{lineno} imports {module}"
            for lineno, module in sorted(set(targets))
            if any(module == refused or module.startswith(f"{refused}.") for refused in _HOSTING_REFUSED_IMPORTS)
        ]
    return violations


def test_the_hosting_area_imports_no_click_or_runner_cli() -> None:
    """The hosting area and the edge module seeding its runners are click-free: a refusal is typed, and the CLI
    turns it into its own output (``bzh:dependency-injection``)."""
    assert not (violations := _hosting_cli_imports(_SRC_DIR)), violations


@pytest.mark.parametrize(
    "relative, statement",
    [
        ("runner/hosting/new.py", "import click"),
        ("runner/hosting/new.py", "import click.exceptions as failures"),
        ("runner/hosting/new.py", "from click import ClickException"),
        ("runner/hosting/new.py", "def f():\n    import click"),
        ("runner/hosting/inner/new.py", "from winter_fleet.runner.cli.runtime import seed_runners"),
        ("runner/hosting/new.py", "from winter_fleet.runner import cli"),
        ("runner/hosting/new.py", "from .. import cli"),
        ("runner/hosting/new.py", "from ..cli import runtime"),
        ("runner/hosting/new.py", "import importlib\nimportlib.import_module('winter_fleet.runner.cli.runtime')"),
        ("runner/host_seeding.py", "import click"),
        ("runner/host_seeding.py", "from .cli.runtime import seed_runners"),
    ],
)
def test_the_hosting_cli_guard_catches_a_planted_import(tmp_path: Path, relative: str, statement: str) -> None:
    src = tmp_path / "winter_fleet"
    path = src / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{statement}\n")
    assert _hosting_cli_imports(src)


def test_the_hosting_cli_guard_passes_a_clean_tree(tmp_path: Path) -> None:
    src = tmp_path / "winter_fleet"
    (src / "runner" / "hosting").mkdir(parents=True)
    (src / "runner" / "hosting" / "new.py").write_text("from winter_fleet.runner.hosting.model import SEED\n")
    (src / "runner" / "host_seeding.py").write_text("from winter_fleet.runner.client import x\nimport clickhouse\n")
    assert _hosting_cli_imports(src) == []


def test_the_composition_import_guard_fails_a_planted_import_outside_the_roots(tmp_path: Path) -> None:
    root = tmp_path / "src" / "winter_fleet"
    importer = "from winter_fleet.runner.composition import HostProcess\n"
    for relative in ("runner/loop/steps.py", "runner/host_root.py"):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(importer)
    exempt = frozenset({root / "runner" / "host_root.py"})
    assert _runner_composition_imports(root, exempt=exempt, src_root=root) == [
        "src/winter_fleet/runner/loop/steps.py:1 imports winter_fleet.runner.composition"
    ]


def _write_session_store_accesses(root: Path, *, exempt: frozenset[Path]) -> list[str]:
    violations: list[str] = []
    for path in _production_files(root):
        if path in exempt:
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            names_write_store = (isinstance(node, ast.Name) and node.id == "IWriteSessionStore") or (
                isinstance(node, ast.Attribute) and node.attr == "IWriteSessionStore"
            )
            if names_write_store:
                assert isinstance(node, ast.Name | ast.Attribute)
                violations.append(f"{path.relative_to(_REPO_ROOT)}:{node.lineno} names IWriteSessionStore")
    return violations


def test_iwritesessionstore_is_named_only_inside_sessions_or_the_composition_root() -> None:
    """Only `foundation/operator_sessions/` (the Protocol's own package) and the hub's `SessionService` module may
    name `IWriteSessionStore` — every CLI module, the hub's login/logout included, takes the `SessionService`
    application service instead, never the raw write seam (``bzh:controller-read-only``)."""
    sessions_dir = _FOUNDATION_DIR / "operator_sessions"
    exempt = _COMPOSITION_ROOTS | set(sessions_dir.rglob("*.py")) | {_HUB_DIR / "cli" / "session_service.py"}
    violations = _write_session_store_accesses(_SRC_DIR, exempt=exempt)
    assert not violations, (
        f"D4 — IWriteSessionStore must be named only inside foundation/operator_sessions/ and hub/cli/session_service.py: {violations}"
    )


_RUNNER_API_DIR = _RUNNER_DIR / "api"


def test_runner_api_names_no_write_capable_store_or_bundle() -> None:
    """AC: a runner route resolves only ``RunnerReadStores`` and its
    per-concept mutation services — never ``RunnerStores`` nor an ``IWrite*`` seam, which
    would let a route mutate directly instead of delegating to a domain service."""
    violations: list[str] = []
    for path in _production_files(_RUNNER_API_DIR):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            for alias in node.names:
                is_write_repository = alias.name.startswith("IWrite") and alias.name.endswith("Repository")
                if alias.name == "RunnerStores" or is_write_repository:
                    violations.append(f"{path.relative_to(_REPO_ROOT)} imports {alias.name}")
    assert not violations, f"J — runner/api/ must name no write-capable store or bundle: {violations}"


def _wire_model_names() -> set[str]:
    names: set[str] = set()
    for path in sorted(_WIRE_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                names.add(node.name)
    return names


def _wire_cross_model_constructions() -> list[str]:
    wire_names = _wire_model_names()
    violations: list[str] = []
    for path in sorted(_WIRE_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        for cls in tree.body:
            if not isinstance(cls, ast.ClassDef):
                continue
            for method in cls.body:
                if not isinstance(method, ast.FunctionDef | ast.AsyncFunctionDef):
                    continue
                for node in ast.walk(method):
                    if not isinstance(node, ast.Call):
                        continue
                    name = node.func.id if isinstance(node.func, ast.Name) else None
                    if name is None or name not in wire_names or name == cls.name:
                        continue
                    violations.append(f"{path.relative_to(_REPO_ROOT)}::{cls.name}.{method.name} constructs {name}")
    return violations


def test_no_wire_model_projects_into_another() -> None:
    """O (``bzh:shared-kernel``): a wire model is a pydantic shape,
    never a projection — no method under ``wire/`` may instantiate another wire model,
    only its own class (a classmethod's bare ``cls(...)``, or a ``default_factory``
    supplying a sibling default outside any method body, are model config, not this)."""
    violations = _wire_cross_model_constructions()
    assert not violations, f"O — wire/ must declare no cross-model projection: {violations}"


def _internal_crossings(src_root: Path, *, exempt: frozenset[Path]) -> list[str]:
    """Every import of a module under ``<owner>/internal/`` from a module outside ``<owner>``.
    Absolute, relative, and ``from <owner> import internal`` forms all resolve to the module
    path they name before the owner comparison."""
    top = src_root.name
    violations: list[str] = []
    for path in _production_files(src_root):
        if path in exempt:
            continue
        importer = list(path.relative_to(src_root.parent).with_suffix("").parts)
        if path.name == "__init__.py":
            importer = importer[:-1]
        package = importer if path.name == "__init__.py" else importer[:-1]
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                named = [alias.name.split(".") for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = package[: len(package) - (node.level - 1)] if node.level else []
                base = [*base, *(node.module.split(".") if node.module else [])]
                named = [base, *([*base, alias.name] for alias in node.names)]
            else:
                continue
            for module in named:
                if module[:1] != [top] or "internal" not in module:
                    continue
                owner = module[: module.index("internal")]
                if importer[: len(owner)] != owner:
                    violations.append(
                        f"{path.relative_to(src_root.parent.parent)}:{node.lineno} imports {'.'.join(module)}"
                        f" (internal to {'.'.join(owner)})"
                    )
                    break
    return violations


def test_internal_is_imported_only_by_its_owner_or_a_composition_root() -> None:
    """``<pkg>/internal/`` is private to ``<pkg>`` and everything below it — any other
    importer is a composition root (``bzh:internal-visibility``). One generic check over
    every ``internal/`` under ``src/winter_fleet/``, no per-name roster beyond the roots."""
    violations = _internal_crossings(_SRC_DIR, exempt=_COMPOSITION_ROOTS)
    assert not violations, f"P — internal/ is importable only by its owner or a composition root: {violations}"


def _plant(tmp_path: Path, importer: str, statement: str) -> list[str]:
    """A two-package tree where ``blizzard/a/internal/x.py`` is a's private module and
    ``importer`` holds one ``statement`` — the crossings the generic check must catch."""
    src = tmp_path / "winter_fleet"
    for rel, text in {
        "__init__.py": "",
        "a/__init__.py": "",
        "a/internal/__init__.py": "",
        "a/internal/x.py": "VALUE = 1\n",
        "b/__init__.py": "",
        "a/sibling.py": "",
    }.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(text)
    (src / importer).write_text(f"{statement}\n")
    return _internal_crossings(src, exempt=frozenset())


@pytest.mark.parametrize(
    ("importer", "statement"),
    [
        ("b/mod.py", "from winter_fleet.a.internal.x import VALUE"),
        ("b/mod.py", "import winter_fleet.a.internal.x"),
        ("b/mod.py", "from winter_fleet.a import internal"),
        ("b/mod.py", "from winter_fleet.a.internal import x"),
        ("b/mod.py", "from ..a.internal.x import VALUE"),
        ("b/mod.py", "from ..a import internal"),
    ],
)
def test_internal_check_catches_every_import_form(tmp_path: Path, importer: str, statement: str) -> None:
    violations = _plant(tmp_path, importer, statement)
    assert len(violations) == 1
    assert violations[0].endswith("(internal to winter_fleet.a)")


@pytest.mark.parametrize(
    ("importer", "statement"),
    [
        ("a/sibling.py", "from winter_fleet.a.internal.x import VALUE"),
        ("a/sibling.py", "from .internal.x import VALUE"),
        ("a/internal/y.py", "from winter_fleet.a.internal import x"),
        ("a/__init__.py", "from .internal import x"),
        ("b/mod.py", "from winter_fleet.a import sibling"),
    ],
)
def test_internal_check_admits_the_owner_and_public_imports(tmp_path: Path, importer: str, statement: str) -> None:
    assert _plant(tmp_path, importer, statement) == []


#: The harness binding ids, in the catalog's order — the one roster every other binding list derives from.
_HARNESS_IDS = tuple(kind.harness_id for kind in HARNESS_SECTION_KINDS)
#: The binding packages a harness id's binary version selects, beside the package named by that id.
_VERSION_BINDING_PACKAGES = ("opencode_v2",)
#: The family each version-selected package belongs to: it may import that family's ``section`` module, and nothing
#: else of it, since the section holds the family's shared facts (its id).
_VERSION_BINDING_FAMILY = {"opencode_v2": "opencode"}
_ADAPTER_PACKAGES = (*_HARNESS_IDS, *_VERSION_BINDING_PACKAGES)
_PROCESS_PROBE_FILE = _RUNNER_DIR / "process" / "probe.py"
_LINUX_PROCESS_PROBE_FILE = _RUNNER_DIR / "process" / "internal" / "linux_process_probe.py"


def _adapter_breach(module: str, *, harness: str, in_harness: bool, own: str | None, may_name: bool) -> str | None:
    """Why one imported ``module`` breaches the adapter boundary for its importer, or ``None``."""
    runner = harness.rsplit(".", 1)[0]
    loops = (f"{runner}.loop", f"{runner}.loop_wiring")
    if in_harness and any(module == loop or module.startswith(f"{loop}.") for loop in loops):
        return "harness -> loop"
    if in_harness and not may_name and module == f"{harness}.wiring":
        return "harness -> wiring, which names every adapter"
    target = next(
        (
            name
            for name in _ADAPTER_PACKAGES
            if module == f"{harness}.{name}" or module.startswith(f"{harness}.{name}.")
        ),
        None,
    )
    if target is None or target == own:
        return None
    if own is not None:
        section = f"{harness}.{target}.section"
        if _VERSION_BINDING_FAMILY.get(own) == target and (module == section or module.startswith(f"{section}.")):
            return None
        return "adapter -> other adapter"
    return None if may_name else "adapter named outside wiring and the composition roots"


def _adapter_isolation_violations(src_root: Path, *, exempt: frozenset[Path]) -> list[str]:
    """Every import statement breaching the harness adapter boundary under ``src_root``: the
    harness core or any other module naming an adapter package, an adapter naming the other, and
    any harness module importing ``runner/loop`` or its composition root. ``src/winter_fleet/runner/harness/wiring.py`` and
    ``exempt`` may name an adapter; since wiring names both, any other harness module importing it
    reaches every adapter through it."""
    harness = f"{src_root.name}.runner.harness"
    wiring = src_root / "runner" / "harness" / "wiring.py"
    violations: list[str] = []
    for path in _production_files(src_root):
        parts = path.relative_to(src_root).parts
        in_harness = parts[:2] == ("runner", "harness")
        own = parts[2] if in_harness and len(parts) > 3 and parts[2] in _ADAPTER_PACKAGES else None
        may_name = path == wiring or path in exempt
        tree = ast.parse(path.read_text(), filename=str(path))
        breaches: dict[int, str] = {}
        for lineno, module in _resolved_imports(path, tree, src_root):
            breach = _adapter_breach(module, harness=harness, in_harness=in_harness, own=own, may_name=may_name)
            if breach is not None:
                breaches.setdefault(lineno, f"{module} ({breach})")
        shown = path.relative_to(src_root.parent.parent)
        violations += [f"{shown}:{lineno} imports {breach}" for lineno, breach in sorted(breaches.items())]
    return violations


def test_adapters_are_named_only_by_the_harness_wiring_and_the_composition_roots() -> None:
    """The harness core names no adapter, an adapter never names the other, and only
    ``src/winter_fleet/runner/harness/wiring.py`` and the composition roots import an adapter package
    (``bzh:pluggable-seams``); nothing under ``harness/`` imports ``runner/loop``."""
    violations = _adapter_isolation_violations(
        _SRC_DIR,
        exempt=_COMPOSITION_ROOTS
        | {_RUNNER_DIR / "cli" / name for name in ("opencode_drive.py", "opencode.py", "opencode_attend.py")}
        | {_RUNNER_DIR / "cli" / "local_command.py"},
    )
    assert not violations, f"S — adapter isolation: {violations}"


def _plant_harness(tmp_path: Path, importer: str, statement: str) -> list[str]:
    """A harness tree with both adapter packages, a core module, the wiring module, and a loop
    package, where ``importer`` holds one ``statement``."""
    src = tmp_path / "winter_fleet"
    for rel in (
        "__init__.py",
        "runner/__init__.py",
        "runner/loop/__init__.py",
        "runner/loop_wiring.py",
        "runner/api/__init__.py",
        "runner/harness/__init__.py",
        "runner/harness/core.py",
        "runner/harness/wiring.py",
        "runner/harness/claude_code/__init__.py",
        "runner/harness/claude_code/section.py",
        "runner/harness/opencode/__init__.py",
        "runner/harness/opencode/a.py",
        "runner/harness/opencode/paths.py",
        "runner/harness/opencode/compatibility/__init__.py",
        "runner/harness/opencode/section.py",
        "runner/harness/opencode_v2/__init__.py",
    ):
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text("")
    (src / importer).parent.mkdir(parents=True, exist_ok=True)
    (src / importer).write_text(f"{statement}\n")
    return _adapter_isolation_violations(src, exempt=frozenset({src / "runner" / "composition.py"}))


@pytest.mark.parametrize(
    ("importer", "statement", "breach"),
    [
        ("runner/harness/core.py", "from winter_fleet.runner.harness.opencode.a import X", "adapter named outside"),
        ("runner/harness/core.py", "from winter_fleet.runner.harness import claude_code", "adapter named outside"),
        ("runner/harness/core.py", "from .opencode import a", "adapter named outside"),
        (
            "runner/harness/opencode/a.py",
            "from winter_fleet.runner.harness.claude_code.section import X",
            "other adapter",
        ),
        ("runner/harness/opencode/a.py", "from ..claude_code import section", "other adapter"),
        ("runner/harness/opencode/compatibility/x.py", "from ...claude_code import section", "other adapter"),
        ("runner/api/x.py", "import winter_fleet.runner.harness.claude_code.section", "adapter named outside"),
        (
            "runner/harness/opencode_v2/a.py",
            "from winter_fleet.runner.harness.opencode.paths import X",
            "other adapter",
        ),
        (
            "runner/harness/opencode_v2/a.py",
            "from winter_fleet.runner.harness.claude_code.section import X",
            "other adapter",
        ),
        ("runner/harness/opencode/a.py", "from winter_fleet.runner.harness.opencode_v2.a import X", "other adapter"),
        ("runner/harness/core.py", "from winter_fleet.runner.loop.steps import X", "harness -> loop"),
        ("runner/harness/opencode/a.py", "from winter_fleet.runner import loop", "harness -> loop"),
        ("runner/harness/core.py", "from winter_fleet.runner.loop_wiring import X", "harness -> loop"),
        ("runner/harness/claude_code/section.py", "from winter_fleet.runner.harness.wiring import X", "-> wiring"),
        ("runner/harness/claude_code/section.py", "from winter_fleet.runner.harness import wiring", "-> wiring"),
        ("runner/harness/opencode/a.py", "from ..wiring import X", "-> wiring"),
        ("runner/harness/core.py", "from .wiring import X", "-> wiring"),
    ],
)
def test_adapter_isolation_catches_every_breach(tmp_path: Path, importer: str, statement: str, breach: str) -> None:
    violations = _plant_harness(tmp_path, importer, statement)
    assert len(violations) == 1
    assert breach in violations[0]


@pytest.mark.parametrize(
    ("importer", "statement"),
    [
        ("runner/harness/wiring.py", "from winter_fleet.runner.harness.opencode.a import X"),
        ("runner/harness/wiring.py", "from .claude_code import section"),
        ("runner/composition.py", "from winter_fleet.runner.harness.claude_code.section import X"),
        ("runner/harness/opencode/compatibility/x.py", "from winter_fleet.runner.harness.opencode import paths"),
        ("runner/harness/opencode/a.py", "from .compatibility import x"),
        ("runner/harness/opencode_v2/a.py", "from winter_fleet.runner.harness.opencode.section import X"),
        ("runner/harness/opencode/a.py", "from winter_fleet.runner.harness.core import X"),
        ("runner/api/x.py", "from winter_fleet.runner.harness.core import X"),
        ("runner/api/x.py", "from winter_fleet.runner.harness.wiring import X"),
    ],
)
def test_adapter_isolation_admits_wiring_roots_and_own_adapter(tmp_path: Path, importer: str, statement: str) -> None:
    assert _plant_harness(tmp_path, importer, statement) == []


@dataclass(frozen=True)
class _FlatSeam:
    """One flat ``internal/`` seam, every module of its ``internal/`` classed. ``package`` is the seam's package path
    under the source root; ``adapters`` and ``helpers`` are module stems in its ``internal/``; ``wiring`` holds the
    package-relative paths that may name an adapter, in ``internal/`` or beside it."""

    package: str
    adapters: frozenset[str]
    helpers: frozenset[str] = frozenset()
    wiring: frozenset[str] = frozenset({"internal/factory.py"})


#: The flat ``internal/`` seams ``bzh:pluggable-seams`` names as the reference shape. A module a roster does not class
#: fails the check until someone places it.
_FLAT_SEAMS = (
    _FlatSeam(
        package="hub/forge",
        adapters=frozenset({"github_auth", "github_landing", "github_readiness", "github_web"}),
        helpers=frozenset({"github_grants", "github_refusals", "github_rates", "github_reads", "read_only_transport"}),
        wiring=frozenset({"internal/factory.py", "internal/authorizations.py", "web.py", "wiring.py"}),
    ),
    _FlatSeam(
        package="hub/work_sources",
        adapters=frozenset({"github_work_source", "hub_work_source"}),
        helpers=frozenset({"client"}),
    ),
    _FlatSeam(package="hub/auth/oauth", adapters=frozenset({"github_provider", "oidc_provider"})),
)


def _flat_seam_breaches(src_root: Path, seams: Iterable[_FlatSeam], *, exempt: frozenset[Path]) -> list[str]:
    """Every breach of a flat ``internal/`` seam under ``src_root``: an adapter importing another adapter of its seam;
    any module other than the seam's wiring or ``exempt`` (the composition roots) naming an adapter; and a module in a
    rostered ``internal/`` its roster does not class."""
    violations: list[str] = []
    for seam in seams:
        package = src_root / seam.package
        internal = package / "internal"
        wiring = {package / rel for rel in seam.wiring}
        dotted = ".".join((src_root.name, *Path(seam.package).parts, "internal"))
        classed = seam.adapters | seam.helpers
        for path in sorted(internal.glob("*.py")) if internal.is_dir() else []:
            if path.stem != "__init__" and path.stem not in classed and path not in wiring:
                where = path.relative_to(src_root.parent.parent)
                violations.append(f"{where}:1 is unclassed (place it in the seam's roster)")
        for path in _production_files(src_root):
            own = path.stem if path.parent == internal and path.stem in seam.adapters else None
            may_name = path in wiring or path in exempt
            tree = ast.parse(path.read_text(), filename=str(path))
            breaches: dict[int, str] = {}
            for lineno, module in _resolved_imports(path, tree, src_root):
                target = next(
                    (a for a in seam.adapters if module == f"{dotted}.{a}" or module.startswith(f"{dotted}.{a}.")),
                    None,
                )
                if target is None or target == own:
                    continue
                if own is not None:
                    breaches.setdefault(lineno, f"{module} (adapter -> other adapter)")
                elif not may_name:
                    breaches.setdefault(lineno, f"{module} (adapter named outside wiring and the composition roots)")
            shown = path.relative_to(src_root.parent.parent)
            violations += [f"{shown}:{lineno} imports {breach}" for lineno, breach in sorted(breaches.items())]
    return violations


def test_flat_internal_seams_keep_their_adapters_apart() -> None:
    """``bzh:pluggable-seams``: on each flat ``internal/`` seam no adapter imports another, only the seam's wiring and
    the composition roots name an adapter, and every module of its ``internal/`` is classed adapter, helper or
    wiring."""
    violations = _flat_seam_breaches(_SRC_DIR, _FLAT_SEAMS, exempt=_COMPOSITION_ROOTS)
    assert not violations, f"S — flat-seam adapter isolation: {violations}"


_PLANTED_SEAM = _FlatSeam(
    package="hub/forge",
    adapters=frozenset({"alpha", "beta"}),
    helpers=frozenset({"shared"}),
    wiring=frozenset({"internal/factory.py", "web.py"}),
)


def _plant_flat_seam(tmp_path: Path, importer: str, statement: str) -> list[str]:
    """A flat forge seam with two adapters, a helper, its factory and a kind selector beside it, where ``importer``
    holds one ``statement``."""
    src = tmp_path / "winter_fleet"
    for rel in (
        "__init__.py",
        "hub/__init__.py",
        "hub/app.py",
        "hub/api/__init__.py",
        "hub/forge/__init__.py",
        "hub/forge/web.py",
        "hub/forge/internal/__init__.py",
        "hub/forge/internal/alpha.py",
        "hub/forge/internal/beta.py",
        "hub/forge/internal/shared.py",
        "hub/forge/internal/factory.py",
    ):
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text("")
    (src / importer).parent.mkdir(parents=True, exist_ok=True)
    (src / importer).write_text(f"{statement}\n")
    return _flat_seam_breaches(src, (_PLANTED_SEAM,), exempt=frozenset({src / "hub" / "app.py"}))


@pytest.mark.parametrize(
    ("importer", "statement", "breach"),
    [
        (
            "hub/forge/internal/alpha.py",
            "from winter_fleet.hub.forge.internal.beta import X",
            ":1 imports winter_fleet.hub.",
        ),
        ("hub/forge/internal/alpha.py", "from .beta import X", "other adapter"),
        ("hub/forge/internal/alpha.py", "from winter_fleet.hub.forge.internal import beta", "other adapter"),
        ("hub/forge/internal/shared.py", "from .alpha import X", "adapter named outside"),
        ("hub/forge/rates.py", "from winter_fleet.hub.forge.internal.alpha import X", "adapter named outside"),
        ("hub/api/x.py", "from winter_fleet.hub.forge.internal.beta import X", "adapter named outside"),
        ("hub/forge/internal/gamma.py", "", "internal/gamma.py:1 is unclassed"),
    ],
)
def test_flat_seam_check_catches_every_breach(tmp_path: Path, importer: str, statement: str, breach: str) -> None:
    violations = _plant_flat_seam(tmp_path, importer, statement)
    assert len(violations) == 1
    assert breach in violations[0]


@pytest.mark.parametrize(
    ("importer", "statement"),
    [
        ("hub/forge/internal/alpha.py", "from winter_fleet.hub.forge.internal.shared import X"),
        ("hub/forge/internal/beta.py", "from .shared import X"),
        ("hub/forge/internal/factory.py", "from .alpha import X"),
        ("hub/forge/web.py", "from winter_fleet.hub.forge.internal.beta import X"),
        ("hub/app.py", "from winter_fleet.hub.forge.internal.alpha import X"),
        ("hub/forge/rates.py", "from winter_fleet.hub.forge.internal.shared import X"),
    ],
)
def test_flat_seam_check_admits_helpers_wiring_and_roots(tmp_path: Path, importer: str, statement: str) -> None:
    assert _plant_flat_seam(tmp_path, importer, statement) == []


def test_the_process_probe_is_declared_under_runner_process() -> None:
    """``IProcessProbe`` lives in ``runner/process/``, so a harness reaches the probe without importing
    ``runner/loop``; the ``/proc`` driver ``LinuxProcessProbe`` lives under ``runner/process/internal/``,
    and :data:`_MOVED_HOMES` routes every import of it there."""

    def declared(path: Path) -> set[str]:
        tree = ast.parse(path.read_text(), filename=str(path))
        return {node.name for node in tree.body if isinstance(node, ast.ClassDef)}

    assert "IProcessProbe" in declared(_PROCESS_PROBE_FILE)
    assert "LinuxProcessProbe" in declared(_LINUX_PROCESS_PROBE_FILE)


_LOOP_DIR = _RUNNER_DIR / "loop"
_LOOP_DRIVER = frozenset({_LOOP_DIR / "context.py", _LOOP_DIR / "tick.py"})
_LOOP_STEPS = _LOOP_DIR / "steps.py"
_RUNNER_EDGES = (_RUNNER_DIR / "api", _RUNNER_DIR / "cli")
_STORE_BUNDLES = frozenset(
    {"RunnerStores", "RunnerReadStores", "IReadRunnerStore", "IWriteRunnerStore", "HostStores", "HostReadStores"}
)
_LOOP_CONTEXT = frozenset({"LoopContext"})


def _without_dispatch(tree: ast.Module) -> ast.Module:
    """``tree`` minus the dispatch code of ``src/winter_fleet/runner/loop/steps.py``: the ``LoopContext`` import
    and the ``Step`` base class's ``ctx`` field. Every phase body is left in, so it is held to the same
    guards as any step."""
    tree.body = [
        node
        for node in tree.body
        if not (isinstance(node, ast.ImportFrom) and [alias.name for alias in node.names] == ["LoopContext"])
    ]
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "Step":
            node.body = [
                stmt
                for stmt in node.body
                if not (
                    isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.target.id == "ctx"
                )
            ]
    return tree


def _scanned(
    root: Path,
    exempt: frozenset[Path],
    exempt_dirs: tuple[Path, ...],
    dispatch: frozenset[Path] = frozenset({_LOOP_STEPS}),
) -> list[tuple[Path, ast.Module]]:
    scanned: list[tuple[Path, ast.Module]] = []
    for path in _production_files(root):
        if path in exempt or any(path.is_relative_to(d) for d in exempt_dirs):
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        scanned.append((path, _without_dispatch(tree) if path in dispatch else tree))
    return scanned


def _naming_sites(
    root: Path,
    names: frozenset[str],
    *,
    exempt: frozenset[Path],
    exempt_dirs: tuple[Path, ...] = (),
    src_root: Path = _SRC_DIR,
    dispatch: frozenset[Path] = frozenset({_LOOP_STEPS}),
) -> list[str]:
    sites: set[tuple[str, int, str]] = set()
    for path, tree in _scanned(root, exempt, exempt_dirs, dispatch):
        shown = str(path.relative_to(src_root.parent.parent))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id in names:
                sites.add((shown, node.lineno, node.id))
            elif isinstance(node, ast.Attribute) and node.attr in names:
                sites.add((shown, node.lineno, node.attr))
            elif isinstance(node, ast.ImportFrom):
                sites |= {(shown, node.lineno, alias.name) for alias in node.names if alias.name in names}
    return [f"{shown}:{lineno} names {name}" for shown, lineno, name in sorted(sites)]


def test_only_the_loop_driver_and_composition_roots_name_loop_context() -> None:
    violations = _naming_sites(_SRC_DIR, _LOOP_CONTEXT, exempt=_LOOP_DRIVER | _COMPOSITION_ROOTS)
    assert not violations, f"bzh:narrow-seams — a step types its ctx by its own Protocol, not LoopContext: {violations}"


def test_only_the_roots_driver_and_edges_name_a_runner_store_bundle() -> None:
    # The store wiring assembles the bundles out of the registered adapters.
    exempt = _LOOP_DRIVER | _COMPOSITION_ROOTS | {_RUNNER_DIR / "stores.py", _RUNNER_DIR / "store" / "wiring.py"}
    violations = _naming_sites(_RUNNER_DIR, _STORE_BUNDLES, exempt=exempt, exempt_dirs=_RUNNER_EDGES)
    assert not violations, f"bzh:narrow-seams — a runner core module takes individual store seams: {violations}"


def test_no_runner_loop_module_is_a_composition_root_or_imports_composition() -> None:
    violations = [str(root) for root in _COMPOSITION_ROOTS if root.is_relative_to(_LOOP_DIR)]
    violations += _runner_composition_imports(_LOOP_DIR, exempt=frozenset())
    assert not violations, f"bzh:narrow-seams — the loop is wired from outside, never wires itself: {violations}"


def _declares_protocol(node: ast.ClassDef) -> bool:
    return any(
        (isinstance(base, ast.Name) and base.id == "Protocol")
        or (isinstance(base, ast.Attribute) and base.attr == "Protocol")
        for base in node.bases
    )


def _annotated_names(tree: ast.Module) -> list[tuple[str, int, ast.expr | None]]:
    """Every function parameter and class field in ``tree`` as ``(name, lineno, annotation)``."""
    found: list[tuple[str, int, ast.expr | None]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            args = (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
            found += [(arg.arg, arg.lineno, arg.annotation) for arg in args]
        elif isinstance(node, ast.ClassDef):
            found += [
                (stmt.target.id, stmt.lineno, stmt.annotation)
                for stmt in node.body
                if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)
            ]
    return found


def _named_types(annotation: ast.expr | None) -> set[str]:
    """Every type an annotation names, bare or module-qualified, unioned or wrapped."""
    if annotation is None:
        return set()
    return {
        node.id if isinstance(node, ast.Name) else node.attr
        for node in ast.walk(annotation)
        if isinstance(node, ast.Name | ast.Attribute)
    }


def _step_contexts(
    root: Path,
    *,
    exempt: frozenset[Path],
    exempt_dirs: tuple[Path, ...],
    src_root: Path = _SRC_DIR,
    dispatch: frozenset[Path] = frozenset({_LOOP_STEPS}),
) -> tuple[list[str], set[str]]:
    """Each step's context typing: a ``ctx`` must be a Protocol its own module declares, and any other
    parameter or field typed by a step context — ``LoopContext``, or a Protocol some ``ctx`` is typed by —
    must name one its own module declares, so renaming the parameter never smuggles in a foreign context."""
    scanned = _scanned(root, exempt, exempt_dirs, dispatch)
    violations: list[str] = []
    contexts: set[str] = set()
    local_by_path: dict[Path, set[str]] = {}
    for path, tree in scanned:
        local = {node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef) and _declares_protocol(node)}
        local_by_path[path] = local
        for name, lineno, annotation in _annotated_names(tree):
            if name != "ctx":
                continue
            if isinstance(annotation, ast.Name) and annotation.id in local:
                contexts.add(annotation.id)
            else:
                shown = ast.unparse(annotation) if annotation else "nothing"
                violations.append(f"{path.relative_to(src_root.parent.parent)}:{lineno} types ctx by {shown}")
    step_contexts = contexts | _LOOP_CONTEXT
    for path, tree in scanned:
        for name, lineno, annotation in _annotated_names(tree):
            foreign = sorted((_named_types(annotation) & step_contexts) - local_by_path[path])
            if name != "ctx" and foreign:
                violations.append(
                    f"{path.relative_to(src_root.parent.parent)}:{lineno} types {name} by step context {foreign[0]}"
                )
    return violations, contexts


def _conformance_sentinels(context_file: Path) -> set[str]:
    tree = ast.parse(context_file.read_text(), filename=str(context_file))
    return {
        node.annotation.slice.id
        for node in ast.walk(tree)
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.annotation, ast.Subscript)
        and isinstance(node.annotation.value, ast.Name)
        and node.annotation.value.id == "type"
        and isinstance(node.annotation.slice, ast.Name)
        and isinstance(node.value, ast.Name)
        and node.value.id == "LoopContext"
    }


def test_every_loop_step_types_its_context_by_a_protocol_it_declares() -> None:
    exempt = _LOOP_DRIVER | _COMPOSITION_ROOTS
    violations, _ = _step_contexts(_RUNNER_DIR, exempt=exempt, exempt_dirs=_RUNNER_EDGES)
    assert not violations, f"bzh:narrow-seams — each step's ctx is a Protocol its module declares: {violations}"


def test_loop_context_has_a_conformance_sentinel_for_every_step_context() -> None:
    _, contexts = _step_contexts(_RUNNER_DIR, exempt=_LOOP_DRIVER | _COMPOSITION_ROOTS, exempt_dirs=_RUNNER_EDGES)
    missing = sorted(contexts - _conformance_sentinels(_LOOP_DIR / "context.py"))
    assert not missing, f"bzh:narrow-seams — loop/context.py proves LoopContext satisfies each step context: {missing}"


def _plant_tree(tmp_path: Path, files: dict[str, str]) -> Path:
    src = tmp_path / "src" / "winter_fleet"
    for rel, text in files.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(text)
    return src


_TYPE_CHECKING_IMPORT = "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    {}\n"


@pytest.mark.parametrize(
    "statement",
    [
        "from winter_fleet.runner.loop.context import LoopContext",
        "from .context import LoopContext",
        "from winter_fleet.runner.loop import context\nx: context.LoopContext",
        "import winter_fleet.runner.loop.context as c\nx: c.LoopContext",
        _TYPE_CHECKING_IMPORT.format("from winter_fleet.runner.loop.context import LoopContext"),
    ],
)
def test_loop_context_check_catches_every_naming_form(tmp_path: Path, statement: str) -> None:
    src = _plant_tree(tmp_path, {"runner/loop/step.py": statement})
    violations = _naming_sites(src, _LOOP_CONTEXT, exempt=frozenset(), src_root=src)
    assert len(violations) == 1
    assert violations[0].startswith("src/winter_fleet/runner/loop/step.py:")


def test_loop_context_check_admits_the_driver_and_other_context_names(tmp_path: Path) -> None:
    src = _plant_tree(
        tmp_path,
        {
            "runner/loop/tick.py": "from winter_fleet.runner.loop.context import LoopContext",
            "runner/loop/step.py": "from winter_fleet.runner.loop.context import LoopConfig, ResolvedSubscription",
        },
    )
    exempt = frozenset({src / "runner/loop/tick.py"})
    assert _naming_sites(src, _LOOP_CONTEXT, exempt=exempt, src_root=src) == []


_BUNDLE_FORMS = (
    "from winter_fleet.runner.stores import {}",
    _TYPE_CHECKING_IMPORT.format("from winter_fleet.runner.stores import {}"),
    "def build(stores: {}) -> None: ...",
)


@pytest.mark.parametrize("name", sorted(_STORE_BUNDLES))
@pytest.mark.parametrize("form", _BUNDLE_FORMS)
def test_store_bundle_check_catches_a_bundle_outside_the_edges(tmp_path: Path, name: str, form: str) -> None:
    src = _plant_tree(tmp_path, {"runner/leases/service.py": form.format(name)})
    violations = _naming_sites(src / "runner", _STORE_BUNDLES, exempt=frozenset(), src_root=src)
    assert violations == [f"src/winter_fleet/runner/leases/service.py:{len(form.splitlines())} names {name}"]


def test_store_bundle_check_admits_the_edges_and_driver(tmp_path: Path) -> None:
    statement = "from winter_fleet.runner.stores import RunnerStores, RunnerReadStores"
    src = _plant_tree(
        tmp_path,
        dict.fromkeys(("runner/api/route.py", "runner/cli/verb.py", "runner/loop/steps.py"), statement),
    )
    edges = (src / "runner/api", src / "runner/cli")
    exempt = frozenset({src / "runner/loop/steps.py"})
    assert _naming_sites(src / "runner", _STORE_BUNDLES, exempt=exempt, exempt_dirs=edges, src_root=src) == []


@pytest.mark.parametrize(
    "statement",
    [
        "import winter_fleet.runner.composition",
        "from winter_fleet.runner.composition import HostProcess",
        "from winter_fleet.runner import composition",
        "from .. import composition",
    ],
)
def test_loop_composition_check_catches_every_import_form(tmp_path: Path, statement: str) -> None:
    src = _plant_tree(tmp_path, {"runner/loop/step.py": statement})
    violations = _runner_composition_imports(src / "runner/loop", exempt=frozenset(), src_root=src)
    assert violations == [f"src/winter_fleet/runner/loop/step.py:1 imports {_RUNNER_COMPOSITION_MODULE}"]


_STEP_PROTOCOL = "from typing import Protocol\nclass StepContext(Protocol): ...\n"


@pytest.mark.parametrize(
    "body",
    [
        "def step(ctx: LoopContext) -> None: ...",
        "from winter_fleet.runner.lifecycle.spawn import SpawnContext\ndef step(ctx: SpawnContext) -> None: ...",
        "@dataclass\nclass Step:\n    ctx: LoopContext",
        "def step(context: LoopContext) -> None: ...",
        "@dataclass\nclass Step:\n    loop: LoopContext | None",
        "from winter_fleet.runner.loop import other\ndef step(context: other.OtherContext) -> None: ...",
    ],
)
def test_step_context_check_catches_a_foreign_or_bundle_context(tmp_path: Path, body: str) -> None:
    other = (
        "from typing import Protocol\nclass OtherContext(Protocol): ...\ndef other(ctx: OtherContext) -> None: ...\n"
    )
    src = _plant_tree(tmp_path, {"runner/loop/step.py": _STEP_PROTOCOL + body, "runner/loop/other.py": other})
    violations, _ = _step_contexts(src / "runner", exempt=frozenset(), exempt_dirs=(), src_root=src)
    assert len(violations) == 1
    assert violations[0].startswith("src/winter_fleet/runner/loop/step.py:")


def test_step_context_check_admits_a_local_protocol(tmp_path: Path) -> None:
    body = (
        "def step(ctx: StepContext) -> None: ...\n@dataclass\nclass Step:\n    ctx: StepContext\n"
        "def helper(context: StepContext, label: str) -> None: ...\n"
    )
    src = _plant_tree(tmp_path, {"runner/loop/step.py": _STEP_PROTOCOL + body})
    assert _step_contexts(src / "runner", exempt=frozenset(), exempt_dirs=(), src_root=src) == ([], {"StepContext"})


_STEPS_DISPATCH = (
    "from dataclasses import dataclass\n"
    "from winter_fleet.runner.loop.context import LoopContext\n"
    "@dataclass(frozen=True)\nclass Step:\n    ctx: LoopContext\n"
)


def test_steps_dispatch_is_the_only_loop_context_use_steps_py_may_hold(tmp_path: Path) -> None:
    src = _plant_tree(tmp_path, {"runner/loop/steps.py": _STEPS_DISPATCH})
    steps = frozenset({src / "runner/loop/steps.py"})
    assert _naming_sites(src, _LOOP_CONTEXT, exempt=frozenset(), src_root=src, dispatch=steps) == []
    assert _step_contexts(src / "runner", exempt=frozenset(), exempt_dirs=(), src_root=src, dispatch=steps) == (
        [],
        set(),
    )


@pytest.mark.parametrize(
    "phase",
    [
        "def helper(ctx: LoopContext) -> None: ...",
        "class Fill(Step):\n    def run(self) -> None:\n        scratch: LoopContext = self.ctx",
        "def helper(context: LoopContext) -> None: ...",
    ],
)
def test_steps_py_phase_naming_loop_context_is_caught(tmp_path: Path, phase: str) -> None:
    src = _plant_tree(tmp_path, {"runner/loop/steps.py": _STEPS_DISPATCH + phase + "\n"})
    steps = frozenset({src / "runner/loop/steps.py"})
    named = _naming_sites(src, _LOOP_CONTEXT, exempt=frozenset(), src_root=src, dispatch=steps)
    assert len(named) == 1
    assert named[0].startswith("src/winter_fleet/runner/loop/steps.py:")
    if phase.startswith("def"):
        violations, _ = _step_contexts(src / "runner", exempt=frozenset(), exempt_dirs=(), src_root=src, dispatch=steps)
        assert len(violations) == 1


def test_conformance_check_catches_a_step_context_without_a_sentinel(tmp_path: Path) -> None:
    sentinel = "_{}_conforms: type[{}] = LoopContext\n"
    context = _TYPE_CHECKING_IMPORT.format(sentinel.format("other", "OtherContext"))
    src = _plant_tree(
        tmp_path,
        {"runner/loop/step.py": _STEP_PROTOCOL + "def step(ctx: StepContext) -> None: ...\n"},
    )
    _, contexts = _step_contexts(src / "runner", exempt=frozenset(), exempt_dirs=(), src_root=src)
    (src / "runner/loop/context.py").write_text(context)
    assert contexts - _conformance_sentinels(src / "runner/loop/context.py") == {"StepContext"}
    (src / "runner/loop/context.py").write_text(context + "    " + sentinel.format("step", "StepContext"))
    assert contexts - _conformance_sentinels(src / "runner/loop/context.py") == set()


_DOMAIN_CORE_FRAMEWORKS = ("fastapi", "starlette", "sqlalchemy", "click", "httpx2", "dishka")
_DOMAIN_CORE_STDLIB_DRIVERS = ("os", "shutil", "subprocess", "tempfile")
_DOMAIN_CORE_FORBIDDEN = (*_DOMAIN_CORE_FRAMEWORKS, *_DOMAIN_CORE_STDLIB_DRIVERS)

#: The harness binding nodes: adapters, held to the framework imports only; a binding without a layer row fails the gate.
_HARNESS_BINDING_NODES = tuple(f"harness/{package}" for package in _ADAPTER_PACKAGES)

#: Runner module -> the stdlib driver packages admitted for it, each a reasoned exception; an entry that
#: admits a package its module no longer imports is stale and fails the gate.
_DOMAIN_CORE_DRIVER_EXCEPTIONS: dict[Path, tuple[str, ...]] = {
    # The one reader of the daemon's own environment — the single owner ``bzh:worker-env-allowlist`` requires.
    _RUNNER_DIR / "process" / "child_env.py": ("os",),
    # The one home of ``os.killpg``, which its TERM, grace, KILL sequence signals through.
    _RUNNER_DIR / "process" / "groups.py": ("os",),
    # The canary builds paths in its own throwaway scratch workdir.
    _RUNNER_DIR / "selftest" / "checks.py": ("os",),
}


def _is_binding_module(path: Path, runner_dir: Path) -> bool:
    rel = path.relative_to(runner_dir).as_posix()
    return any(rel.startswith(f"{node}/") for node in _HARNESS_BINDING_NODES)


def _imports_package(modules: Iterable[str], package: str) -> bool:
    return any(module == package or module.startswith(f"{package}.") for module in modules)


def _driver_import_violations(
    runner_dir: Path, files: Iterable[Path], exceptions: Mapping[Path, tuple[str, ...]]
) -> list[str]:
    """Runner domain-core modules importing a framework, or a stdlib driver nothing admits them to; plus
    every exception entry admitting a package its module does not import. Paths read relative to ``runner_dir``."""
    violations: list[str] = []
    for path in files:
        forbidden = _DOMAIN_CORE_FRAMEWORKS if _is_binding_module(path, runner_dir) else _DOMAIN_CORE_FORBIDDEN
        admitted = exceptions.get(path, ())
        modules = _imported_modules(path)
        violations += [
            f"{path.relative_to(runner_dir)} imports {package}"
            for package in forbidden
            if package not in admitted and _imports_package(modules, package)
        ]
    for path, admitted in sorted(exceptions.items()):
        modules = _imported_modules(path) if path.exists() else set[str]()
        violations += [
            f"{path.relative_to(runner_dir)} is exempt for {package} but does not import it"
            for package in admitted
            if not _imports_package(modules, package)
        ]
    return violations


def test_domain_core_imports_no_framework_or_driver() -> None:
    """``hub/domain/`` and every runner domain-core module are framework- and driver-free (``bzh:domain-core``):
    no web framework, database driver, CLI, or HTTP-client import, and no ``os``, ``shutil``, ``subprocess``, or
    ``tempfile`` — bar the harness binding nodes (adapters, held to the frameworks only) and the reasoned
    per-module exceptions."""
    violations = _violations(_HUB_DIR / "domain", _DOMAIN_CORE_FORBIDDEN) + _driver_import_violations(
        _RUNNER_DIR, _runner_domain_core_files(_RUNNER_DIR, _RUNNER_PACKAGE_LAYERS), _DOMAIN_CORE_DRIVER_EXCEPTIONS
    )
    assert not violations, f"Q — a domain core must import no framework or driver: {violations}"


def test_domain_core_driver_gate_flags_a_driver_and_honours_its_exemptions(tmp_path: Path) -> None:
    runner = _plant_runner(
        tmp_path,
        {
            "leases/launch.py": "import subprocess\n",
            "leases/paths.py": "import os\nimport shutil\n",
            "leases/clean.py": "import posixpath\n",
            "harness/claude_code/adapter.py": "import subprocess\nimport os\n",
            "harness/claude_code/http.py": "import httpx2\n",
            "harness/wiring.py": "import tempfile\n",
            "harness/claude_code/container.py": "from dishka import Provider\n",
            "leases/container.py": "import dishka\n",
        },
    )
    files = _runner_domain_core_files(runner, _PLANTED_RUNNER_LAYERS)
    flagged = _driver_import_violations(runner, files, {})
    assert "leases/launch.py imports subprocess" in flagged
    assert "harness/wiring.py imports tempfile" in flagged
    assert "harness/claude_code/http.py imports httpx2" in flagged
    assert "harness/claude_code/container.py imports dishka" in flagged
    assert "leases/container.py imports dishka" in flagged
    assert not [v for v in flagged if v.startswith(("harness/claude_code/adapter.py", "leases/clean.py"))]
    admitted = _driver_import_violations(runner, files, {runner / "leases" / "paths.py": ("os",)})
    assert "leases/paths.py imports shutil" in admitted
    assert "leases/paths.py imports os" not in admitted


def test_the_hub_domain_core_gate_bans_the_container_framework(tmp_path: Path) -> None:
    planted = tmp_path / "hub" / "domain" / "findings" / "service.py"
    planted.parent.mkdir(parents=True)
    planted.write_text(
        "from dishka import FromDishka\nfrom winter_fleet.foundation.registry.interface import Registry\n"
    )
    modules = _imported_modules(planted)
    assert [package for package in _DOMAIN_CORE_FORBIDDEN if _imports_package(modules, package)] == ["dishka"]


def test_domain_core_driver_gate_fails_a_stale_exemption(tmp_path: Path) -> None:
    runner = _plant_runner(tmp_path, {"leases/clean.py": "import posixpath\n"})
    clean = runner / "leases" / "clean.py"
    assert _driver_import_violations(runner, [clean], {clean: ("os",)}) == [
        "leases/clean.py is exempt for os but does not import it"
    ]


_HUB_DOMAIN_DIR = _HUB_DIR / "domain"

#: Each hub domain package -> the packages it may import besides itself and ``kernel`` (``bzh:domain-package-layers``).
_DOMAIN_PACKAGE_LAYERS: dict[str, frozenset[str]] = {
    "kernel": frozenset(),
    "leases": frozenset(),
    "artifact": frozenset(),
    "config": frozenset(),
    "projects": frozenset({"config"}),
    "urgency": frozenset({"config", "projects"}),
    "graph": frozenset({"artifact"}),
    "runners": frozenset(),
    "accountability": frozenset({"projects"}),
    "chunk": frozenset({"accountability", "graph", "runners", "artifact", "projects", "urgency"}),
    "actions": frozenset({"chunk", "graph", "artifact", "config", "projects"}),
    "delivery": frozenset({"actions", "chunk", "graph", "artifact", "config", "projects"}),
    "execution": frozenset({"accountability", "chunk", "graph", "runners", "artifact", "projects"}),
    "operations": frozenset({"accountability", "execution", "chunk", "graph", "runners", "urgency"}),
    "work_items": frozenset({"accountability", "operations", "chunk", "graph", "projects", "sweeps", "urgency"}),
    "garden": frozenset({"work_items", "chunk", "graph", "config", "projects", "urgency"}),
    "cadence": frozenset(
        {"garden", "work_items", "operations", "chunk", "graph", "config", "projects", "sweeps", "urgency"}
    ),
    "config_apply": frozenset({"cadence", "garden", "graph", "config", "projects", "urgency"}),
    "sentinels": frozenset({"cadence", "graph"}),
    "observability": frozenset({"chunk", "graph", "runners"}),
    "tenancy": frozenset({"graph", "config", "projects", "observability", "urgency"}),
    "sweeps": frozenset(),
}
_DOMAIN_SHARED_KERNEL = "kernel"


#: The hub's edge modules beside its domain: config reads and parses, delivery executes.
_HUB_DOMAIN_EDGES = ("config", "delivery")


def _hub_domain_tree(domain_dir: Path, layers: Mapping[str, frozenset[str]]) -> _LayeredTree:
    """The hub domain as a layered tree: ``kernel`` is its shared node, its edge modules are refused."""
    umbrella = ("winter_fleet", "hub", "domain")
    refused = tuple((*umbrella[:-1], edge) for edge in _HUB_DOMAIN_EDGES)
    return _LayeredTree(domain_dir, umbrella, layers, shared=_DOMAIN_SHARED_KERNEL, refused=refused)


def _import_statements(path: Path, src_root: Path) -> Iterator[tuple[int, list[list[str]]]]:
    """Each import statement in ``path``, wherever it sits (function bodies and ``TYPE_CHECKING``
    blocks included), as its line and the dotted segments of every name it binds — a relative import
    resolved against the module's own package under ``src_root``."""
    package = list(path.relative_to(src_root).with_suffix("").parts)[:-1]
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        if isinstance(node, ast.Import):
            yield node.lineno, [alias.name.split(".") for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - (node.level - 1)] if node.level else []
            base = [*base, *(node.module.split(".") if node.module else [])]
            yield node.lineno, [[*base, alias.name] for alias in node.names]


@dataclass(frozen=True)
class _LayeredTree:
    """One layered tree under ``bzh:domain-package-layers``: its ``layers`` table, the ``shared`` node every node
    may import, the ``refused`` edge modules, the ``subnodes`` that are nodes of their own, and the ``exempt``
    top-level names that are edges."""

    root: Path
    umbrella: tuple[str, ...]
    layers: Mapping[str, frozenset[str]]
    shared: str | None = None
    refused: tuple[tuple[str, ...], ...] = ()
    subnodes: frozenset[str] = frozenset()
    exempt: frozenset[str] = frozenset()

    @property
    def src_root(self) -> Path:
        return self.root.parents[len(self.umbrella) - 1]


def _layer_node(tree: _LayeredTree, segments: Iterable[str]) -> str | None:
    """The node a dotted path under the tree's root (given as its segments) belongs to: a subnode, else its
    first segment; ``None`` for the bare root package."""
    parts = list(segments)
    if not parts:
        return None
    if len(parts) > 1 and f"{parts[0]}/{parts[1]}" in tree.subnodes:
        return f"{parts[0]}/{parts[1]}"
    return parts[0]


def _layer_module_node(tree: _LayeredTree, path: Path) -> str | None:
    rel = path.relative_to(tree.root).with_suffix("").parts
    return _layer_node(tree, rel[:-1] if rel[-1] == "__init__" else rel)


def _layer_statements(tree: _LayeredTree) -> Iterator[tuple[Path, int, str | None, list[list[str]]]]:
    """Each import statement of a declared node's module as ``(path, lineno, own node, bound names' segments)``."""
    for path in _production_files(tree.root):
        own = _layer_module_node(tree, path)
        if own is not None and own not in tree.layers:
            continue
        for lineno, named in _import_statements(path, tree.src_root):
            yield path, lineno, own, named


def _layer_targets(tree: _LayeredTree, named: Iterable[list[str]]) -> list[tuple[list[str], str | None]]:
    """The ``(module, target node)`` of each name that lies under the tree's root."""
    depth = len(tree.umbrella)
    return [(module, _layer_node(tree, module[depth:])) for module in named if tuple(module[:depth]) == tree.umbrella]


def _layer_crossings(tree: _LayeredTree) -> list[str]:
    """Every import, wherever it sits, that a node's row does not allow: the shared node, a node in its row and its
    own node pass; a refused edge module, a module that is no node, or the bare root package fails."""
    violations: list[str] = []
    for path, lineno, own, named in _layer_statements(tree):
        rel = path.relative_to(tree.root)
        allowed = {
            node for node in (own, tree.shared, *(tree.layers[own] if own is not None else ())) if node is not None
        }
        refused = next((m for m in named for edge in tree.refused if tuple(m[: len(edge)]) == edge), None)
        if refused is not None:
            violations.append(f"{rel}:{lineno} imports the edge {'.'.join(refused)}")
            continue
        crossing = next(((m, t) for m, t in _layer_targets(tree, named) if t not in allowed), None)
        if crossing is not None:
            module, target = crossing
            violations.append(
                f"{rel}:{lineno} ({own or 'the root package'}) imports {'.'.join(module)}"
                f" ({target or 'the bare package'})"
            )
    return violations


def _unused_layer_edges(tree: _LayeredTree) -> list[str]:
    """Every declared edge no import walks: slack a sideways or upward import could later pass along unreviewed."""
    used = {
        (own, target)
        for _, _, own, named in _layer_statements(tree)
        for _, target in _layer_targets(tree, named)
        if target is not None and target != own
    }
    return sorted(f"{own} -> {dep}" for own, deps in tree.layers.items() for dep in deps if (own, dep) not in used)


def _undeclared_layer_nodes(tree: _LayeredTree) -> list[str]:
    """Every package outside the exempt edges, and every top-level module outside them, that maps to no node —
    a new package or module enters the graph."""
    undeclared: list[str] = []
    for directory in sorted({path.parent for path in _production_files(tree.root)}):
        rel = directory.relative_to(tree.root).parts
        if rel and rel[0] not in tree.exempt and _layer_node(tree, rel) not in tree.layers:
            undeclared.append("/".join(rel))
    for module in sorted(tree.root.glob("*.py")):
        if module.stem not in {"__init__", *tree.exempt} and module.stem not in tree.layers:
            undeclared.append(module.name)
    return undeclared


def _layer_cycle(layers: Mapping[str, frozenset[str]], kernel: str | None = _DOMAIN_SHARED_KERNEL) -> list[str]:
    """A cycle through the declared edges plus every package's implicit edge to the shared ``kernel``, if
    any, as the packages along it — empty when the layers are acyclic."""
    edges = {
        pkg: set(deps) | ({kernel} if kernel is not None and pkg != kernel else set[str]())
        for pkg, deps in layers.items()
    }
    state: dict[str, int] = {}
    stack: list[str] = []

    def visit(pkg: str) -> list[str]:
        state[pkg] = 1
        stack.append(pkg)
        for dep in sorted(edges.get(pkg, ())):
            if state.get(dep) == 1:
                return [*stack[stack.index(dep) :], dep]
            if dep not in state and (found := visit(dep)):
                return found
        stack.pop()
        state[pkg] = 2
        return []

    for pkg in sorted(edges):
        if pkg not in state and (found := visit(pkg)):
            return found
    return []


def test_hub_domain_packages_import_only_what_their_layer_allows() -> None:
    tree = _hub_domain_tree(_HUB_DOMAIN_DIR, _DOMAIN_PACKAGE_LAYERS)
    violations = [*_layer_crossings(tree), *_undeclared_layer_nodes(tree)]
    assert not violations, f"a hub domain package may import only its own layer's dependencies: {violations}"


def test_every_hub_domain_layer_edge_is_one_the_code_uses() -> None:
    unused = _unused_layer_edges(_hub_domain_tree(_HUB_DOMAIN_DIR, _DOMAIN_PACKAGE_LAYERS))
    assert not unused, f"a hub domain layer row may allow only edges today's code walks; drop: {unused}"


def _domain_init_reexports(domain_dir: Path) -> list[str]:
    """Every package ``__init__.py`` under ``domain_dir`` holding anything beyond a docstring and the
    ``from __future__ import annotations`` line — a package re-exports nothing, so each name has
    one import path."""
    offenders: list[str] = []
    for init in sorted(domain_dir.rglob("__init__.py")):
        body = ast.parse(init.read_text()).body
        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
            body = body[1:]
        rest = [node for node in body if not (isinstance(node, ast.ImportFrom) and node.module == "__future__")]
        if rest:
            offenders.append(str(init.relative_to(domain_dir)))
    return offenders


@pytest.mark.skipif(
    "MUTANT_UNDER_TEST" in os.environ,
    reason="sweeps package inits, which mutmut rewrites to import its generated trampoline names",
)
def test_hub_domain_package_inits_re_export_nothing() -> None:
    assert _domain_init_reexports(_HUB_DOMAIN_DIR) == []


@pytest.mark.skipif(
    "MUTANT_UNDER_TEST" in os.environ,
    reason="sweeps package inits, which mutmut rewrites to import its generated trampoline names",
)
def test_runner_node_package_inits_re_export_nothing() -> None:
    nodes = [node for node in _RUNNER_PACKAGE_LAYERS if "/" not in node and (_RUNNER_DIR / node).is_dir()]
    assert [f"{node}/{init}" for node in nodes for init in _domain_init_reexports(_RUNNER_DIR / node)] == []


def test_a_domain_init_that_imports_a_name_is_flagged(tmp_path: Path) -> None:
    (tmp_path / "chunk").mkdir()
    (tmp_path / "chunk" / "__init__.py").write_text('"""Chunk."""\n\nfrom __future__ import annotations\n')
    (tmp_path / "garden").mkdir()
    (tmp_path / "garden" / "__init__.py").write_text('"""Garden."""\n\nfrom .model import Finding\n')
    assert _domain_init_reexports(tmp_path) == ["garden/__init__.py"]


def _module_bindings(tree: ast.Module) -> tuple[set[str], set[str]]:
    """The names a module binds at its top level — including inside a top-level ``if``, ``try``, or
    ``with`` — split into the ones it defines and the ones it only imports. A module-level ``Alias = Imported`` or
    ``type Alias = Imported`` whose value is a bare name the same module imports only imports ``Alias``: it is a
    second spelling of the imported name, not a definition."""
    defined: set[str] = set()
    imported: set[str] = set()
    aliases: list[tuple[set[str], str]] = []

    def walk(body: list[ast.stmt]) -> None:
        for node in body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                defined.add(node.name)
            elif isinstance(node, ast.Assign):
                targets = {n.id for target in node.targets for n in ast.walk(target) if isinstance(n, ast.Name)}
                if isinstance(node.value, ast.Name):
                    aliases.append((targets, node.value.id))
                else:
                    defined.update(targets)
            elif isinstance(node, ast.AnnAssign | ast.AugAssign) and isinstance(node.target, ast.Name):
                defined.add(node.target.id)
            elif isinstance(node, ast.TypeAlias):
                if isinstance(node.value, ast.Name):
                    aliases.append(({node.name.id}, node.value.id))
                else:
                    defined.add(node.name.id)
            elif isinstance(node, ast.Import):
                imported.update((alias.asname or alias.name).split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.update(alias.asname or alias.name for alias in node.names)
            elif isinstance(node, ast.If | ast.Try | ast.With):
                walk(node.body)
                walk(getattr(node, "orelse", []))
                walk(getattr(node, "finalbody", []))
                for handler in getattr(node, "handlers", []):
                    walk(handler.body)

    walk(tree.body)
    for targets, value in aliases:
        if value in imported:
            imported.update(targets)
        else:
            defined.update(targets)
    return defined, imported - defined


def _layer_second_spellings(tree: _LayeredTree, importer_roots: Iterable[Path]) -> list[str]:
    """Every ``from <module> import <name>`` under ``importer_roots`` whose ``<module>`` sits under the tree's
    root and only imports ``<name>`` rather than defining it — a second import path for a name defined
    elsewhere. Relative imports resolve against the importer's package when it sits under the source root."""
    src_root = tree.src_root
    umbrella = list(tree.umbrella)
    bindings: dict[tuple[str, ...], set[str] | None] = {}

    def only_imported(module: tuple[str, ...]) -> set[str] | None:
        if module not in bindings:
            base = src_root.joinpath(*module)
            path = base.with_suffix(".py") if base.with_suffix(".py").is_file() else base / "__init__.py"
            bindings[module] = _module_bindings(ast.parse(path.read_text()))[1] if path.is_file() else None
        return bindings[module]

    violations: list[str] = []
    for root in importer_roots:
        for path in _production_files(root):
            package = (
                list(path.relative_to(src_root).with_suffix("").parts)[:-1] if path.is_relative_to(src_root) else None
            )
            for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
                if not isinstance(node, ast.ImportFrom):
                    continue
                if node.level:
                    if package is None:
                        continue
                    module = [*package[: len(package) - (node.level - 1)], *(node.module or "").split(".")]
                else:
                    module = (node.module or "").split(".")
                module = [part for part in module if part]
                if module[: len(umbrella)] != umbrella:
                    continue
                reexported = only_imported(tuple(module)) or set()
                violations.extend(
                    f"{path.relative_to(root.parent)}:{node.lineno} imports {alias.name} from {'.'.join(module)}"
                    for alias in node.names
                    if alias.name in reexported
                )
    return violations


_DECLARED_HUB_DOMAIN_REEXPORTS: dict[str, frozenset[str]] = {
    # The hub's kernel names the shared unit errors so a hub caller catches them through its own transaction port.
    "winter_fleet.hub.domain.kernel.transactions": frozenset({"GraduationError", "TransactionMisuse"}),
}


def test_each_hub_domain_name_has_one_import_path() -> None:
    tree = _hub_domain_tree(_HUB_DOMAIN_DIR, _DOMAIN_PACKAGE_LAYERS)
    declared = {
        f"imports {name} from {module}" for module, names in _DECLARED_HUB_DOMAIN_REEXPORTS.items() for name in names
    }
    violations = [
        v for v in _layer_second_spellings(tree, (_SRC_DIR, _TESTS_DIR)) if v.split(" ", 1)[1] not in declared
    ]
    assert not violations, f"import a hub domain name from the module that defines it: {violations}"


def _plant_second_spelling(tmp_path: Path, rel: str, text: str) -> list[str]:
    """A two-package hub domain — ``src/winter_fleet/hub/domain/operations/queue.py`` imports ``ChunkNotFound`` from
    ``src/winter_fleet/hub/domain/chunk/errors.py``, which defines it — with ``text`` written at ``rel`` under ``tmp_path``."""
    src = tmp_path / "src"
    domain = src / "winter_fleet" / "hub" / "domain"
    for path, body in {
        domain / "__init__.py": "",
        domain / "chunk" / "__init__.py": "",
        domain / "chunk" / "errors.py": "class ChunkNotFound(Exception):\n    pass\n",
        domain / "operations" / "__init__.py": "",
        domain / "operations" / "queue.py": (
            "from typing import TYPE_CHECKING\n"
            "from winter_fleet.hub.domain.chunk.errors import ChunkNotFound\n"
            "from winter_fleet.hub.domain.chunk import errors as chunk_errors\n"
            "if TYPE_CHECKING:\n    from winter_fleet.hub.domain.chunk.errors import ChunkNotFound as Missing\n"
            "from winter_fleet.foundation.ids import Id\nId = Id\n"
            "RenamedAssign = Id\ntype RenamedTypeAlias = Id\nComputed = Id | None\n"
            "class GroupService:\n    pass\n"
        ),
        tmp_path / rel: text,
    }.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    tree = _hub_domain_tree(domain, {"chunk": frozenset(), "operations": frozenset({"chunk"})})
    return _layer_second_spellings(tree, (src / "winter_fleet", tmp_path / "tests"))


@pytest.mark.parametrize(
    ("rel", "text", "caught"),
    [
        ("tests/test_queue.py", "from winter_fleet.hub.domain.operations.queue import ChunkNotFound\n", True),
        ("tests/test_queue.py", "from winter_fleet.hub.domain.operations.queue import chunk_errors\n", True),
        ("tests/test_queue.py", "from winter_fleet.hub.domain.operations.queue import Missing\n", True),
        (
            "tests/test_queue.py",
            "def f():\n    from winter_fleet.hub.domain.operations.queue import ChunkNotFound\n",
            True,
        ),
        ("src/winter_fleet/hub/domain/operations/run.py", "from .queue import ChunkNotFound\n", True),
        ("src/winter_fleet/hub/api/chunks.py", "from ..domain.operations.queue import ChunkNotFound\n", True),
        ("tests/test_queue.py", "from winter_fleet.hub.domain.chunk.errors import ChunkNotFound\n", False),
        ("tests/test_queue.py", "from winter_fleet.hub.domain.operations.queue import GroupService\n", False),
        ("tests/test_queue.py", "from winter_fleet.hub.domain.operations.queue import Id\n", True),
        ("tests/test_queue.py", "from winter_fleet.hub.domain.operations.queue import RenamedAssign\n", True),
        ("tests/test_queue.py", "from winter_fleet.hub.domain.operations.queue import RenamedTypeAlias\n", True),
        ("tests/test_queue.py", "from winter_fleet.hub.domain.operations.queue import Computed\n", False),
        ("tests/test_queue.py", "from winter_fleet.hub.domain.operations import queue\n", False),
        ("src/winter_fleet/hub/domain/operations/run.py", "from ..chunk.errors import ChunkNotFound\n", False),
        ("tests/test_queue.py", "from winter_fleet.foundation.ids import Id\n", False),
    ],
)
def test_domain_second_spelling_check_flags_an_import_through_an_importer(
    tmp_path: Path, rel: str, text: str, caught: bool
) -> None:
    violations = _plant_second_spelling(tmp_path, rel, text)
    assert len(violations) == (1 if caught else 0), violations


def test_hub_domain_package_layers_are_acyclic() -> None:
    assert _layer_cycle(_DOMAIN_PACKAGE_LAYERS) == []
    assert all(dep in _DOMAIN_PACKAGE_LAYERS for deps in _DOMAIN_PACKAGE_LAYERS.values() for dep in deps)
    packages = {p.name for p in _HUB_DOMAIN_DIR.iterdir() if p.is_dir() and (p / "__init__.py").exists()}
    assert packages == set(_DOMAIN_PACKAGE_LAYERS)


def _plant_domain(tmp_path: Path, files: dict[str, str]) -> list[str]:
    """A three-package hub domain — ``chunk`` may import neither ``garden`` nor anything but ``kernel`` —
    with ``files`` laid over it."""
    domain = tmp_path / "winter_fleet" / "hub" / "domain"
    for rel, text in {
        "../../__init__.py": "",
        "../__init__.py": "",
        "__init__.py": "",
        "chunk/__init__.py": "",
        "chunk/model.py": "X = 1\n",
        "garden/__init__.py": "",
        "garden/run.py": "Y = 1\n",
        "kernel/__init__.py": "",
        "kernel/unset.py": "UNSET = 1\n",
        "config/__init__.py": "",
        "config/legacy_keys.py": "Z = 1\n",
        **files,
    }.items():
        (domain / rel).parent.mkdir(parents=True, exist_ok=True)
        (domain / rel).write_text(text)
    layers = {
        "kernel": frozenset[str](),
        "chunk": frozenset[str](),
        "config": frozenset[str](),
        "garden": frozenset({"chunk", "config"}),
    }
    tree = _hub_domain_tree(domain, layers)
    return [*_layer_crossings(tree), *_undeclared_layer_nodes(tree)]


@pytest.mark.parametrize(
    ("rel", "text", "caught"),
    [
        ("chunk/ports.py", "from winter_fleet.hub.domain.garden.run import Y", True),
        ("chunk/ports.py", "import winter_fleet.hub.domain.garden.run", True),
        ("chunk/ports.py", "from winter_fleet.hub.domain import garden", True),
        ("chunk/ports.py", "from winter_fleet.hub.domain.garden import run", True),
        ("chunk/ports.py", "def f():\n    from winter_fleet.hub.domain.garden.run import Y", True),
        (
            "chunk/ports.py",
            "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from winter_fleet.hub.domain.garden.run import Y",
            True,
        ),
        ("chunk/ports.py", "from ..garden.run import Y", True),
        ("chunk/ports.py", "from .. import garden", True),
        ("chunk/ports.py", "import winter_fleet.hub.domain", True),
        ("__init__.py", "from winter_fleet.hub.domain.chunk.model import X", True),
        ("stray.py", "", True),
        ("mystery/__init__.py", "", True),
        ("newpkg/mod.py", "from winter_fleet.hub.domain.chunk.model import X", True),
        ("chunk/ports.py", "from winter_fleet.hub.domain.chunk.model import X", False),
        ("chunk/ports.py", "from .model import X", False),
        ("chunk/ports.py", "from winter_fleet.hub.domain.kernel.unset import UNSET", False),
        ("chunk/ports.py", "from winter_fleet.hub.domain import kernel", False),
        ("garden/ports.py", "def f():\n    from winter_fleet.hub.domain.chunk.model import X", False),
        ("chunk/ports.py", "import winter_fleet.hub.config", True),
        ("chunk/ports.py", "from winter_fleet.hub.delivery.hub_node import HubNodeRouter", True),
        ("chunk/ports.py", "from ...config import X", True),
        ("chunk/ports.py", "from winter_fleet.hub import config", True),
        ("garden/ports.py", "from winter_fleet.hub.domain.config.legacy_keys import Z", False),
    ],
)
def test_domain_layer_check_counts_every_import_form(tmp_path: Path, rel: str, text: str, caught: bool) -> None:
    violations = _plant_domain(tmp_path, {rel: f"{text}\n"})
    assert len(violations) == (1 if caught else 0), violations


@pytest.mark.parametrize(
    "layers",
    [
        {"kernel": frozenset[str](), "chunk": frozenset({"garden"}), "garden": frozenset({"chunk"})},
        {"kernel": frozenset({"chunk"}), "chunk": frozenset[str]()},
    ],
)
def test_domain_layer_cycle_check_catches_a_cycle(layers: dict[str, frozenset[str]]) -> None:
    cycle = _layer_cycle(layers)
    assert cycle
    assert cycle[0] == cycle[-1]


# ``bzh:hub-action-purity`` — every module under ``hub/delivery/actions/`` imports only what this allowlist names.
_HUB_ACTIONS_DIR = _HUB_DIR / "delivery" / "actions"
_ACTION_STDLIB = frozenset(
    {
        "__future__",
        "abc",
        "asyncio",
        "base64",
        "collections",
        "collections.abc",
        "contextlib",
        "dataclasses",
        "datetime",
        "difflib",
        "enum",
        "functools",
        "shlex",
        "hashlib",
        "itertools",
        "json",
        "math",
        "re",
        "textwrap",
        "types",
        "typing",
        "urllib.parse",
    }
)
_ACTION_FOUNDATION = frozenset(
    f"winter_fleet.foundation.{name}"
    for name in (
        "roles",
        "escalation_causes",
        "findings",
        "flow_outcomes",
        "garden_proposals",
        "landing_policy",
        "repository_history",
        "repo_ref",
    )
)
_ACTION_BLIZZARD = frozenset(
    {
        "winter_fleet.hub.domain.actions",
        "winter_fleet.hub.domain.graph.actions",
        "winter_fleet.hub.domain.artifact.model",
        "winter_fleet.hub.domain.chunk.pr_markers",
        "winter_fleet.hub.domain.kernel.garden_delivery_fault",
        "winter_fleet.hub.domain.kernel.forge_refusals",
        "winter_fleet.hub.domain.config.repositories",
        "winter_fleet.hub.domain.config.capabilities",
        "winter_fleet.hub.domain.config.landing_policies",
        "winter_fleet.hub.forge.landing",
        "winter_fleet.hub.delivery.actions",
    }
)
#: ``asyncio`` is admitted whole, so the attributes reaching a process or a connection are refused by name.
_ACTION_REFUSED_ASYNCIO = frozenset(
    {
        "subprocess",
        "create_subprocess_exec",
        "create_subprocess_shell",
        "open_connection",
        "open_unix_connection",
        "start_server",
    }
)
#: What no blizzard module an action reaches may import: the modules that reach a process or the network.
_ACTION_TRANSITIVE_REFUSED = (
    "subprocess",
    "socket",
    "ssl",
    "urllib.request",
    "http.client",
    "multiprocessing",
    "ctypes",
)


def _action_imports(path: Path, src_root: Path) -> Iterator[tuple[int, str, str | None]]:
    """Each import in ``path`` as its line, the module it names — a relative one resolved against ``path``'s own
    package under ``src_root`` — and, for a ``from`` import, the name it takes from that module."""
    package = list(path.relative_to(src_root).with_suffix("").parts)[:-1]
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name, None
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - (node.level - 1)] if node.level else []
            module = ".".join([*base, *(node.module.split(".") if node.module else [])])
            for alias in node.names:
                yield node.lineno, module, alias.name


def _within(module: str, prefixes: Iterable[str]) -> bool:
    return any(module == prefix or module.startswith(f"{prefix}.") for prefix in prefixes)


def _action_import_admitted(module: str, name: str | None) -> bool:
    """A plain import of an allowlisted module, or a name taken from one — or a submodule taken from a package
    whose submodule is allowlisted (``from winter_fleet.foundation import roles``)."""
    # Test-fenced crash points are the sole admitted process-affecting hook, not the crash module's other API.
    if module == "winter_fleet.foundation.crash" and name == "crashpoint":
        return True
    candidates = [module] if name is None else [module, f"{module}.{name}"]
    for candidate in candidates:
        if candidate in _ACTION_STDLIB or candidate in _ACTION_FOUNDATION or _within(candidate, _ACTION_BLIZZARD):
            return candidate != "asyncio" or name not in _ACTION_REFUSED_ASYNCIO
    return False


def _module_path(module: str, src_root: Path) -> Path | None:
    """The source file a dotted blizzard module loads from under ``src_root``, if it is blizzard's own."""
    base = src_root.joinpath(*module.split("."))
    for candidate in (base.with_suffix(".py"), base / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def _os_misuses(path: Path, src_root: Path) -> list[str]:
    """Every use of ``os`` in ``path`` but ``os.urandom``."""
    tree = ast.parse(path.read_text(), filename=str(path))
    found = [
        f"{path.relative_to(src_root)}:{line} takes os.{name}"
        for line, module, name in _action_imports(path, src_root)
        if module == "os" and name is not None and name != "urandom"
    ]
    found += [
        f"{path.relative_to(src_root)}:{node.lineno} reaches os.{node.attr}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "os"
        and node.attr != "urandom"
    ]
    return found


def _reached_violations(
    reached: list[str],
    module_root: Path,
    refused: tuple[str, ...],
    *,
    os_misuse: bool,
    process_calls: bool = False,
    crash_hook: bool = False,
) -> list[str]:
    """Walk every blizzard module ``reached`` names — and each it imports in turn, through its parent packages — under
    ``module_root``, naming each import of a ``refused`` module, and, with ``os_misuse``, any use of ``os`` but
    ``os.urandom``, and with ``process_calls``, any ``asyncio`` process call."""
    violations: list[str] = []
    seen: set[Path] = set()
    while reached:
        module = reached.pop()
        # A package's own `__init__` loads before any of its modules does.
        parts = module.split(".")
        for depth in range(1, len(parts) + 1):
            path = _module_path(".".join(parts[:depth]), module_root)
            if path is None or path in seen:
                continue
            seen.add(path)
            for line, imported, name in _action_imports(path, module_root):
                if (
                    crash_hook
                    and path.relative_to(module_root).as_posix()
                    in {
                        "winter_fleet/hub/delivery/actions/landing/park.py",
                        "winter_fleet/hub/delivery/actions/landing/fast_forward.py",
                    }
                    and imported == "winter_fleet.foundation.crash"
                    and name == "crashpoint"
                ):
                    continue
                if _within(imported, refused) or (name is not None and _within(f"{imported}.{name}", refused)):
                    violations.append(
                        f"{path.relative_to(module_root)}:{line} imports {imported}, reached by an action"
                    )
                elif imported.startswith("winter_fleet."):
                    reached += [imported, f"{imported}.{name}"] if name is not None else [imported]
            if os_misuse:
                violations += _os_misuses(path, module_root)
            if process_calls:
                violations += _asyncio_process_calls(path, module_root)
    return violations


def _hub_action_purity_violations(actions_dir: Path, src_root: Path, module_root: Path | None = None) -> list[str]:
    """``bzh:hub-action-purity``'s import gate over ``actions_dir``: every import on the allowlist, no refused
    ``asyncio`` attribute, and no blizzard module the actions reach — directly or through another — importing a
    module that reaches a process or the network, or using any of ``os`` but ``os.urandom``. The blizzard modules
    resolve under ``module_root``, ``src_root`` unless the actions live outside it."""
    violations: list[str] = []
    reached: list[str] = []
    for path in _production_files(actions_dir):
        rel = path.relative_to(src_root)
        for line, module, name in _action_imports(path, src_root):
            crash_allowed = rel.as_posix() in {
                "winter_fleet/hub/delivery/actions/landing/park.py",
                "winter_fleet/hub/delivery/actions/landing/fast_forward.py",
            }
            if not _action_import_admitted(module, name) or (
                module == "winter_fleet.foundation.crash" and not crash_allowed
            ):
                violations.append(f"{rel}:{line} imports {module if name is None else f'{module}.{name}'}")
            elif module.startswith("winter_fleet.") and not (
                module == "winter_fleet.foundation.crash" and name == "crashpoint"
            ):
                reached += [module, f"{module}.{name}"] if name is not None else [module]
        violations += [
            f"{rel}:{node.lineno} reaches asyncio.{node.attr}"
            for node in ast.walk(ast.parse(path.read_text(), filename=str(path)))
            if isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "asyncio"
            and node.attr in _ACTION_REFUSED_ASYNCIO
        ]
    violations += _reached_violations(
        reached, module_root or src_root, _ACTION_TRANSITIVE_REFUSED, os_misuse=True, crash_hook=True
    )
    return sorted(set(violations))


#: What no module under ``hub/delivery/`` reaches, directly or through another blizzard module: a child process.
_DELIVERY_REFUSED = ("subprocess",)
_DELIVERY_REFUSED_ASYNCIO = frozenset({"subprocess", "create_subprocess_exec", "create_subprocess_shell"})


def _asyncio_process_calls(path: Path, src_root: Path) -> list[str]:
    """Each ``asyncio`` process call ``path`` takes by name or reaches as an attribute."""
    rel = path.relative_to(src_root)
    found = [
        f"{rel}:{line} takes asyncio.{name}"
        for line, module, name in _action_imports(path, src_root)
        if module == "asyncio" and name in _DELIVERY_REFUSED_ASYNCIO
    ]
    found += [
        f"{rel}:{node.lineno} reaches asyncio.{node.attr}"
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path)))
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "asyncio"
        and node.attr in _DELIVERY_REFUSED_ASYNCIO
    ]
    return found


def _hub_delivery_process_violations(delivery_dir: Path, src_root: Path) -> list[str]:
    """``bzh:runner-child-launch``'s transitive half over ``delivery_dir``: no module there, nor any blizzard module
    it reaches, imports ``subprocess`` or takes an ``asyncio`` process call."""
    violations: list[str] = []
    reached: list[str] = []
    for path in _production_files(delivery_dir):
        rel = path.relative_to(src_root)
        for line, module, name in _action_imports(path, src_root):
            if _within(module, _DELIVERY_REFUSED) or (
                name is not None and _within(f"{module}.{name}", _DELIVERY_REFUSED)
            ):
                violations.append(f"{rel}:{line} imports {module}")
            elif module.startswith("winter_fleet."):
                reached += [module, f"{module}.{name}"] if name is not None else [module]
        violations += _asyncio_process_calls(path, src_root)
    violations += _reached_violations(reached, src_root, _DELIVERY_REFUSED, os_misuse=False, process_calls=True)
    return sorted(set(violations))


@pytest.mark.skipif(
    "MUTANT_UNDER_TEST" in os.environ,
    reason="sweeps the actions package, whose modules mutmut rewrites to import its generated trampoline names",
)
def test_hub_actions_import_only_their_allowlist() -> None:
    violations = _hub_action_purity_violations(_HUB_ACTIONS_DIR, _SRC_DIR.parent)
    assert not violations, f"a hub action may import only its allowlist (bzh:hub-action-purity): {violations}"


def _plant_actions(tmp_path: Path, files: Mapping[str, str]) -> list[str]:
    """A blizzard tree holding one clean action and an allowlisted domain module, with ``files`` laid over it."""
    root = tmp_path / "src"
    for rel, text in {
        "winter_fleet/__init__.py": "",
        "winter_fleet/hub/__init__.py": "",
        "winter_fleet/hub/domain/__init__.py": "",
        "winter_fleet/hub/domain/actions/__init__.py": "",
        "winter_fleet/hub/domain/actions/visit.py": "import os\n\nID = os.urandom(4)\n",
        "winter_fleet/hub/delivery/__init__.py": "",
        "winter_fleet/hub/delivery/actions/__init__.py": "",
        "winter_fleet/hub/delivery/actions/clean.py": (
            "from __future__ import annotations\n\nimport asyncio\n\n"
            "from winter_fleet.hub.domain.actions.visit import ID\n\n"
            "async def take() -> bytes:\n    await asyncio.sleep(0)\n    return ID\n"
        ),
        **files,
    }.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    return _hub_action_purity_violations(root / "winter_fleet" / "hub" / "delivery" / "actions", root)


@pytest.mark.parametrize(
    ("rel", "text", "caught"),
    [
        ("winter_fleet/hub/delivery/actions/a.py", "from winter_fleet.hub.store import schema", True),
        ("winter_fleet/hub/delivery/actions/a.py", "import os", True),
        ("winter_fleet/hub/delivery/actions/a.py", "import httpx2", True),
        ("winter_fleet/hub/delivery/actions/a.py", "from ...store import schema", True),
        ("winter_fleet/hub/delivery/actions/a.py", "from winter_fleet.foundation import process", True),
        ("winter_fleet/hub/delivery/actions/a.py", "from winter_fleet.foundation.crash import crashpoint", True),
        (
            "winter_fleet/hub/delivery/actions/landing/park.py",
            "from winter_fleet.foundation.crash import crashpoint",
            False,
        ),
        ("winter_fleet/hub/delivery/actions/a.py", "from winter_fleet.foundation.crash import CrashPoint", True),
        ("winter_fleet/hub/delivery/actions/a.py", "import winter_fleet.foundation.crash", True),
        ("winter_fleet/hub/delivery/actions/a.py", "import asyncio\n\nasyncio.create_subprocess_exec('true')", True),
        ("winter_fleet/hub/delivery/actions/a.py", "from asyncio import open_connection", True),
        ("winter_fleet/hub/domain/actions/visit.py", "import subprocess", True),
        ("winter_fleet/hub/domain/actions/visit.py", "import os\n\nKEY = os.environ", True),
        ("winter_fleet/hub/domain/actions/visit.py", "from os import environ", True),
        ("winter_fleet/hub/delivery/actions/a.py", "from winter_fleet.foundation import roles", False),
        (
            "winter_fleet/hub/delivery/actions/a.py",
            "from winter_fleet.foundation.repository_history import RepositoryHistory",
            False,
        ),
        ("winter_fleet/hub/delivery/actions/a.py", "from .clean import take", False),
        ("winter_fleet/hub/delivery/actions/a.py", "import asyncio\n\nasyncio.sleep(0)", False),
        ("winter_fleet/hub/delivery/actions/a.py", "from difflib import SequenceMatcher", False),
    ],
)
def test_the_hub_action_purity_gate_judges_each_planted_module(
    tmp_path: Path, rel: str, text: str, caught: bool
) -> None:
    violations = _plant_actions(tmp_path, {rel: f"{text}\n"})
    assert bool(violations) is caught, violations


def test_repository_history_remains_subject_to_the_action_transitive_gate(tmp_path: Path) -> None:
    violations = _plant_actions(
        tmp_path,
        {
            "winter_fleet/hub/delivery/actions/a.py": "from winter_fleet.foundation.repository_history import RepositoryHistory\n",
            "winter_fleet/foundation/repository_history.py": "import subprocess\n",
        },
    )
    assert violations


def test_the_hub_action_purity_gate_follows_an_allowlisted_module_through_another(tmp_path: Path) -> None:
    violations = _plant_actions(
        tmp_path,
        {
            "winter_fleet/hub/domain/actions/visit.py": "from winter_fleet.hub.domain.helper import X\n",
            "winter_fleet/hub/domain/helper.py": "import socket\n\nX = socket\n",
        },
    )
    assert violations == ["winter_fleet/hub/domain/helper.py:1 imports socket, reached by an action"]


#: The exemplar action package, held to the same purity gate as ``src/``'s (``bzh:exemplar-conformance``).
_EXEMPLAR_ACTIONS_DIR = _REPO_ROOT / "exemplars" / "python" / "exemplar" / "hub" / "delivery" / "actions"


@pytest.mark.skipif(
    "MUTANT_UNDER_TEST" in os.environ,
    reason="walks into the actions package, whose modules mutmut rewrites to import its generated trampoline names",
)
def test_the_exemplar_actions_import_only_their_allowlist() -> None:
    assert _production_files(_EXEMPLAR_ACTIONS_DIR), "the exemplar action package holds no module"
    violations = _hub_action_purity_violations(_EXEMPLAR_ACTIONS_DIR, _EXEMPLAR_ACTIONS_DIR.parents[3], _SRC_DIR.parent)
    assert not violations, f"an exemplar hub action may import only its allowlist (bzh:hub-action-purity): {violations}"


@pytest.mark.skipif(
    "MUTANT_UNDER_TEST" in os.environ,
    reason="walks the delivery package, whose modules mutmut rewrites to import its generated trampoline names",
)
def test_nothing_under_hub_delivery_reaches_a_child_process() -> None:
    violations = _hub_delivery_process_violations(_HUB_DIR / "delivery", _SRC_DIR.parent)
    assert not violations, f"the hub launches no child process (bzh:runner-child-launch): {violations}"


def _plant_delivery(tmp_path: Path, files: Mapping[str, str]) -> list[str]:
    """A blizzard tree holding one clean delivery module that reaches a domain module, with ``files`` laid over it."""
    root = tmp_path / "src"
    for rel, text in {
        "winter_fleet/__init__.py": "",
        "winter_fleet/hub/__init__.py": "",
        "winter_fleet/hub/domain/__init__.py": "",
        "winter_fleet/hub/domain/model.py": "import json\n\nX = json\n",
        "winter_fleet/hub/delivery/__init__.py": "",
        "winter_fleet/hub/delivery/executor.py": "from winter_fleet.hub.domain.model import X\n",
        **files,
    }.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    return _hub_delivery_process_violations(root / "winter_fleet" / "hub" / "delivery", root)


@pytest.mark.parametrize(
    ("rel", "text", "caught"),
    [
        ("winter_fleet/hub/delivery/runner.py", "import subprocess", True),
        ("winter_fleet/hub/delivery/internal/runner.py", "from subprocess import run", True),
        ("winter_fleet/hub/delivery/runner.py", "import asyncio\n\nasyncio.create_subprocess_exec('true')", True),
        ("winter_fleet/hub/delivery/runner.py", "from asyncio import create_subprocess_shell", True),
        ("winter_fleet/hub/domain/model.py", "import subprocess", True),
        ("winter_fleet/hub/domain/model.py", "import asyncio\n\nasyncio.create_subprocess_shell('true')", True),
        ("winter_fleet/hub/domain/__init__.py", "from subprocess import PIPE", True),
        ("winter_fleet/hub/delivery/runner.py", "import asyncio\n\nasyncio.sleep(0)", False),
        ("winter_fleet/hub/elsewhere.py", "import subprocess", False),
    ],
)
def test_the_delivery_process_gate_judges_each_planted_module(
    tmp_path: Path, rel: str, text: str, caught: bool
) -> None:
    violations = _plant_delivery(tmp_path, {rel: f"{text}\n"})
    assert bool(violations) is caught, violations


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        ("actions/visit.py", "from winter_fleet.hub.domain.execution.apply import X"),
        ("graph/model.py", "from winter_fleet.hub.domain.actions.visit import Visit"),
    ],
)
def test_the_layer_walker_holds_the_actions_package_in_its_row(tmp_path: Path, rel: str, text: str) -> None:
    domain = tmp_path / "winter_fleet" / "hub" / "domain"
    for path, body in {
        "../../__init__.py": "",
        "../__init__.py": "",
        "__init__.py": "",
        "kernel/__init__.py": "",
        "graph/__init__.py": "",
        "graph/actions.py": "RESERVED_WAITS = frozenset()\n",
        "execution/__init__.py": "",
        "execution/apply.py": "X = 1\n",
        "actions/__init__.py": "",
        "actions/effects.py": "from winter_fleet.hub.domain.graph.actions import RESERVED_WAITS\n",
        rel: f"{text}\n",
    }.items():
        (domain / path).parent.mkdir(parents=True, exist_ok=True)
        (domain / path).write_text(body)
    layers = {
        "kernel": frozenset[str](),
        "graph": frozenset[str](),
        "execution": frozenset({"graph"}),
        "actions": _DOMAIN_PACKAGE_LAYERS["actions"] & {"graph"},
    }
    assert len(_layer_crossings(_hub_domain_tree(domain, layers))) == 1


#: Each runner node -> the nodes it may import besides itself (``bzh:domain-package-layers``); the rest are edges.
_RUNNER_PACKAGE_LAYERS: dict[str, frozenset[str]] = {
    "config_table": frozenset(),
    "transactions": frozenset(),
    "marks": frozenset(),
    "settings": frozenset({"host_records", "marks", "transactions"}),
    "node_steps": frozenset(),
    "process": frozenset(),
    "route_paths": frozenset(),
    "events": frozenset(),
    "environments": frozenset({"process", "transactions"}),
    "harness": frozenset({"config_table", "environments", "node_steps", "process"}),
    "subscriptions": frozenset({"process"}),
    "auth": frozenset({"transactions"}),
    "transfer": frozenset({"config_table", "environments", "hosting", "hub", "transactions"}),
    "leases": frozenset({"environments", "events", "harness", "node_steps", "transactions"}),
    "hub": frozenset({"auth", "environments", "events", "harness", "leases", "marks", "node_steps", "transactions"}),
    "transcripts": frozenset({"environments", "harness", "hub", "leases", "transactions"}),
    "throttle": frozenset({"events", "harness", "hub", "leases", "subscriptions", "transactions", "usage"}),
    "usage": frozenset({"environments", "events", "harness", "leases", "subscriptions", "transactions", "transcripts"}),
    "hosting": frozenset({"hub", "settings", "transactions"}),
    "host_records": frozenset({"transactions"}),
    "lifecycle": frozenset(
        {
            "auth",
            "environments",
            "events",
            "harness",
            "hub",
            "leases",
            "marks",
            "node_steps",
            "process",
            "throttle",
            "transactions",
            "transcripts",
            "usage",
        }
    ),
    "operator": frozenset({"hub", "leases", "transactions"}),
    "tracing": frozenset({"harness", "hub", "leases", "route_paths", "transcripts"}),
    "selftest": frozenset({"environments", "harness", "lifecycle", "node_steps", "process"}),
    "status": frozenset({"environments", "harness", "hub", "leases", "lifecycle", "throttle"}),
    "harness/claude_code": frozenset({"config_table", "harness", "node_steps", "process"}),
    "harness/opencode": frozenset({"config_table", "harness", "node_steps", "process"}),
    "harness/opencode_v2": frozenset({"harness", "harness/opencode", "node_steps", "process"}),
    "harness/wiring": frozenset({"config_table", "harness", "process", *_HARNESS_BINDING_NODES}),
    "stores": frozenset(
        {
            "auth",
            "environments",
            "harness",
            "host_records",
            "hosting",
            "hub",
            "leases",
            "lifecycle",
            "settings",
            "throttle",
            "tracing",
            "transactions",
            "transcripts",
            "transfer",
            "usage",
        }
    ),
    "loop": frozenset(
        {
            "process",
            "events",
            "environments",
            "harness",
            "leases",
            "hub",
            "transcripts",
            "throttle",
            "usage",
            "lifecycle",
            "marks",
            "tracing",
            "stores",
        }
    ),
}
_RUNNER_SUBNODES = frozenset({*_HARNESS_BINDING_NODES, "harness/wiring"})
_RUNNER_EDGE_PACKAGES = frozenset({"api", "cli", "store"})
#: Top-level runner modules that assemble or serve the graph (composition roots, config loader, runtime).
_RUNNER_EDGE_MODULES = frozenset(
    {
        "app",
        "composition",
        "config",
        "config_keys",
        "edge_wiring",
        "host_config",
        "host_file",
        "host_file_runners",
        "host_keys",
        "host_layout",
        "host_pass",
        "host_record_seed",
        "host_records_live",
        "host_root",
        "host_seeding",
        "host_settings_reader",
        "hosted_runner_service",
        "listeners",
        "loop_wiring",
        "public_origins",
        "runner_ingest",
        "runtime",
        "settings_reader",
        "wiring",
    }
)


def _runner_tree(runner_dir: Path, layers: Mapping[str, frozenset[str]]) -> _LayeredTree:
    """The runner as a layered tree: it has no shared node, its edges are the ones named above, and the nodes
    of ``harness`` it holds beside itself are its binding packages and ``wiring``."""
    return _LayeredTree(
        runner_dir,
        ("winter_fleet", "runner"),
        layers,
        subnodes=_RUNNER_SUBNODES,
        exempt=_RUNNER_EDGE_PACKAGES | _RUNNER_EDGE_MODULES,
    )


def _runner_domain_core_files(runner_dir: Path, layers: Mapping[str, frozenset[str]]) -> list[Path]:
    """Every module of a runner node outside an ``internal/`` package — the runner's ``bzh:domain-core``: a
    concept package's public surface holds its models, ports, and the services carrying its rules, while the
    adapters binding a framework or driver sit in its ``internal/`` (``bzh:internal-visibility``)."""
    tree = _runner_tree(runner_dir, layers)
    return [
        path
        for path in _production_files(runner_dir)
        if _layer_module_node(tree, path) in layers and "internal" not in path.relative_to(runner_dir).parts[:-1]
    ]


_BINDING_FACTS_RULE = _REPO_ROOT / "contracts" / "ast-grep" / "rules" / "seam-answers-binding-facts.yml"


def _declaration_packages(harness_dir: Path) -> set[str]:
    """Every package directly under ``harness_dir`` holding its ``src/winter_fleet/runner/harness/<id>/declaration.py``."""
    return {path.parent.name for path in harness_dir.glob("*/declaration.py")}


def test_the_harness_ids_are_the_declaration_packages() -> None:
    """A harness id is its package's name: every catalog id names a ``harness/<id>/`` package holding its
    ``src/winter_fleet/runner/harness/<id>/declaration.py``, and only a version-chosen binding package holds another."""
    assert _declaration_packages(_RUNNER_DIR / "harness") == set(_ADAPTER_PACKAGES)


def test_the_declaration_pin_fails_closed_both_ways(tmp_path: Path) -> None:
    harness = tmp_path / "harness"
    for package in ("claude_code", "codex"):
        (harness / package).mkdir(parents=True)
        (harness / package / "declaration.py").write_text("")
    assert _declaration_packages(harness) == {"claude_code", "codex"}
    assert _declaration_packages(harness) != {"claude_code"}
    assert _declaration_packages(harness) != {"claude_code", "opencode", "codex"}


def test_the_binding_facts_rule_names_exactly_the_catalog_harnesses() -> None:
    """``bzh:seam-answers-binding-facts`` names each harness id in its two regexes and its binding-module
    ``ignores``; a YAML rule cannot read the catalog, so a binding added there fails here until the rule names it."""
    text = _BINDING_FACTS_RULE.read_text()
    alternations = re.findall(r"regex: \^\(([\w|]+)\)\$", text)
    assert len(alternations) == 2
    assert [set(alternation.split("|")) for alternation in alternations] == [set(_HARNESS_IDS)] * 2
    globs = set(re.findall(r"^  - src/winter_fleet/runner/harness/(\w+)/\*\*$", text, re.MULTILINE))
    assert globs == set(_HARNESS_IDS)


_DOMAIN_TAKES_OBJECTS_RULE = _REPO_ROOT / "contracts" / "ast-grep" / "rules" / "domain-takes-objects.yml"


def _rule_list(text: str, key: str) -> set[str]:
    """The ``- item`` entries under one top-level ``key:`` of an ast-grep rule file."""
    lines = text.splitlines()
    start = lines.index(f"{key}:") + 1
    items: set[str] = set()
    for line in lines[start:]:
        if not line.startswith("  - "):
            break
        items.add(line.removeprefix("  - ").strip())
    return items


def _runner_domain_core_globs(runner_dir: Path, layers: Mapping[str, frozenset[str]]) -> set[str]:
    """The ast-grep ``files:`` globs, relative to ``runner_dir``, that reach exactly
    :func:`_runner_domain_core_files` once ``**/internal/**`` is ignored: one per top-level node, a
    package's tree or a module's file."""
    tops = {node.split("/")[0] for node in layers}
    return {f"{top}/**" if (runner_dir / top).is_dir() else f"{top}.py" for top in tops}


def test_domain_takes_objects_reaches_the_runner_domain_core() -> None:
    """``bzh:domain-takes-objects`` scopes the runner by the same key as ``bzh:domain-core``, so a new
    concept package — or a module added to one — is in scope with no edit to the rule."""
    text = _DOMAIN_TAKES_OBJECTS_RULE.read_text()
    shown = _RUNNER_DIR.relative_to(_REPO_ROOT).as_posix()
    runner_globs = {
        glob.removeprefix(f"{shown}/") for glob in _rule_list(text, "files") if glob.startswith(f"{shown}/")
    }
    assert runner_globs == _runner_domain_core_globs(_RUNNER_DIR, _RUNNER_PACKAGE_LAYERS)
    assert f"{shown}/**/internal/**" in _rule_list(text, "ignores")


def test_the_runner_domain_core_globs_follow_the_layer_table(tmp_path: Path) -> None:
    runner = _plant_runner(tmp_path, {})
    assert _runner_domain_core_globs(runner, _PLANTED_RUNNER_LAYERS) == {
        "config_table.py",
        "leases/**",
        "hub/**",
        "harness/**",
    }


_DISK_CALLS_RULE = _REPO_ROOT / "contracts" / "ast-grep" / "rules" / "runner-domain-core-disk-calls.yml"


def _segment_regex(segment: str) -> str:
    """A single path segment's glob as a regex — ``*`` any run, ``?`` one character, the rest literal — written out
    by hand so it does not depend on the wrapper ``fnmatch.translate`` puts around its pattern, which differs by
    Python version."""
    return "".join("[^/]*" if char == "*" else "[^/]" if char == "?" else re.escape(char) for char in segment)


def _glob_matches(pattern: str, rel: str) -> bool:
    """Whether an ast-grep ``files:``/``ignores:`` glob matches the posix path ``rel``: ``**`` spans any number of
    segments, every other segment matches one segment, ``*`` and ``?`` as wildcards."""
    regex = "".join("(?:[^/]+/)*" if part == "**" else _segment_regex(part) + "/" for part in pattern.split("/"))
    return re.fullmatch(regex, f"{rel}/") is not None


def _glob_reach(runner_dir: Path, files: Iterable[str], ignores: Iterable[str]) -> set[Path]:
    """The production modules under ``runner_dir`` a rule reaches: matched by a ``files:`` glob and by no
    ``ignores:`` glob, each glob relative to ``runner_dir``."""
    files, ignores = list(files), list(ignores)
    return {
        path
        for path in _production_files(runner_dir)
        for rel in [path.relative_to(runner_dir).as_posix()]
        if any(_glob_matches(glob, rel) for glob in files) and not any(_glob_matches(glob, rel) for glob in ignores)
    }


def _disk_call_ignores() -> set[str]:
    """The ignores ``bzh:runner-domain-core-disk-calls`` owes, relative to the runner: every ``internal/`` package
    and every harness binding node — the adapters ``bzh:domain-core`` exempts from the driver check."""
    return {"**/internal/**", *(f"{node}/**" for node in _HARNESS_BINDING_NODES)}


def _disk_call_core_files(runner_dir: Path, layers: Mapping[str, frozenset[str]]) -> set[Path]:
    """The runner domain core the disk-call rule must reach: its modules bar the harness binding nodes."""
    return {path for path in _runner_domain_core_files(runner_dir, layers) if not _is_binding_module(path, runner_dir)}


def _runner_rule_list(text: str, key: str) -> set[str]:
    """A rule's ``key:`` entries under the runner, relative to it."""
    shown = _RUNNER_DIR.relative_to(_REPO_ROOT).as_posix()
    return {glob.removeprefix(f"{shown}/") for glob in _rule_list(text, key) if glob.startswith(f"{shown}/")}


def test_the_disk_call_rule_scopes_the_runner_domain_core() -> None:
    """``bzh:runner-domain-core-disk-calls`` scopes by the same key as ``bzh:domain-core``: its ``files:`` are the
    derived domain-core globs, its ``ignores:`` the ``internal/`` packages and the binding nodes, and the modules
    that leaves are exactly the domain core the driver check holds to every driver."""
    text = _DISK_CALLS_RULE.read_text()
    files, ignores = _rule_list(text, "files"), _runner_rule_list(text, "ignores")
    shown = _RUNNER_DIR.relative_to(_REPO_ROOT).as_posix()
    assert files == {f"{shown}/{glob}" for glob in _runner_domain_core_globs(_RUNNER_DIR, _RUNNER_PACKAGE_LAYERS)}
    assert ignores == _disk_call_ignores()
    assert _glob_reach(_RUNNER_DIR, _runner_rule_list(text, "files"), ignores) == _disk_call_core_files(
        _RUNNER_DIR, _RUNNER_PACKAGE_LAYERS
    )


def test_the_disk_call_scope_reaches_exactly_the_planted_domain_core(tmp_path: Path) -> None:
    runner = _plant_runner(
        tmp_path,
        {
            "runtime.py": "R = 1\n",
            "cli/__init__.py": "",
            "cli/main.py": "M = 1\n",
            "leases/internal/__init__.py": "",
            "leases/internal/disk.py": "D = 1\n",
        },
    )
    files = _runner_domain_core_globs(runner, _PLANTED_RUNNER_LAYERS)
    reach = _glob_reach(runner, files, _disk_call_ignores())
    assert reach == _disk_call_core_files(runner, _PLANTED_RUNNER_LAYERS)
    rels = {path.relative_to(runner).as_posix() for path in reach}
    assert {"config_table.py", "leases/record.py", "hub/client.py", "harness/wiring.py"} <= rels
    assert not rels & {
        "config.py",
        "runtime.py",
        "cli/main.py",
        "leases/internal/disk.py",
        "harness/claude_code/section.py",
    }
    assert _glob_reach(runner, files, {"**/internal/**"}) != reach


def _disk_call_binding_ignores(text: str) -> set[str]:
    """The harness binding packages the disk-call rule names in its ``ignores:``."""
    return set(re.findall(r"^  - src/winter_fleet/runner/harness/(\w+)/\*\*$", text, re.MULTILINE))


def test_the_disk_call_rule_ignores_exactly_the_catalog_bindings() -> None:
    """A YAML rule cannot read the harness catalog, so a binding added there fails here until the disk-call rule
    ignores it."""
    assert _disk_call_binding_ignores(_DISK_CALLS_RULE.read_text()) == set(_ADAPTER_PACKAGES)


def test_the_disk_call_binding_pin_fails_a_missing_or_extra_binding() -> None:
    text = _DISK_CALLS_RULE.read_text()
    dropped = text.replace("  - src/winter_fleet/runner/harness/opencode_v2/**\n", "")
    added = text + "  - src/winter_fleet/runner/harness/codex/**\n"
    assert _disk_call_binding_ignores(dropped) != set(_ADAPTER_PACKAGES)
    assert _disk_call_binding_ignores(added) != set(_ADAPTER_PACKAGES)


def _loop_reach_files(runner_dir: Path, layers: Mapping[str, frozenset[str]]) -> list[Path]:
    """Every module of ``loop`` and of each node its layer row lets it import — the tick and every step it runs."""
    tops = {node.split("/")[0] for node in ("loop", *layers["loop"])}
    return sorted(
        path
        for top in tops
        for path in ((runner_dir / top).rglob("*.py") if (runner_dir / top).is_dir() else [runner_dir / f"{top}.py"])
    )


def test_no_module_the_loop_reaches_imports_chunk_detail() -> None:
    """Every per-chunk read the tick and its steps make goes through ``IChunkViews``/``ChunkStatusView``,
    never the full ``ChunkDetail`` aggregate — across ``loop`` and every node its layer row reaches."""
    offenders = [
        str(path.relative_to(_REPO_ROOT))
        for path in _loop_reach_files(_RUNNER_DIR, _RUNNER_PACKAGE_LAYERS)
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path)))
        if isinstance(node, ast.ImportFrom) and any(alias.name == "ChunkDetail" for alias in node.names)
    ]
    assert offenders == []


def test_the_loop_reach_follows_the_layer_table(tmp_path: Path) -> None:
    runner = _plant_runner(tmp_path, {"loop/__init__.py": "", "loop/tick.py": "", "api/detail.py": ""})
    reach = {
        path.relative_to(runner).as_posix()
        for path in _loop_reach_files(runner, {**_PLANTED_RUNNER_LAYERS, "loop": frozenset({"config_table", "hub"})})
    }
    assert reach == {"loop/__init__.py", "loop/tick.py", "config_table.py", "hub/__init__.py", "hub/client.py"}


def test_runner_packages_import_only_what_their_layer_allows() -> None:
    violations = _layer_crossings(_runner_tree(_RUNNER_DIR, _RUNNER_PACKAGE_LAYERS))
    assert not violations, f"a runner package may import only its own layer's dependencies: {violations}"


def test_each_runner_name_has_one_import_path() -> None:
    tree = _runner_tree(_RUNNER_DIR, _RUNNER_PACKAGE_LAYERS)
    violations = _layer_second_spellings(tree, (_RUNNER_DIR,))
    assert not violations, f"import a runner name from the module that defines it: {violations}"


def test_every_runner_layer_edge_is_one_the_code_uses() -> None:
    unused = _unused_layer_edges(_runner_tree(_RUNNER_DIR, _RUNNER_PACKAGE_LAYERS))
    assert not unused, f"a runner layer row may allow only edges today's code walks; drop: {unused}"


def test_runner_package_layers_are_acyclic() -> None:
    assert _layer_cycle(_RUNNER_PACKAGE_LAYERS, kernel=None) == []
    assert all(dep in _RUNNER_PACKAGE_LAYERS for deps in _RUNNER_PACKAGE_LAYERS.values() for dep in deps)
    undeclared = _undeclared_layer_nodes(_runner_tree(_RUNNER_DIR, _RUNNER_PACKAGE_LAYERS))
    assert not undeclared, (
        f"every runner package outside api/, cli/ and store/, and every top-level module outside the edge "
        f"modules, is a declared node: {undeclared}"
    )


def test_runner_domain_core_selection_holds_the_lease_model() -> None:
    assert _RUNNER_DIR / "leases" / "model.py" in _runner_domain_core_files(_RUNNER_DIR, _RUNNER_PACKAGE_LAYERS)


#: A planted runner exercising the node, subnode, and edge kinds of :data:`_RUNNER_PACKAGE_LAYERS`.
_PLANTED_RUNNER_LAYERS: dict[str, frozenset[str]] = {
    "config_table": frozenset(),
    "leases": frozenset(),
    "hub": frozenset({"leases"}),
    "harness": frozenset({"config_table"}),
    "harness/claude_code": frozenset({"harness"}),
    "harness/wiring": frozenset({"harness", "harness/claude_code"}),
}


def _plant_runner(tmp_path: Path, files: dict[str, str]) -> Path:
    runner = tmp_path / "winter_fleet" / "runner"
    for rel, text in {
        "../__init__.py": "",
        "__init__.py": "",
        "config.py": "C = 1\n",
        "config_table.py": "T = 1\n",
        "leases/__init__.py": "",
        "leases/record.py": "R = 1\n",
        "hub/__init__.py": "",
        "hub/client.py": "H = 1\n",
        "harness/__init__.py": "",
        "harness/wiring.py": "W = 1\n",
        "harness/claude_code/__init__.py": "",
        "harness/claude_code/section.py": "S = 1\n",
        **files,
    }.items():
        (runner / rel).parent.mkdir(parents=True, exist_ok=True)
        (runner / rel).write_text(text)
    return runner


@pytest.mark.parametrize(
    ("rel", "text", "caught"),
    [
        ("leases/ports.py", "from winter_fleet.runner.hub.client import H", True),
        ("leases/ports.py", "import winter_fleet.runner.hub.client", True),
        ("leases/ports.py", "from winter_fleet.runner import hub", True),
        ("leases/ports.py", "def f():\n    from winter_fleet.runner.hub.client import H", True),
        ("leases/ports.py", _TYPE_CHECKING_IMPORT.format("from winter_fleet.runner.hub.client import H"), True),
        ("leases/ports.py", "from ..hub.client import H", True),
        ("leases/ports.py", "from .. import hub", True),
        ("leases/ports.py", "from winter_fleet.runner.config import C", True),
        ("leases/ports.py", "import winter_fleet.runner", True),
        ("leases/__init__.py", "from winter_fleet.runner.hub.client import H", True),
        ("harness/claude_code/plan.py", "from winter_fleet.runner.harness.wiring import W", True),
        ("harness/claude_code/plan.py", "from winter_fleet.runner.harness import wiring", True),
        ("harness/claude_code/plan.py", "from winter_fleet.runner.config_table import T", True),
        ("harness/core.py", "from winter_fleet.runner.harness.claude_code.section import S", True),
        ("hub/ports.py", "from winter_fleet.runner.leases.record import R", False),
        ("hub/ports.py", "from ..leases import record", False),
        ("leases/ports.py", "from .record import R", False),
        ("harness/claude_code/plan.py", "from winter_fleet.runner.harness import H", False),
        ("harness/claude_code/plan.py", "from .section import S", False),
        ("harness/wiring.py", "from winter_fleet.runner.harness.claude_code.section import S", False),
        ("harness/core.py", "from winter_fleet.runner.config_table import T", False),
        ("config.py", "from winter_fleet.runner.hub.client import H", False),
        ("leases/ports.py", "import winter_fleet.hub.config", False),
    ],
)
def test_runner_layer_check_counts_every_import_form(tmp_path: Path, rel: str, text: str, caught: bool) -> None:
    violations = _layer_crossings(_runner_tree(_plant_runner(tmp_path, {rel: f"{text}\n"}), _PLANTED_RUNNER_LAYERS))
    assert len(violations) == (1 if caught else 0), violations


@pytest.mark.parametrize(
    ("rel", "caught"),
    [
        ("mystery/__init__.py", True),
        ("mystery.py", True),
        ("harness/contracts/__init__.py", False),
        ("api/routes/__init__.py", False),
        ("composition.py", False),
        ("harness/stray.py", False),
    ],
)
def test_runner_node_check_catches_an_undeclared_package_or_module(tmp_path: Path, rel: str, caught: bool) -> None:
    undeclared = _undeclared_layer_nodes(_runner_tree(_plant_runner(tmp_path, {rel: ""}), _PLANTED_RUNNER_LAYERS))
    assert len(undeclared) == (1 if caught else 0), undeclared


def test_runner_unused_edge_check_catches_an_edge_no_import_walks(tmp_path: Path) -> None:
    runner = _plant_runner(
        tmp_path,
        {
            "hub/ports.py": "from winter_fleet.runner.leases.record import R\n",
            "harness/core.py": "from winter_fleet.runner.config_table import T\n",
            "harness/claude_code/plan.py": "from winter_fleet.runner.harness import H\n",
            "harness/wiring.py": "from .claude_code import section\nfrom winter_fleet.runner import harness\n",
        },
    )
    assert _unused_layer_edges(_runner_tree(runner, _PLANTED_RUNNER_LAYERS)) == []
    widened = {**_PLANTED_RUNNER_LAYERS, "hub": frozenset({"leases", "config_table"})}
    assert _unused_layer_edges(_runner_tree(runner, widened)) == ["hub -> config_table"]


def test_runner_second_spelling_check_flags_an_import_through_an_importer(tmp_path: Path) -> None:
    runner = _plant_runner(
        tmp_path,
        {
            "hub/ports.py": "from winter_fleet.runner.leases.record import R\n",
            "leases/uses.py": "from winter_fleet.runner.hub.ports import R\nfrom winter_fleet.runner.hub.client import H\n",
        },
    )
    tree = _runner_tree(runner, _PLANTED_RUNNER_LAYERS)
    assert _layer_second_spellings(tree, (runner,)) == [
        "runner/leases/uses.py:1 imports R from winter_fleet.runner.hub.ports"
    ]


def test_hub_domain_unused_edge_check_catches_an_edge_no_import_walks(tmp_path: Path) -> None:
    domain = tmp_path / "winter_fleet" / "hub" / "domain"
    for rel, text in {
        "../../__init__.py": "",
        "../__init__.py": "",
        "__init__.py": "",
        "chunk/__init__.py": "",
        "chunk/model.py": "X = 1\n",
        "garden/__init__.py": "",
        "garden/run.py": "from winter_fleet.hub.domain.chunk.model import X\n",
        "kernel/__init__.py": "",
    }.items():
        (domain / rel).parent.mkdir(parents=True, exist_ok=True)
        (domain / rel).write_text(text)
    layers = {"kernel": frozenset[str](), "chunk": frozenset[str](), "garden": frozenset({"chunk"})}
    assert _unused_layer_edges(_hub_domain_tree(domain, layers)) == []
    widened = {**layers, "garden": frozenset({"chunk", "kernel"})}
    assert _unused_layer_edges(_hub_domain_tree(domain, widened)) == ["garden -> kernel"]


def test_runner_layer_cycle_check_catches_a_cycle() -> None:
    cycle = _layer_cycle({"hub": frozenset({"leases"}), "leases": frozenset({"hub"})}, kernel=None)
    assert cycle
    assert cycle[0] == cycle[-1]


def test_runner_domain_core_selection_keys_on_every_node_module_outside_internal(tmp_path: Path) -> None:
    runner = _plant_runner(
        tmp_path,
        {
            "leases/model.py": "from winter_fleet.foundation.roles import domain_model\n@domain_model\nclass Lease: ...\n",
            "leases/requeue.py": "import fastapi\nclass RequeueService: ...\n",
            "leases/internal/__init__.py": "",
            "leases/internal/http_leases.py": "import httpx2\n",
            "hub/internal/http_hub.py": "import httpx2\n",
            "config.py": "from typing import Protocol\nclass IConfig(Protocol): ...\n",
            "api/routes.py": "import fastapi\n",
        },
    )
    selected = {
        path.relative_to(runner).as_posix() for path in _runner_domain_core_files(runner, _PLANTED_RUNNER_LAYERS)
    }
    assert "leases/requeue.py" in selected
    assert "leases/model.py" in selected
    assert not {"leases/internal/http_leases.py", "hub/internal/http_hub.py", "config.py", "api/routes.py"} & selected


def _blizzard_constructions(path: Path) -> list[tuple[str, int]]:
    """Each ``Name(...)`` call in ``path`` whose ``Name`` was imported from ``blizzard.*``
    and is a class (CamelCase) — a construction, not a function call."""
    tree = ast.parse(path.read_text(), filename=str(path))
    imported = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None and node.module.startswith("winter_fleet.")
        for alias in node.names
    }
    return [
        (node.func.id, node.lineno)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in imported
        and node.func.id[:1].isupper()
        and not node.func.id.isupper()
    ]


# The hosted graph and the independent offline roots may each acquire a store, but only the hub composition
# seam may build its connections or open an engine directly.
_HUB_STORE_WIRING_ROOTS = (
    "hub/app.py",
    "hub/composition.py",
    "hub/process_root.py",
    "hub/cli/runtime.py",
    "hub/cli/local_root.py",
)
_HUB_CONNECTIONS_TARGET = "winter_fleet.hub.store.errors.HubStoreConnections"
_ENGINE_OPEN_TARGETS = frozenset(
    {"winter_fleet.foundation.store.engine.create_engine_from_url", "sqlalchemy.create_engine"}
)


def _wiring_bindings(path: Path, src_root: Path, tree: ast.Module) -> dict[str, str]:
    bindings: dict[str, str] = {}
    module = ".".join(path.relative_to(src_root.parent).with_suffix("").parts)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            bindings[node.name] = f"{module}.{node.name}"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                bindings[alias.asname or alias.name.split(".")[0]] = (
                    alias.name if alias.asname else alias.name.split(".")[0]
                )
        elif isinstance(node, ast.ImportFrom):
            module = _absolute_module(path, src_root, node)
            for alias in node.names:
                bindings[alias.asname or alias.name] = f"{module}.{alias.name}"
    return bindings


def _wiring_target(expr: ast.expr, bindings: Mapping[str, str]) -> str | None:
    parts: list[str] = []
    while isinstance(expr, ast.Attribute):
        parts.append(expr.attr)
        expr = expr.value
    if not isinstance(expr, ast.Name):
        return None
    return ".".join((bindings.get(expr.id, expr.id), *reversed(parts)))


def _canonical_blizzard_constructions(path: Path, src_root: Path) -> list[tuple[str, int]]:
    tree = ast.parse(path.read_text(), filename=str(path))
    bindings = _wiring_bindings(path, src_root, tree)
    constructions: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and (target := _wiring_target(node.func, bindings)):
            name = target.rsplit(".", 1)[-1]
            if target.startswith("winter_fleet.") and name[:1].isupper() and not name.isupper():
                constructions.append((target, node.lineno))
    return constructions


def _hub_store_wiring_breaches(src_root: Path) -> list[str]:
    breaches: list[str] = []
    constructions: list[str] = []
    hosted_acquisitions: list[str] = []
    for relative in _HUB_STORE_WIRING_ROOTS:
        path = src_root / relative
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        bindings = _wiring_bindings(path, src_root, tree)
        parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            target = _wiring_target(node.func, bindings)
            where = f"{relative}:{node.lineno}"
            ancestor: ast.AST = node
            while ancestor in parents and not isinstance(ancestor, ast.FunctionDef | ast.AsyncFunctionDef):
                ancestor = parents[ancestor]
            function = ancestor.name if isinstance(ancestor, ast.FunctionDef | ast.AsyncFunctionDef) else ""
            if target == _HUB_CONNECTIONS_TARGET:
                constructions.append(where)
                if relative != "hub/composition.py":
                    breaches.append(f"{where} constructs {target} outside composition")
            if target in _ENGINE_OPEN_TARGETS and relative != "hub/composition.py":
                breaches.append(f"{where} opens an engine outside hub composition")
            if target in {
                "winter_fleet.hub.composition.open_hub_engine",
                "winter_fleet.hub.composition.connections_for_engine",
            } and (relative == "hub/cli/runtime.py" or (relative == "hub/app.py" and function == "build_hosted_app")):
                breaches.append(f"{where} bypasses the shared store opener")
            if target == "winter_fleet.hub.composition.open_hub_store":
                if relative == "hub/cli/runtime.py":
                    hosted_acquisitions.append(where)
                if relative == "hub/app.py" and function == "build_hosted_app":
                    breaches.append(f"{where} acquires a store inside the hosted app")
    if len(constructions) > 1:
        breaches.append(f"HubStoreConnections constructed more than once: {constructions}")
    if len(hosted_acquisitions) > 1:
        breaches.append(f"hosted store acquired more than once: {hosted_acquisitions}")
    return breaches


#: The registry calls whose first argument is a function the container calls to build a value.
_REGISTERED_BUILDERS = frozenset({"factory", "resource"})
_STORE_ACQUISITIONS = frozenset(
    {
        _HUB_CONNECTIONS_TARGET,
        *_ENGINE_OPEN_TARGETS,
        "winter_fleet.hub.composition.open_hub_store",
        "winter_fleet.hub.composition.open_hub_engine",
        "winter_fleet.hub.composition.connections_for_engine",
    }
)


def _registered_store_acquisitions(src_root: Path) -> list[str]:
    """Store acquisitions inside a wiring module, or inside a function some module registers with the container, its
    own or another: the container borrows the store's connections, and never opens or builds them. The one exception is
    the host's engine resource, ``open_engine``, opening its engine."""
    modules: list[tuple[Path, ast.Module, dict[str, str]]] = []
    for path in sorted(src_root.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        modules.append((path, tree, _wiring_bindings(path, src_root, tree)))
    registered = {
        _wiring_target(node.args[0], bindings)
        for _, tree, bindings in modules
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _REGISTERED_BUILDERS
        and node.args
    }
    breaches: list[str] = []
    for path, tree, bindings in modules:
        module = ".".join(path.relative_to(src_root.parent).with_suffix("").parts)
        wiring = path.name == "wiring.py"
        scopes: list[ast.AST] = (
            [tree]
            if wiring
            else [
                node
                for node in tree.body
                if isinstance(node, ast.FunctionDef) and f"{module}.{node.name}" in registered
            ]
        )
        relative = path.relative_to(src_root)
        for scope in scopes:
            for node in ast.walk(scope):
                if isinstance(node, ast.Call) and _wiring_target(node.func, bindings) in _STORE_ACQUISITIONS:
                    if (
                        relative == Path("runner/store/internal/host_infrastructure.py")
                        and getattr(scope, "name", "") == "open_engine"
                        and _wiring_target(node.func, bindings)
                        == "winter_fleet.foundation.store.engine.create_engine_from_url"
                    ):
                        continue
                    owner = "a wiring module" if wiring else f"the registered {getattr(scope, 'name', '')}"
                    breaches.append(f"{relative}:{node.lineno} acquires a store inside {owner}")
    return breaches


def _engine_opens_in(node: ast.AST, scope: tuple[str, ...], bindings: Mapping[str, str]) -> list[str]:
    """The qualname of the scope enclosing each engine open under ``node``."""
    opens: list[str] = []
    for child in ast.iter_child_nodes(node):
        inner = scope
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            inner = (*scope, child.name)
        if isinstance(child, ast.Call) and _wiring_target(child.func, bindings) in _ENGINE_OPEN_TARGETS:
            opens.append(".".join(scope))
        opens.extend(_engine_opens_in(child, inner, bindings))
    return opens


def _runner_engine_opens(src_root: Path) -> list[str]:
    """Each engine open under ``runner/cli/`` and in ``src/winter_fleet/runner/runtime.py``, as its allowlist key."""
    paths = [*sorted((src_root / "runner" / "cli").rglob("*.py")), src_root / "runner" / "runtime.py"]
    opens: list[str] = []
    for path in paths:
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        relative = path.relative_to(src_root).as_posix()
        opens.extend(
            f"{relative}::{scope}" for scope in _engine_opens_in(tree, (), _wiring_bindings(path, src_root, tree))
        )
    return opens


def _runner_store_wiring_breaches(src_root: Path) -> list[str]:
    """Each engine open under ``runner/cli/`` or in ``src/winter_fleet/runner/runtime.py``: the stopped-host CLI and the
    runner's runtime module read the store through a command root's registered stores and open no engine of their own."""
    return [
        f"{key} opens an engine; read the store through the composition's reader"
        for key in sorted(_runner_engine_opens(src_root))
    ]


def test_runner_store_wiring_opens_no_engine() -> None:
    assert not (breaches := _runner_store_wiring_breaches(_SRC_DIR)), breaches


_RUNNER_OPEN = "from winter_fleet.foundation.store.engine import create_engine_from_url{alias}\n"


@pytest.mark.parametrize(
    "relative, source",
    [
        ("runner/cli/new.py", _RUNNER_OPEN.format(alias="") + "def f(c):\n    return create_engine_from_url(c)\n"),
        (
            "runner/cli/new.py",
            _RUNNER_OPEN.format(alias=" as open_it") + "def f(c):\n    return open_it(c)\n",
        ),
        (
            "runner/cli/new.py",
            "from winter_fleet.foundation.store import engine\ndef f(c):\n    return engine.create_engine_from_url(c)\n",
        ),
        ("runner/cli/new.py", "import sqlalchemy\ndef f(c):\n    return sqlalchemy.create_engine(c)\n"),
        ("runner/runtime.py", _RUNNER_OPEN.format(alias="") + "def f(c):\n    return create_engine_from_url(c)\n"),
    ],
)
def test_runner_store_wiring_catches_an_engine_open(tmp_path: Path, relative: str, source: str) -> None:
    src = tmp_path / "winter_fleet"
    path = src / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source)
    assert _runner_store_wiring_breaches(src)


def test_runner_store_wiring_passes_an_open_outside_the_runner_cli_and_runtime(tmp_path: Path) -> None:
    src = tmp_path / "winter_fleet"
    other = src / "runner/composition.py"
    other.parent.mkdir(parents=True)
    other.write_text(_RUNNER_OPEN.format(alias="") + "def f(c):\n    return create_engine_from_url(c)\n")
    assert _runner_store_wiring_breaches(src) == []


def test_hub_store_wiring_goes_through_composition() -> None:
    assert not (breaches := _hub_store_wiring_breaches(_SRC_DIR)), breaches
    assert not (acquired := _registered_store_acquisitions(_SRC_DIR)), acquired


@pytest.mark.parametrize(
    ("relative", "source"),
    [
        (
            "hub/composition.py",
            "from winter_fleet.hub.store.errors import HubStoreConnections\n"
            "def built(engine: Engine) -> HubStoreConnections:\n    return HubStoreConnections(engine, errors)\n"
            "def register(registry):\n    registry.factory(built, lifetime=PROCESS)\n",
        ),
        (
            "hub/process_root.py",
            "from winter_fleet.hub.composition import open_hub_store\n"
            "def opened(url: str) -> Engine:\n    return open_hub_store(url)[0]\n"
            "def register(registry):\n    registry.resource(opened, lifetime=PROCESS)\n",
        ),
        ("hub/store/wiring.py", "import sqlalchemy\nsqlalchemy.create_engine(url)\n"),
    ],
)
def test_hub_store_wiring_catches_a_registered_store_acquisition(tmp_path: Path, relative: str, source: str) -> None:
    src = tmp_path / "winter_fleet"
    path = src / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source)
    assert _registered_store_acquisitions(src)


_PLANTED_PROVIDERS = "runner/store/internal/host_infrastructure.py"
_PLANTED_REGISTRARS = (
    "from winter_fleet.runner.store.internal.host_infrastructure import open_engine, connections as unbound\n"
    "def register(registry):\n    registry.resource(open_engine, lifetime=x)\n    registry.factory(unbound, lifetime=x)\n",
    "from winter_fleet.runner.store.internal import host_infrastructure as infra\n"
    "def register(registry):\n    registry.resource(infra.open_engine, lifetime=x)\n"
    "    registry.factory(infra.connections, lifetime=x)\n",
)


def _plant_cross_module_registration(tmp_path: Path, registrar: str, providers: str) -> list[str]:
    src = tmp_path / "winter_fleet"
    (src / _PLANTED_PROVIDERS).parent.mkdir(parents=True)
    (src / _PLANTED_PROVIDERS).write_text(_RUNNER_OPEN.format(alias="") + providers)
    (src / "runner" / "host_root.py").write_text(registrar)
    return _registered_store_acquisitions(src)


@pytest.mark.parametrize("registrar", _PLANTED_REGISTRARS, ids=["by-name", "by-module"])
def test_store_acquisition_check_follows_a_registration_into_another_module(tmp_path: Path, registrar: str) -> None:
    providers = "def connections(url):\n    return create_engine_from_url(url)\n"
    assert _plant_cross_module_registration(tmp_path, registrar, providers)


@pytest.mark.parametrize("registrar", _PLANTED_REGISTRARS, ids=["by-name", "by-module"])
def test_store_acquisition_check_admits_the_engine_resource_opening_its_engine(tmp_path: Path, registrar: str) -> None:
    providers = "def open_engine(config):\n    yield create_engine_from_url(config)\n"
    assert _plant_cross_module_registration(tmp_path, registrar, providers) == []


def test_hub_store_wiring_passes_a_registered_builder_over_borrowed_connections(tmp_path: Path) -> None:
    src = tmp_path / "winter_fleet"
    path = src / "hub/composition.py"
    path.parent.mkdir(parents=True)
    path.write_text(
        "from winter_fleet.hub.composition import open_hub_store\n"
        "def reads(connections: C) -> Reads:\n    return Reads(connections)\n"
        "def register(registry):\n    registry.factory(reads, lifetime=PROCESS)\n"
        "def offline(url):\n    return open_hub_store(url)\n"
    )
    assert _registered_store_acquisitions(src) == []


@pytest.mark.parametrize(
    ("relative", "source"),
    [
        ("hub/cli/runtime.py", "from winter_fleet.hub.store.errors import HubStoreConnections as C\nC(e, errors)\n"),
        (
            "hub/cli/local_root.py",
            "import winter_fleet.hub.store.errors as errors\nerrors.HubStoreConnections(e, err)\n",
        ),
        (
            "hub/app.py",
            "from winter_fleet.foundation.store.engine import create_engine_from_url as open_engine\nopen_engine(url)\n",
        ),
        ("hub/cli/local_root.py", "import sqlalchemy as sa\nsa.create_engine(url)\n"),
        ("hub/cli/runtime.py", "from winter_fleet.hub.composition import open_hub_engine as open_it\nopen_it(url)\n"),
        ("hub/cli/runtime.py", "import winter_fleet.hub.composition as c\nc.connections_for_engine(engine)\n"),
        (
            "hub/app.py",
            "from .composition import open_hub_store as acquire\ndef build_hosted_app():\n    acquire(url)\n",
        ),
        (
            "hub/cli/runtime.py",
            "from winter_fleet.hub.composition import open_hub_store as acquire\nacquire(url)\nacquire(url)\n",
        ),
    ],
)
def test_hub_store_wiring_catches_bypasses(tmp_path: Path, relative: str, source: str) -> None:
    src = tmp_path / "winter_fleet"
    path = src / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source)
    assert _hub_store_wiring_breaches(src)


def test_hub_store_wiring_catches_duplicate_connections_with_aliases(tmp_path: Path) -> None:
    src = tmp_path / "winter_fleet"
    path = src / "hub/composition.py"
    path.parent.mkdir(parents=True)
    path.write_text(
        "from winter_fleet.hub.store.errors import HubStoreConnections as C\n"
        "from .store import errors as store_errors\nC(e, err)\nstore_errors.HubStoreConnections(e, err)\n"
    )
    assert _hub_store_wiring_breaches(src)


def test_blizzard_constructions_resolve_aliases_and_qualified_names(tmp_path: Path) -> None:
    src = tmp_path / "winter_fleet"
    path = src / "hub/composition.py"
    path.parent.mkdir(parents=True)
    path.write_text(
        "from winter_fleet.hub.store.errors import HubStoreConnections as C\n"
        "from .store import errors as store_errors\nC(e, err)\nstore_errors.HubStoreConnections(e, err)\n"
    )
    assert _canonical_blizzard_constructions(path, src) == [(_HUB_CONNECTIONS_TARGET, 3), (_HUB_CONNECTIONS_TARGET, 4)]


def test_hub_store_wiring_admits_independent_roots(tmp_path: Path) -> None:
    src = tmp_path / "winter_fleet"
    for relative, source in {
        "hub/composition.py": "from .store.errors import HubStoreConnections\n"
        "from winter_fleet.foundation.store.engine import create_engine_from_url\n"
        "e = create_engine_from_url(url)\nconnections = HubStoreConnections(e, errors)\n"
        "def open_hub_store(url): ...\nopen_hub_store(url)\n",
        "hub/cli/runtime.py": "from winter_fleet.hub.composition import open_hub_store\nopen_hub_store(url)\n",
        "hub/cli/local_root.py": "from winter_fleet.hub.composition import open_hub_store\nopen_hub_store(url)\n",
    }.items():
        path = src / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
    assert _hub_store_wiring_breaches(src) == []


#: What the runner's composition root builds once, so the served app never builds a second, private copy.
_ROOT_BUILT_COLLABORATORS = frozenset(
    {
        "SpanRateLimiter",
        "ReceiverCounter",
        "ReceiverBounds",
        "RunnerIdentityHolder",
        "DisabledPlatformTracing",
        "DisabledReceivedTelemetryExport",
        "TelemetryReceiver",
    }
)


def test_the_runner_app_builds_no_collaborator_the_composition_root_builds() -> None:
    """bzh:dependency-injection: ``create_app`` takes the receiver, handle and identity the process
    graph built, and falls back to none of them."""
    built = {name for name, _ in _blizzard_constructions(_RUNNER_DIR / "app.py")}
    assert not built & _ROOT_BUILT_COLLABORATORS, f"runner/app.py builds {sorted(built & _ROOT_BUILT_COLLABORATORS)}"


def _is_attribute(node: ast.expr, name: str) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == name


def _app_state_reads(api: Path, bridge: Path) -> list[str]:
    """Each ``app.state`` access in a module anywhere under ``api`` but ``bridge``, relative to ``api``'s parent."""
    return [
        f"{path.relative_to(api.parent)}:{node.lineno}"
        for path in sorted(api.rglob("*.py"))
        if path != bridge
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path)))
        if isinstance(node, ast.Attribute)
        and node.attr == "state"
        and ((isinstance(node.value, ast.Name) and node.value.id == "app") or _is_attribute(node.value, "app"))
    ]


def test_only_the_runner_wiring_reads_app_state_under_runner_api() -> None:
    """bzh:dependency-injection: a runner route resolves what it needs from the container, and only the read
    functions in ``src/winter_fleet/runner/api/wiring.py`` read the lifecycle and bridge slots on ``app.state``; no other
    module anywhere under ``runner/api/`` reads it."""
    reads = _app_state_reads(_RUNNER_DIR / "api", _RUNNER_DIR / "api" / "wiring.py")
    assert not reads, f"read app.state outside runner/api/wiring.py: {reads}"


def test_only_the_hub_resolution_bridge_reads_app_state_under_hub_api() -> None:
    """bzh:dependency-injection: a hub route resolves what it needs from the container, and only the request bridge
    ``src/winter_fleet/hub/api/resolution.py`` reads the slots on ``app.state``; no other module under ``hub/api/`` does."""
    reads = _app_state_reads(_HUB_DIR / "api", _HUB_DIR / "api" / "resolution.py")
    assert not reads, f"read app.state outside hub/api/resolution.py: {reads}"


def test_the_app_state_rules_fail_a_planted_read_in_a_nested_api_subpackage(tmp_path: Path) -> None:
    for area, bridge in (("runner", "wiring.py"), ("hub", "resolution.py")):
        api = tmp_path / area / "api"
        (api / "nested").mkdir(parents=True)
        (api / bridge).write_text("def bridge(request):\n    return request.app.state.shutdown\n")
        (api / "nested" / "planted.py").write_text("def route(request):\n    return request.app.state.clock\n")

        assert _app_state_reads(api, api / bridge) == ["api/nested/planted.py:2"]


def _loaded_after_importing(module: str) -> set[str]:
    code = f"import sys, json; import {module}; print(json.dumps(sorted(sys.modules)))"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    return set(json.loads(result.stdout))


def test_a_worker_verb_loads_no_opentelemetry() -> None:
    """A worker verb is a short-lived process that must not pay for the OpenTelemetry SDK."""
    loaded = loaded_after_running(
        ["runner", "chunk", "--help"],
        {
            "BLIZZARD_TRACEPARENT": "00-" + "1" * 32 + "-" + "2" * 16 + "-01",
            "BLIZZARD_RUNNER_URL": "http://127.0.0.1:1",
        },
    )
    heavy = sorted(m for m in loaded if m.split(".")[0] == "opentelemetry")
    assert not heavy, (
        f"a worker verb loaded {len(heavy)} opentelemetry modules, first {heavy[:3]}. Command modules "
        "load on demand through the lazy registries in winter_fleet.cli.main and winter_fleet.runner.cli "
        "(winter_fleet.cli.lazy_group.LazyGroup): register a new verb there by 'module:attribute' and keep "
        "its module free of module-level imports of the hub, fastapi, or telemetry stacks"
    )


def _adapter_modules_beyond_sections(loaded: set[str]) -> list[str]:
    """Every loaded harness adapter module other than an adapter package and its ``section`` module."""
    adapters = tuple(f"winter_fleet.runner.harness.{name}" for name in _ADAPTER_PACKAGES)
    return sorted(
        module
        for module in loaded
        if any(module.startswith(f"{adapter}.") for adapter in adapters)
        and module not in {f"{adapter}.section" for adapter in adapters}
    )


@pytest.mark.parametrize(
    "load",
    [
        lambda: _loaded_after_importing("winter_fleet.runner.cli.worker"),
        lambda: loaded_after_running(["runner", "heartbeat", "--help"]),
    ],
    ids=["hook-entry-point", "heartbeat-verb"],
)
def test_a_worker_hook_loads_no_harness_adapter_beyond_its_section(load: Callable[[], set[str]]) -> None:
    """The per-tool-call ``heartbeat`` and ``session-end`` hooks load no adapter's declaration graph, whatever
    they reach of ``src/winter_fleet/runner/harness/wiring.py`` (``bzh:pluggable-seams``)."""
    loaded = load()
    adapters = _adapter_modules_beyond_sections(loaded)
    assert not adapters, (
        f"a worker hook loaded {len(adapters)} harness adapter modules, first {adapters[:3]}: keep "
        "harness/wiring.py's module-level imports to each adapter's section module and resolve a "
        "declaration through harness_catalog()"
    )


def test_the_adapter_module_filter_keeps_only_what_lies_beyond_a_section() -> None:
    loaded = {
        "winter_fleet.runner.harness.claude_code",
        "winter_fleet.runner.harness.claude_code.section",
        "winter_fleet.runner.harness.opencode.section",
        "winter_fleet.runner.harness.opencode.compatibility.probe",
        "winter_fleet.runner.harness.claude_code.declaration",
        "winter_fleet.runner.harness.wiring",
    }
    assert _adapter_modules_beyond_sections(loaded) == [
        "winter_fleet.runner.harness.claude_code.declaration",
        "winter_fleet.runner.harness.opencode.compatibility.probe",
    ]


def test_a_hub_client_verb_loads_no_opentelemetry() -> None:
    """A hub client verb is a short-lived process that must not pay for the hub's app or its SDK."""
    loaded = loaded_after_running(["hub", "chunk", "list", "--hub-url", "http://127.0.0.1:1"])
    heavy = sorted(m for m in loaded if m.split(".")[0] == "opentelemetry")
    assert not heavy, (
        f"a hub client verb loaded {len(heavy)} opentelemetry modules, first {heavy[:3]}. Command modules "
        "load on demand through the lazy registry in winter_fleet.hub.cli (winter_fleet.cli.lazy_group.LazyGroup): "
        "register a new verb there by 'module:attribute' and keep a client verb's module free of "
        "module-level imports of the hub app, fastapi, or telemetry stacks"
    )


def test_an_operator_trace_loads_no_opentelemetry_and_an_untraced_command_no_emitter() -> None:
    """The operator span is hand-built OTLP/JSON: sending it never loads the SDK, and a command
    with no endpoint configured never loads the emitter."""
    argv = ["hub", "chunk", "list", "--hub-url", "http://127.0.0.1:1"]
    traced = loaded_after_running(argv, {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:1"})
    untraced = loaded_after_running(argv, {"OTEL_EXPORTER_OTLP_ENDPOINT": ""})
    heavy = sorted(m for m in traced if m.split(".")[0] == "opentelemetry")
    assert not heavy, f"an operator trace loaded {len(heavy)} opentelemetry modules, first {heavy[:3]}"
    assert "winter_fleet.foundation.cli_spans" in traced
    assert "winter_fleet.foundation.cli_spans" not in untraced


def test_trace_ids_load_no_driver_or_hub_store() -> None:
    """The runner imports the id derivation, so it loads nothing but the standard library and the kernel."""
    loaded = _loaded_after_importing("winter_fleet.foundation.trace_ids")
    heavy = {m for m in loaded if m.split(".")[0] in ("sqlalchemy", "httpx2") or m.startswith("winter_fleet.hub")}
    assert not heavy, heavy


def test_trace_step_rules_load_no_http_driver_or_hub_store() -> None:
    loaded = _loaded_after_importing("winter_fleet.hub.domain.observability.tracing.steps")
    heavy = {m for m in loaded if m.split(".")[0] == "httpx2" or m.startswith("winter_fleet.hub.store")}
    assert not heavy, heavy


def test_trace_assembly_loads_no_http_driver_opentelemetry_or_hub_store() -> None:
    loaded = _loaded_after_importing("winter_fleet.hub.domain.observability.tracing.assembly")
    heavy = {
        m for m in loaded if m.split(".")[0] in ("httpx2", "opentelemetry") or m.startswith("winter_fleet.hub.store")
    }
    assert not heavy, heavy


def test_only_the_trace_bindings_import_opentelemetry() -> None:
    """No daemon installs a global provider or instrumentation: OpenTelemetry is named only by the
    shared OTLP binding, which builds finished spans and calls the exporter directly, and by
    platform tracing, which hands one per-process provider to each instrumentation explicitly."""
    homes = tuple(
        str(path.relative_to(_REPO_ROOT))
        for path in (
            _FOUNDATION_DIR / "trace_export" / "internal",
            _FOUNDATION_DIR / "platform_tracing",
            _RUNNER_DIR / "tracing" / "internal",
        )
    )
    violations = [v for v in _violations(_SRC_DIR, ("opentelemetry",)) if not v.startswith(homes)]
    assert not violations, violations


def test_only_the_parquet_binding_imports_pyarrow() -> None:
    home = str((_HUB_DIR / "egress" / "internal" / "parquet.py").relative_to(_REPO_ROOT))
    violations = [v for v in _violations(_SRC_DIR, ("pyarrow",)) if not v.startswith(home)]
    assert not violations, violations


@pytest.mark.parametrize(
    "module", ["winter_fleet.hub.egress", "winter_fleet.hub.egress.factory", "winter_fleet.hub.app"]
)
def test_importing_the_egress_package_or_the_hub_loads_no_pyarrow(module: str) -> None:
    loaded = _loaded_after_importing(module)
    assert not {m for m in loaded if m.split(".")[0] == "pyarrow"}


def test_the_trace_sweep_and_cursor_import_no_store_or_opentelemetry() -> None:
    tracing = _HUB_DIR / "domain" / "observability" / "tracing"
    runner_tracing = _RUNNER_DIR / "tracing"
    shared_cursor = _FOUNDATION_DIR / "trace_export" / "cursor.py"
    paths = (tracing / "sweep.py", tracing / "cursor.py", shared_cursor, *sorted(runner_tracing.glob("*.py")))
    violations = [
        f"{path.relative_to(_REPO_ROOT)} imports {module}"
        for path in paths
        for module in sorted(_imported_modules(path))
        if module.split(".")[0] in ("opentelemetry", "sqlalchemy")
        or module.startswith(("winter_fleet.hub.store", "winter_fleet.runner.store"))
    ]
    assert not violations, violations


def test_the_egress_sweep_imports_no_store_filesystem_or_format_library() -> None:
    domain = _HUB_DIR / "domain" / "observability" / "egress"
    violations = [
        f"{path.relative_to(_REPO_ROOT)} imports {module}"
        for path in sorted(domain.glob("*.py"))
        for module in sorted(_imported_modules(path))
        # `src/winter_fleet/foundation/trace_export/config.py` only declares the export's directory as a `Path` value; it never touches the filesystem.
        if module.split(".")[0] in ("opentelemetry", "sqlalchemy", "pyarrow", "gzip", "os", "shutil")
        or (module == "pathlib" and path.name != "config.py")
        or module.startswith(
            ("winter_fleet.hub.store", "winter_fleet.hub.egress.internal", "winter_fleet.hub.egress.factory")
        )
    ]
    assert not violations, violations


def test_only_the_composition_root_builds_an_egress_writer() -> None:
    """Nothing in the fleet's path constructs or calls the writer: the factory and the file bindings are
    named by the composition roots and the egress package's own wiring alone, and the sweep sees only the
    ``IEgressWriter`` seam."""
    homes = (
        str((_HUB_DIR / "composition.py").relative_to(_REPO_ROOT)),
        str((_HUB_DIR / "process_root.py").relative_to(_REPO_ROOT)),
        str((_HUB_DIR / "egress").relative_to(_REPO_ROOT)),
    )
    violations = [
        v
        for v in _violations(_SRC_DIR, ("winter_fleet.hub.egress.factory", "winter_fleet.hub.egress.internal"))
        if not v.startswith(homes)
    ]
    assert not violations, violations
    callers = [v for v in _violations(_SRC_DIR, ("winter_fleet.hub.egress",)) if not v.startswith(homes)]
    assert not callers, callers


def test_the_domain_imports_no_outer_hub_package() -> None:
    """``bzh:dependency-inversion``: an inner concept owns the ports and vocabulary it consumes — nothing under
    ``hub/domain`` reaches the egress or work-source packages, which implement domain ports instead."""
    assert not _violations(_HUB_DIR / "domain", ("winter_fleet.hub.egress", "winter_fleet.hub.work_sources"))


_SECRET_PLAINTEXT_NAMES = frozenset({"SecretValue", "RevealedSecret", "ISecretReader", "ISealedSecretRepository"})
_REQUEST_PLANE_DIRS = (_HUB_DIR / "api", _HUB_DIR / "cli", _WIRE_DIR)


def _secret_plaintext_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(), filename=str(path))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            found.extend(a.name for a in node.names if a.name in _SECRET_PLAINTEXT_NAMES)
        elif isinstance(node, ast.Import):
            found.extend(a.name for a in node.names if a.name.rsplit(".", 1)[-1] in _SECRET_PLAINTEXT_NAMES)
    return found


def test_no_request_plane_module_imports_the_secret_plaintext_seams() -> None:
    """``bzh:secret-write-only``: a stored value is revealed only through ``ISecretReader``
    into the objects that call external systems — never on a route, a CLI verb, or a wire model."""
    violations = {
        str(path.relative_to(_REPO_ROOT)): names
        for directory in _REQUEST_PLANE_DIRS
        for path in _production_files(directory)
        if (names := _secret_plaintext_imports(path))
    }
    assert not violations, f"api/, cli/, and wire/ must not import the secret plaintext seams: {violations}"


def test_secret_plaintext_guard_catches_every_import_form(tmp_path: Path) -> None:
    for statement in (
        "from winter_fleet.hub.domain.config.secrets import SecretValue",
        "from winter_fleet.hub.domain.config.secrets import ISecretReader as Reader",
        "from winter_fleet.hub.domain.config.secrets import ISealedSecretRepository",
        "import winter_fleet.hub.domain.config.secrets.SecretValue",
    ):
        module = tmp_path / "m.py"
        module.write_text(statement + "\n")
        assert _secret_plaintext_imports(module), statement


#: Where a stored secret may be revealed: the forge authorization boundary's implementation.
_REVEAL_HOME = _HUB_DIR / "forge" / "internal"
#: The reader's own definitions — its seam and its store adapter — which declare ``reveal`` rather than call it.
_REVEAL_DEFINITIONS = frozenset({_HUB_DIR / "domain" / "config" / "secrets.py", _HUB_DIR / "secrets" / "__init__.py"})


def _reveal_calls(src_root: Path, *, home: Path, exempt: frozenset[Path]) -> list[str]:
    """Every ``.reveal(`` call under ``src_root`` outside ``home`` and the ``exempt`` definition modules."""
    violations: list[str] = []
    for path in _production_files(src_root):
        if path.is_relative_to(home) or path in exempt:
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        violations.extend(
            f"{path.relative_to(src_root).as_posix()}:{node.lineno}"
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "reveal"
        )
    return violations


def test_only_the_forge_authorization_boundary_reveals_a_secret() -> None:
    """``bzh:secret-write-only``: a stored value is revealed only by the forge authorization boundary, under
    ``hub/forge/internal/``; landing and ingestion authenticate through the authorization it builds."""
    violations = _reveal_calls(_SRC_DIR, home=_REVEAL_HOME, exempt=_REVEAL_DEFINITIONS)
    assert not violations, f"only hub/forge/internal/ may call ISecretReader.reveal: {violations}"


@pytest.mark.parametrize(
    ("rel", "flagged"),
    [
        ("hub/work_sources/internal/factory.py", True),
        ("hub/forge/registry.py", True),
        ("hub/forge/internal/authorizations.py", False),
    ],
)
def test_the_reveal_guard_flags_a_call_outside_the_boundary(tmp_path: Path, rel: str, flagged: bool) -> None:
    module = tmp_path / rel
    module.parent.mkdir(parents=True)
    module.write_text("def build(secrets, name):\n    return secrets.reveal(name).expose()\n")

    found = _reveal_calls(tmp_path, home=tmp_path / "hub" / "forge" / "internal", exempt=frozenset())

    assert found == ([f"{rel}:2"] if flagged else [])


_CONFIGURED_WRITE_NAMES = frozenset(
    {
        "IWriteSecretRepository",
        "IWriteWorkSourceRepository",
        "IWriteRepositoryRecordRepository",
        "IWriteForgeRepository",
        "IWriteCredentialRepository",
    }
)
_CONFIGURED_WRITE_HOMES = frozenset(
    {
        _HUB_DIR / "domain" / "config" / "authoring.py",
        _HUB_DIR / "domain" / "config" / "forges.py",
        _HUB_DIR / "domain" / "config" / "credentials.py",
        _HUB_DIR / "domain" / "config" / "credential_bindings.py",
        _HUB_DIR / "domain" / "config" / "work_sources.py",
        _HUB_DIR / "domain" / "config" / "repositories.py",
        _HUB_DIR / "domain" / "config" / "secrets.py",
        _HUB_DIR / "domain" / "config" / "wiring.py",
        _HUB_DIR / "composition.py",
    }
)


def _configured_write_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(), filename=str(path))
    return [
        a.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for a in node.names
        if a.name in _CONFIGURED_WRITE_NAMES
    ]


def _configured_write_holders(root: Path, *, exempt: frozenset[Path]) -> dict[str, list[str]]:
    return {
        str(path.relative_to(_REPO_ROOT)): names
        for path in _production_files(root)
        if path not in exempt and "store/internal" not in path.as_posix() and (names := _configured_write_imports(path))
    }


def test_only_config_authoring_holds_a_configured_write_repository() -> None:
    """``bzh:controller-read-only``: a configured record is written through ``ConfigAuthoring``
    alone, so every write appends its change row. The adapters and the composition root
    that wire them are the only other places the write Protocols are named."""
    violations = _configured_write_holders(_SRC_DIR, exempt=_CONFIGURED_WRITE_HOMES)
    assert not violations, f"only ConfigAuthoring may name a configured write repository: {violations}"


def test_configured_write_guard_catches_a_second_holder(tmp_path: Path) -> None:
    for statement in (
        "from winter_fleet.hub.domain.config.work_sources import IWriteWorkSourceRepository",
        "from winter_fleet.hub.domain.config.repositories import IWriteRepositoryRecordRepository",
        "from winter_fleet.hub.domain.config.secrets import IWriteSecretRepository as Writer",
    ):
        module = tmp_path / "rogue.py"
        module.write_text(statement + "\n")
        assert _configured_write_imports(module), statement


# Data roles (``bzh:data-roles``). Every check reads source only — no scanned module is imported.

_ROLE_MARKERS = frozenset({"domain_model", "dto", "adapter_model", "collaborator"})
_ROLES_MODULE = "winter_fleet.foundation.roles"
_PORT_NAME = re.compile(r"^I[A-Z]")
_EXCEPTION_NAMES = frozenset(
    name for name, value in vars(builtins).items() if isinstance(value, type) and issubclass(value, BaseException)
)
_ENUM_BASES = frozenset({"Enum", "IntEnum", "StrEnum", "Flag", "IntFlag", "ReprEnum"})
_PYDANTIC_BASES = frozenset({"BaseModel", "RootModel", "BaseSettings"})
_FUNCTIONAL_DATA_CLASSES = frozenset({"NamedTuple", "namedtuple", "make_dataclass"})
#: Concrete infrastructure-handle packages: the framework and driver imports ``bzh:domain-core`` bars.
_DRIVER_PACKAGES = frozenset(_DOMAIN_CORE_FORBIDDEN)
_DIRECT_WRAPPERS = frozenset({"Optional", "Union", "Annotated", "InitVar", "Final"})
_PROPERTY_DECORATORS = frozenset({"property", "cached_property"})
_CONSTRUCTOR_DUNDERS = frozenset({"__init__", "__new__", "__post_init__"})
#: The app boundary, relative to the source root: the packages where the app meets the outside.
_APP_BOUNDARY = tuple(Path(p) for p in ("wire", "hub/api", "hub/cli", "runner/api", "runner/cli", "cli"))
#: The adapters that send or receive the ``wire/`` contract itself: the runner's hub client, the
#: two daemons' SSE brokers, and the runner's read-back of its own shipped transcript segments.
_WIRE_ADAPTERS = tuple(
    Path(p)
    for p in (
        "runner/hub",
        "hub/events/broker.py",
        "runner/events/broker.py",
        "runner/transcripts/internal/http_archived_transcript_repository.py",
        "runner/transcripts/internal/segment_projection.py",
    )
)


def _terminal(expr: ast.AST | None) -> str | None:
    """The last dotted name an expression spells, through any subscript or call."""
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        return expr.attr
    if isinstance(expr, ast.Subscript):
        return _terminal(expr.value)
    if isinstance(expr, ast.Call):
        return _terminal(expr.func)
    return None


def _annotation(expr: ast.AST | None) -> ast.AST | None:
    """An annotation with its string (forward-reference) form parsed back into an expression."""
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        try:
            return ast.parse(expr.value, mode="eval").body
        except SyntaxError:
            return None
    return expr


def _subscript_args(node: ast.Subscript) -> list[ast.expr]:
    return list(node.slice.elts) if isinstance(node.slice, ast.Tuple) else [node.slice]


def _direct_types(expr: ast.AST | None) -> Iterator[str]:
    """The type names an annotation *is*: itself, or an arm of a union, ``Optional``,
    ``Annotated``, ``InitVar``, or ``Final`` — never a name nested in a container's arguments.
    A dotted name counts both bare and dotted."""
    node = _annotation(expr)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        yield from _direct_types(node.left)
        yield from _direct_types(node.right)
    elif isinstance(node, ast.Subscript) and _terminal(node.value) in _DIRECT_WRAPPERS:
        args = _subscript_args(node)
        for arg in args[:1] if _terminal(node.value) == "Annotated" else args:
            yield from _direct_types(arg)
    elif isinstance(node, ast.Name):
        yield node.id
    elif isinstance(node, ast.Attribute):
        yield node.attr
        yield ast.unparse(node)


def _mentioned_types(expr: ast.AST | None, aliases: Mapping[str, list[ast.expr]]) -> set[str]:
    """Every type name an annotation mentions at any depth — generic arguments, unions, and
    string forms included, ``Literal`` values and ``Annotated`` metadata excluded — with
    module-level type aliases expanded by name. A dotted name counts both bare and dotted."""
    names: set[str] = set()
    stack: list[ast.AST | None] = [expr]
    while stack:
        node = _annotation(stack.pop())
        if node is None:
            continue
        if isinstance(node, ast.Subscript) and _terminal(node.value) in ("Literal", "Annotated"):
            if _terminal(node.value) == "Annotated":
                stack.append(_subscript_args(node)[0])
            continue
        if isinstance(node, ast.Attribute):
            names.add(ast.unparse(node))
        if isinstance(node, ast.Name | ast.Attribute):
            name = node.id if isinstance(node, ast.Name) else node.attr
            if name not in names:
                names.add(name)
                stack.extend(aliases.get(name, ()))
            continue
        stack.extend(ast.iter_child_nodes(node))
    return names


def _absolute_module(path: Path, src_root: Path, node: ast.ImportFrom) -> str:
    if not node.level:
        return node.module or ""
    package = list(path.relative_to(src_root.parent).with_suffix("").parts)[:-1]
    base = package[: len(package) - (node.level - 1)]
    return ".".join([*base, *(node.module.split(".") if node.module else [])])


def _marker_bindings(path: Path, src_root: Path, tree: ast.Module) -> tuple[dict[str, str], set[str]]:
    """The module-level names bound to a role marker imported from ``winter_fleet.foundation.roles``,
    and the dotted spellings bound to that module — in statement order, so a later rebinding of a
    marker's name (a local ``def dto``, an import from elsewhere) unbinds it."""
    markers: dict[str, str] = {}
    modules: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            source = _absolute_module(path, src_root, node)
            for alias in node.names:
                local = alias.asname or alias.name
                markers.pop(local, None)
                if source == _ROLES_MODULE and alias.name in _ROLE_MARKERS:
                    markers[local] = alias.name
                elif f"{source}.{alias.name}" == _ROLES_MODULE:
                    modules.add(local)
        elif isinstance(node, ast.Import):
            modules.update(alias.asname or alias.name for alias in node.names if alias.name == _ROLES_MODULE)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            markers.pop(node.name, None)
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if isinstance(target, ast.Name):
                    markers.pop(target.id, None)
    return markers, modules


@dataclass(frozen=True)
class _ClassSite:
    path: Path
    node: ast.ClassDef
    markers: tuple[str, ...]

    @property
    def bases(self) -> list[str]:
        return [name for base in self.node.bases if (name := _terminal(base)) is not None]

    @property
    def is_data(self) -> bool:
        decorated = any(_terminal(d) == "dataclass" for d in self.node.decorator_list)
        return decorated or "NamedTuple" in self.bases


@dataclass(frozen=True)
class _Param:
    name: str
    annotation: ast.expr | None
    required: bool


def _field_param(item: ast.AnnAssign) -> _Param | None:
    """A data-class field as a constructor parameter: required unless it has a default, a
    default factory, or ``init=False``. ``ClassVar`` and ``KW_ONLY`` declare no field."""
    if not isinstance(item.target, ast.Name) or _terminal(_annotation(item.annotation)) in ("ClassVar", "KW_ONLY"):
        return None
    value = item.value
    if value is None:
        required = True
    elif isinstance(value, ast.Call) and _terminal(value.func) == "field":
        keywords = {k.arg: k.value for k in value.keywords}
        init = keywords.get("init")
        init_false = isinstance(init, ast.Constant) and init.value is False
        required = not init_false and "default" not in keywords and "default_factory" not in keywords
    else:
        required = False
    return _Param(item.target.id, item.annotation, required)


def _self_reads(node: ast.ClassDef) -> set[str]:
    """The attribute names the class's own methods read off ``self``."""
    return {
        sub.attr
        for item in node.body
        if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef)
        for sub in ast.walk(item)
        if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name) and sub.value.id == "self"
    }


class _RoleScan:
    """Every class under one source root, its declared markers, and its inferred role."""

    def __init__(self, src_root: Path) -> None:
        self.src_root = src_root
        self.sites: list[_ClassSite] = []
        self.by_name: dict[str, list[_ClassSite]] = defaultdict(list)
        self.aliases: dict[str, list[ast.expr]] = defaultdict(list)
        self.functional: list[tuple[Path, int, str]] = []
        self.imports: dict[Path, dict[str, tuple[str, str]]] = {}
        self.modules: dict[Path, dict[str, str]] = {}
        self.functions: dict[Path, set[str]] = {}
        for path in _production_files(src_root):
            tree = ast.parse(path.read_text(), filename=str(path))
            names, modules = _marker_bindings(path, src_root, tree)
            self.imports[path] = {
                alias.asname or alias.name: (_absolute_module(path, src_root, node), alias.name)
                for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom)
                for alias in node.names
            }
            self.modules[path] = {
                alias.asname or alias.name.split(".")[0]: alias.name if alias.asname else alias.name.split(".")[0]
                for node in ast.walk(tree)
                if isinstance(node, ast.Import)
                for alias in node.names
            }
            self.functions[path] = {
                node.name for node in tree.body if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
            }
            for node in tree.body:
                if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                    self.aliases[node.targets[0].id].append(node.value)
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
                    if _terminal(node.annotation) == "TypeAlias":
                        self.aliases[node.target.id].append(node.value)
                elif isinstance(node, ast.TypeAlias):
                    self.aliases[node.name.id].append(node.value)
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef):
                    markers = tuple(
                        role for d in node.decorator_list if (role := self._marker_role(d, names, modules)) is not None
                    )
                    site = _ClassSite(path, node, markers)
                    self.sites.append(site)
                    self.by_name[node.name].append(site)
                elif isinstance(node, ast.Call) and _terminal(node.func) in _FUNCTIONAL_DATA_CLASSES:
                    self.functional.append((path, node.lineno, _terminal(node.func) or ""))
                elif isinstance(node, ast.Call) and _terminal(node.func) == "dataclass" and node.args:
                    self.functional.append((path, node.lineno, "dataclass"))
        self.ports = frozenset(
            name
            for name, sites in self.by_name.items()
            if _PORT_NAME.match(name) and any("Protocol" in site.bases for site in sites)
        )
        self.orchestration: set[int] = set()
        changed = True
        while changed:
            changed = False
            for site in self.sites:
                if id(site.node) not in self.orchestration and self._shape_role(site) is None and self._holds(site):
                    self.orchestration.add(id(site.node))
                    changed = True

    @staticmethod
    def _marker_role(decorator: ast.expr, names: Mapping[str, str], modules: set[str]) -> str | None:
        if isinstance(decorator, ast.Name):
            return names.get(decorator.id)
        if isinstance(decorator, ast.Attribute) and decorator.attr in _ROLE_MARKERS:
            return decorator.attr if ast.unparse(decorator.value) in modules else None
        return None

    def _module(self, path: Path) -> str:
        parts = list(path.relative_to(self.src_root.parent).with_suffix("").parts)
        return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)

    def declared(self, name: str, path: Path) -> list[_ClassSite]:
        """The classes ``name`` can mean inside ``path``: its own declaration there, else the one
        in the module it is imported from, else every class of that name under the root."""
        local = [site for site in self.by_name.get(name, []) if site.path == path]
        if local:
            return local
        module, original = self.imports.get(path, {}).get(name, ("", name))
        candidates = self.by_name.get(original, [])
        return [site for site in candidates if self._module(site.path) == module] or candidates

    def _shape_role(self, site: _ClassSite, seen: frozenset[int] = frozenset()) -> str | None:
        """port, error, enum, or pydantic — the roles a class's bases give it. A base declared
        under the root counts only when every class it can mean has the role."""
        if "Protocol" in site.bases:
            return "port"
        for base in site.bases:
            declared = self.declared(base, site.path)
            if declared and id(site.node) not in seen:
                roles = {self._shape_role(other, seen | {id(site.node)}) for other in declared}
                if len(roles) == 1 and (role := roles.pop()) in ("error", "enum", "pydantic"):
                    return role
            elif not declared and (base in _EXCEPTION_NAMES or base.endswith(("Error", "Exception", "Warning"))):
                return "error"
            elif not declared and base in _ENUM_BASES:
                return "enum"
            elif not declared and base in _PYDANTIC_BASES:
                return "pydantic"
        return None

    def inferred_role(self, site: _ClassSite) -> str | None:
        return "orchestration" if id(site.node) in self.orchestration else self._shape_role(site)

    def is_collaborator(self, name: str, path: Path) -> bool:
        """Whether ``name``, spelled in ``path``, is a port (an ``I[A-Z]…`` name a Protocol under
        the root declares), a clock (a name ending in ``Clock``), a driver handle (a type
        imported from a framework or driver package), a class marked ``@collaborator`` or
        inferring orchestration everywhere it can mean, or a Protocol that exposes a
        collaborator."""
        return self._is_collaborator(name, path, frozenset())

    def is_driver(self, name: str, path: Path) -> bool:
        """Whether ``name``, bare or dotted, spells a type imported into ``path`` from a framework
        or driver package."""
        root, _, rest = name.partition(".")
        source = self.modules.get(path, {}).get(root) if rest else None
        if source is None:
            module, original = self.imports.get(path, {}).get(root, ("", ""))
            source = f"{module}.{original}" if rest and module else module
        return source.split(".")[0] in _DRIVER_PACKAGES

    def _is_collaborator(self, name: str, path: Path, seen: frozenset[int]) -> bool:
        if self.is_driver(name, path):
            return True
        if "." in name:
            return False
        if name in self.ports or name.endswith("Clock"):
            return True
        declared = self.declared(name, path)
        if not declared and (targets := self.aliases.get(name)):
            return all(
                isinstance(t, ast.Name) and id(t) not in seen and self._is_collaborator(t.id, path, seen | {id(t)})
                for t in targets
            )
        orchestration = bool(declared) and all(id(site.node) in self.orchestration for site in declared)
        if orchestration or (bool(declared) and all("collaborator" in site.markers for site in declared)):
            return True
        protocols = bool(declared) and all("Protocol" in site.bases for site in declared)
        return protocols and all(self._exposes_collaborator(site, seen) for site in declared)

    def _exposes_collaborator(self, site: _ClassSite, seen: frozenset[int]) -> bool:
        """Whether a Protocol, through an attribute or property of its own or of a Protocol base,
        hands out a collaborator — a narrowed view of a context that holds collaborators."""
        if id(site.node) in seen:
            return False
        seen = seen | {id(site.node)}
        for item in site.node.body:
            if isinstance(item, ast.AnnAssign):
                annotation = item.annotation
            elif isinstance(item, ast.FunctionDef) and any(_terminal(d) == "property" for d in item.decorator_list):
                annotation = item.returns
            else:
                continue
            if any(self._is_collaborator(name, site.path, seen) for name in _direct_types(annotation)):
                return True
        return any(base != "Protocol" and self._is_collaborator(base, site.path, seen) for base in site.bases)

    def params(self, site: _ClassSite, seen: frozenset[int] = frozenset()) -> list[_Param]:
        """A data class's fields, inherited ones first; any other class's ``__init__`` parameters,
        inherited from a base declared under the root when it defines none."""
        seen = seen | {id(site.node)}
        inherited = [
            param
            for base in site.bases
            for other in self.declared(base, site.path)
            if id(other.node) not in seen and other.is_data == site.is_data
            for param in self.params(other, seen)
        ]
        if site.is_data:
            own = [p for item in site.node.body if isinstance(item, ast.AnnAssign) and (p := _field_param(item))]
            return inherited + own
        for item in site.node.body:
            if isinstance(item, ast.FunctionDef) and item.name == "__init__":
                args = item.args
                positional = [*args.posonlyargs, *args.args][1:]
                required = len(positional) - len(args.defaults)
                kwonly = zip(args.kwonlyargs, args.kw_defaults, strict=True)
                return [_Param(a.arg, a.annotation, i < required) for i, a in enumerate(positional)] + [
                    _Param(a.arg, a.annotation, default is None) for a, default in kwonly
                ]
        return inherited

    def _holds(self, site: _ClassSite) -> bool:
        """Whether a class is orchestration: a parameter annotated directly as a collaborator — a
        collaborator nested in a container's type arguments does not count. A data-class field
        counts only when it is required by the constructor, read off ``self`` by the class's own
        methods, or one of a bundle whose every field is a collaborator."""
        params = self.params(site)
        held = [p for p in params if any(self.is_collaborator(n, site.path) for n in _direct_types(p.annotation))]
        if not held or not site.is_data:
            return bool(held)
        reads = _self_reads(site.node)
        return len(held) == len(params) or any(p.required or p.name in reads for p in held)

    def sites_in(self, paths: Iterable[Path] | None) -> list[_ClassSite]:
        wanted = None if paths is None else {p.resolve() for p in paths}
        return [s for s in self.sites if wanted is None or s.path.resolve() in wanted]

    def where(self, site: _ClassSite) -> str:
        return f"{site.path.relative_to(self.src_root.parent.parent)}:{site.node.lineno} {site.node.name}"


@functools.cache
def _role_scan(src_root: Path) -> _RoleScan:
    return _RoleScan(src_root)


def _is_hand_written_record(scan: _RoleScan, site: _ClassSite) -> bool:
    """Whether a class has no decorator and no base, defines ``__init__``, and does nothing beyond it —
    a record written by hand, which the data-role gate cannot read."""
    node = site.node
    constructs = any(isinstance(item, ast.FunctionDef) and item.name == "__init__" for item in node.body)
    return constructs and not node.decorator_list and not node.bases and not _work_methods(scan, site)


def _role_marker_violations(src_root: Path, paths: Iterable[Path] | None = None) -> list[str]:
    """Every data class in ``paths`` (default: all under ``src_root``) without exactly one role
    marker, every marker on a class whose role is inferred or that is no data class, every
    hand-written class that only stores fields, and every data class built by a call, which no
    marker can reach."""
    scan = _role_scan(src_root)
    violations: list[str] = []
    for site in scan.sites_in(paths):
        inferred = scan.inferred_role(site)
        if site.markers and inferred is not None:
            violations.append(f"{scan.where(site)} has the inferred role {inferred} yet carries {list(site.markers)}")
        elif _is_hand_written_record(scan, site):
            violations.append(
                f"{scan.where(site)} is a hand-written class that only stores fields; write it as a @dataclass "
                "carrying its role"
            )
        elif site.markers and not site.is_data:
            violations.append(f"{scan.where(site)} is no @dataclass or NamedTuple yet carries {list(site.markers)}")
        elif site.is_data and inferred is None and len(site.markers) != 1:
            declared = f"carries {list(site.markers)}" if site.markers else "declares no role"
            violations.append(f"{scan.where(site)} {declared}; a data class carries exactly one role marker")
    wanted = None if paths is None else {p.resolve() for p in paths}
    for path, lineno, call in scan.functional:
        if wanted is None or path.resolve() in wanted:
            violations.append(f"{path.relative_to(src_root.parent.parent)}:{lineno} builds a data class with {call}()")
    return violations


def _in_app_boundary(rel: Path) -> bool:
    """Whether a module path relative to the source root sits in an app-boundary package."""
    return any(rel.is_relative_to(package) for package in _APP_BOUNDARY)


def _boundary_violations(src_root: Path, paths: Iterable[Path] | None = None) -> list[str]:
    """Every ``@dto`` or pydantic model in ``paths`` outside the app boundary, and every
    ``@domain_model`` or ``@adapter_model`` inside it."""
    scan = _role_scan(src_root)
    violations: list[str] = []
    for site in scan.sites_in(paths):
        inside = _in_app_boundary(site.path.relative_to(src_root))
        if not inside and "dto" in site.markers:
            violations.append(f"{scan.where(site)} is a @dto outside the app boundary")
        elif not inside and scan.inferred_role(site) == "pydantic":
            violations.append(f"{scan.where(site)} is a pydantic model outside the app boundary")
        elif inside and (core := [m for m in site.markers if m in ("domain_model", "adapter_model")]):
            violations.append(f"{scan.where(site)} is a @{core[0]} inside the app boundary")
    return violations


def _adapter_model_violations(src_root: Path, paths: Iterable[Path] | None = None) -> list[str]:
    """Every Protocol member in ``paths`` whose annotations name an ``@adapter_model`` declared
    anywhere under ``src_root`` — by its own name or an import alias of it."""
    scan = _role_scan(src_root)
    adapter_models = {site.node.name for site in scan.sites if "adapter_model" in site.markers}
    violations: list[str] = []
    for site in scan.sites_in(paths):
        if "Protocol" not in site.bases:
            continue
        for item in site.node.body:
            if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                args = item.args
                every = [*args.posonlyargs, *args.args, *args.kwonlyargs, *filter(None, (args.vararg, args.kwarg))]
                annotations = [a.annotation for a in every] + [item.returns]
                member = item.name
            elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                annotations, member = [item.annotation], item.target.id
            else:
                continue
            mentioned = set[str]().union(*(_mentioned_types(a, scan.aliases) for a in annotations))
            local = scan.imports.get(site.path, {})
            named = {local.get(name, ("", name))[1] for name in mentioned} & adapter_models
            if named:
                violations.append(f"{scan.where(site)}.{member} names @adapter_model {sorted(named)}")
    return violations


def _wire_import_violations(src_root: Path, *, exempt: frozenset[Path]) -> list[str]:
    """Every module under ``src_root`` — outside the app boundary, the wire adapters, and
    ``exempt`` — importing ``winter_fleet.wire``."""
    violations: list[str] = []
    for path in _production_files(src_root):
        rel = path.relative_to(src_root)
        if _in_app_boundary(rel) or any(rel.is_relative_to(a) for a in _WIRE_ADAPTERS) or path in exempt:
            continue
        if any(m == "winter_fleet.wire" or m.startswith("winter_fleet.wire.") for m in _imported_modules(path)):
            violations.append(f"{rel.as_posix()} imports a wire/ model outside the app boundary")
    return violations


def _domain_model_collaborator_violations(src_root: Path, paths: Iterable[Path] | None = None) -> list[str]:
    """Every ``@domain_model`` in ``paths`` with a field — inherited, ``InitVar``, or
    ``init=False`` included — whose annotation mentions a collaborator at any depth, a driver
    handle spelled dotted (``httpx2.Client``) included."""
    scan = _role_scan(src_root)
    violations: list[str] = []
    for site in scan.sites_in(paths):
        if "domain_model" not in site.markers:
            continue
        for param in scan.params(site):
            held = sorted(
                n for n in _mentioned_types(param.annotation, scan.aliases) if scan.is_collaborator(n, site.path)
            )
            if held:
                violations.append(f"{scan.where(site)}.{param.name} holds collaborator {held}")
    return violations


def _work_methods(scan: _RoleScan, site: _ClassSite, seen: frozenset[int] = frozenset()) -> list[str]:
    """The methods and properties a class declares or inherits from a base under the root, bar its
    constructors — what it does rather than how it is built."""
    seen = seen | {id(site.node)}
    own = [
        item.name
        for item in site.node.body
        if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef)
        and _dto_method_kind(site.node.name, item) != "constructor"
    ]
    inherited = [
        name
        for base in site.bases
        for other in scan.declared(base, site.path)
        if id(other.node) not in seen
        for name in _work_methods(scan, other, seen)
    ]
    return own + inherited


def _collaborator_violations(src_root: Path, paths: Iterable[Path] | None = None) -> list[str]:
    """Every ``@collaborator`` in ``paths`` with no method or property beyond its constructors, and
    every data class in ``paths`` named as a clock (``…Clock``) that infers no role yet carries a
    role other than ``@collaborator``."""
    scan = _role_scan(src_root)
    violations: list[str] = []
    for site in scan.sites_in(paths):
        if "collaborator" in site.markers and not _work_methods(scan, site):
            violations.append(f"{scan.where(site)} is a @collaborator with no method beyond its constructors")
        named_clock = site.node.name.endswith("Clock") and site.is_data and scan.inferred_role(site) is None
        if named_clock and site.markers and "collaborator" not in site.markers:
            violations.append(f"{scan.where(site)} is a clock yet carries {list(site.markers)}, not @collaborator")
    return violations


def _mutates_self(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign | ast.AugAssign | ast.AnnAssign | ast.Delete):
            targets = node.targets if isinstance(node, ast.Assign | ast.Delete) else [node.target]
            for target in targets:
                while isinstance(target, ast.Attribute | ast.Subscript):
                    target = target.value
                    if isinstance(target, ast.Name) and target.id == "self":
                        return True
        elif isinstance(node, ast.Call) and ast.unparse(node.func) == "object.__setattr__":
            return True
    return False


def _dto_method_kind(class_name: str, fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    """property: a ``property`` or ``cached_property`` getter. constructor: ``__init__``,
    ``__new__``, ``__post_init__``, or a classmethod or staticmethod whose return annotation is the
    class itself or ``Self`` (or a union arm of one). projection: a plain ``def`` taking only
    ``self``, annotated to return a value, assigning nothing rooted at ``self``."""
    decorators = {_terminal(d) for d in fn.decorator_list}
    if decorators & _PROPERTY_DECORATORS:
        return "property"
    if fn.name in _CONSTRUCTOR_DUNDERS:
        return "constructor"
    if decorators & {"classmethod", "staticmethod"}:
        return "constructor" if set(_direct_types(fn.returns)) & {class_name, "Self"} else None
    args = fn.args
    nullary = len([*args.posonlyargs, *args.args]) == 1 and not (args.kwonlyargs or args.vararg or args.kwarg)
    returns = _annotation(fn.returns)
    valued = returns is not None and not (isinstance(returns, ast.Constant) and returns.value is None)
    pure = isinstance(fn, ast.FunctionDef) and not decorators and not _mutates_self(fn)
    return "projection" if nullary and valued and pure else None


def _binds_method(value: ast.expr | None, functions: set[str]) -> bool:
    """Whether a class-body assignment's value binds a method: a lambda, a ``staticmethod`` or
    ``classmethod`` call, or a function the module declares at top level."""
    if isinstance(value, ast.Lambda):
        return True
    if isinstance(value, ast.Call) and _terminal(value.func) in ("staticmethod", "classmethod"):
        return True
    return isinstance(value, ast.Name) and value.id in functions


def _dto_method_violations(src_root: Path, paths: Iterable[Path] | None = None) -> list[str]:
    """Every method of a ``@dto`` in ``paths`` that is not a constructor, a projection, or a
    property — a ``def`` the DTO test rejects, or any method bound by class-body assignment."""
    scan = _role_scan(src_root)
    violations: list[str] = []
    for site in scan.sites_in(paths):
        if "dto" not in site.markers:
            continue
        for item in site.node.body:
            if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                if _dto_method_kind(site.node.name, item) is None:
                    violations.append(f"{scan.where(site)}.{item.name} is no constructor, projection, or property")
            elif isinstance(item, ast.Assign | ast.AnnAssign) and _binds_method(item.value, scan.functions[site.path]):
                targets = item.targets if isinstance(item, ast.Assign) else [item.target]
                bound = ", ".join(ast.unparse(target) for target in targets)
                violations.append(f"{scan.where(site)}.{bound} binds a method by assignment")
    return violations


def test_every_data_class_declares_exactly_one_role() -> None:
    """Every ``@dataclass`` and ``NamedTuple`` carries exactly one of ``@domain_model``, ``@dto``,
    ``@adapter_model``, ``@collaborator`` — unless its shape infers its role (port, error, enum,
    pydantic, orchestration), which it then never annotates (``bzh:data-roles``)."""
    violations = _role_marker_violations(_SRC_DIR)
    assert not violations, f"data roles — {len(violations)} data class(es) misdeclare a role: {violations}"


def test_a_dto_lives_at_the_app_boundary() -> None:
    """A ``@dto`` or pydantic model is the app's contract with the outside, so it lives in an
    app-boundary package, and a ``@domain_model`` or ``@adapter_model`` never does
    (``bzh:data-roles``)."""
    violations = _boundary_violations(_SRC_DIR)
    assert not violations, f"data roles — {len(violations)} class(es) on the wrong side of the boundary: {violations}"


def test_only_the_boundary_names_a_wire_model() -> None:
    """A ``wire/`` model is named only at the app boundary, by an adapter that sends or receives
    the wire itself, and by a composition root (``bzh:data-roles``)."""
    violations = _wire_import_violations(_SRC_DIR, exempt=_COMPOSITION_ROOTS)
    assert not violations, f"data roles — {len(violations)} wire/ import(s) outside the boundary: {violations}"


def test_an_adapter_model_crosses_no_protocol() -> None:
    """An ``@adapter_model`` is an outside system's format private to its adapter: no Protocol
    member's signature names it (``bzh:data-roles``)."""
    violations = _adapter_model_violations(_SRC_DIR)
    assert not violations, f"data roles — {len(violations)} adapter-model leak(s): {violations}"


def test_a_domain_model_holds_no_collaborator() -> None:
    """A ``@domain_model`` carries rules, not collaborators: no field mentions a port, a clock, a
    driver handle, or a ``@collaborator`` or orchestration class (``bzh:data-roles``)."""
    violations = _domain_model_collaborator_violations(_SRC_DIR)
    assert not violations, f"data roles — {len(violations)} domain-model field(s) hold a collaborator: {violations}"


def test_a_collaborator_does_work_and_every_clock_is_one() -> None:
    """A ``@collaborator`` is a class other code calls to do work, so it has a method or property
    beyond its constructors; a data class named as a clock is one (``bzh:data-roles``)."""
    violations = _collaborator_violations(_SRC_DIR)
    assert not violations, f"data roles — {len(violations)} collaborator(s) misdeclared: {violations}"


@pytest.mark.skipif(
    "MUTANT_UNDER_TEST" in os.environ,
    reason="sweeps the source tree, where mutmut rewrites each dto method's body into a trampoline call that reads "
    "as behavior",
)
def test_a_dto_has_only_constructors_projections_and_properties() -> None:
    """A ``@dto`` is the app's contract with the outside, not a home for rules: its methods are
    constructors, projections, and properties only (``bzh:data-roles``)."""
    violations = _dto_method_violations(_SRC_DIR)
    assert not violations, f"data roles — {len(violations)} dto method(s) carry behavior: {violations}"


_ROLE_FIXTURE_HEADER = """\
from collections.abc import Callable
from dataclasses import InitVar, dataclass, field
from functools import cached_property
from ipaddress import IPv4Network
from typing import Literal, NamedTuple, Optional, Protocol, Self

import httpx2
from sqlalchemy import Connection

from winter_fleet.foundation.roles import adapter_model, collaborator, domain_model, dto
from winter_fleet.ports import AppError, Driver, IClock, IThing, Service, SystemClock
"""

_ROLE_FIXTURE_BASE = {
    "__init__.py": "",
    "foundation/__init__.py": "",
    "foundation/roles.py": "",
    "hub/__init__.py": "",
    "hub/domain/__init__.py": "",
    "hub/store/__init__.py": "",
    "ports.py": (
        "from typing import Protocol\n\n"
        "class IThing(Protocol):\n    def go(self) -> None: ...\n\n"
        "class IClock(Protocol):\n    def now(self) -> float: ...\n\n"
        "class AppError(Exception):\n    pass\n\n"
        "class SystemClock:\n    pass\n\n"
        "class Service:\n    def __init__(self, thing: IThing) -> None:\n        self.thing = thing\n\n"
        "    def run(self) -> None: ...\n\n"
        "from dataclasses import dataclass\nfrom winter_fleet.foundation.roles import collaborator\n\n"
        "@collaborator\n@dataclass\nclass Driver:\n    url: str\n\n    def go(self) -> None: ...\n"
    ),
}


def _plant_roles(tmp_path: Path, files: Mapping[str, str]) -> Path:
    """A ``blizzard`` source tree holding the fixture ports plus ``files``, each under the fixture
    header; the returned root is what every data-role check takes."""
    src = tmp_path / "winter_fleet"
    planted = {
        **_ROLE_FIXTURE_BASE,
        **{rel: _ROLE_FIXTURE_HEADER + textwrap.dedent(text) for rel, text in files.items()},
    }
    for rel, text in planted.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(text)
    # pytest removes a passing test's tmp_path, so a later test can be handed the same path; a scan
    # cached for it would read the tree an earlier test planted there.
    _role_scan.cache_clear()
    return src


@pytest.mark.parametrize(
    "source",
    [
        "@dataclass\nclass Bare:\n    x: int\n",
        "class Pair(NamedTuple):\n    x: int\n",
        "@dto\n@adapter_model\n@dataclass\nclass Doubled:\n    x: int\n",
        "@dto\n@dto\n@dataclass\nclass Twice:\n    x: int\n",
        "@dto\n@dataclass\nclass Failure(AppError):\n    x: int\n",
        "@dto\nclass IPort(Protocol):\n    def go(self) -> None: ...\n",
        "@dto\nclass Plain:\n    pass\n",
        "@dto\n@dataclass\nclass Wired:\n    x: int\n    thing: IThing\n",
        "def dto(cls):\n    return cls\n\n@dto\n@dataclass\nclass Shadowed:\n    x: int\n",
        "Pair = NamedTuple('Pair', [('x', int)])\n",
        "@dataclass\nclass Disguised:\n    x: int\n    thing: IThing | None = None\n",
        "@dataclass\nclass Netted:\n    net: IPv4Network\n",
        "@dataclass\nclass Holder:\n    x: int\n    things: tuple[IThing, ...]\n",
        "class Named(Protocol):\n    @property\n    def slug(self) -> str: ...\n\n@dataclass\nclass Holder:\n    x: int\n    named: Named\n",
        "@dto\n@dataclass\nclass Base:\n    x: int\n\n@dataclass\nclass Child(Base):\n    y: int\n",
        "@dto\n@dataclass\nclass ParseError:\n    x: int\n\n@dataclass\nclass Sub(ParseError):\n    y: int\n",
        "class Late:\n    x: int\n\nLate = dataclass(Late)\n",
        "@dto\n@dataclass\nclass Wired:\n    x: int\n    client: httpx2.Client\n",
        "@domain_model\n@dataclass\nclass Checked:\n    conn: Connection\n",
        "@dto\n@dataclass\nclass Driven:\n    x: int\n    driver: Driver\n",
        "@collaborator\n@dataclass\nclass Held:\n    thing: IThing\n\n    def go(self) -> None: ...\n",
        "class Record:\n    def __init__(self, x: int) -> None:\n        self.x = x\n",
        "@dto\nclass Record:\n    def __init__(self, x: int) -> None:\n        self.x = x\n",
    ],
)
def test_role_marker_check_catches_a_misdeclared_data_class(tmp_path: Path, source: str) -> None:
    violations = _role_marker_violations(_plant_roles(tmp_path, {"hub/domain/mod.py": source}))
    assert len(violations) == 1, violations


@pytest.mark.parametrize(
    "source",
    [
        "@dto\n@dataclass(frozen=True)\nclass Page:\n    x: int\n",
        "@adapter_model\nclass Row(NamedTuple):\n    x: int\n",
        "from winter_fleet.foundation import roles\n\n@roles.domain_model\n@dataclass\nclass Model:\n    x: int\n",
        "import winter_fleet.foundation.roles\n\n@winter_fleet.foundation.roles.dto\n@dataclass\nclass Dotted:\n    x: int\n",
        "from ...foundation.roles import dto as data\n\n@data\n@dataclass\nclass Relative:\n    x: int\n",
        "@dataclass\nclass Failure(AppError):\n    x: int\n",
        "@dataclass\nclass Wired:\n    x: int\n    thing: IThing\n",
        "@dataclass\nclass Timed:\n    x: int\n    clock: SystemClock = field(default_factory=SystemClock)\n\n"
        "    def stamp(self) -> object:\n        return self.clock\n",
        "@dataclass\nclass Bundle:\n    a: IThing | None = None\n    b: Optional[IClock] = None\n",
        "@dataclass\nclass UsesService:\n    x: int\n    service: Service\n",
        "@dataclass\nclass Ctx:\n    thing: IThing\n\n@dataclass\nclass Step:\n    n: int\n    ctx: Ctx\n",
        "@dataclass\nclass Starts:\n    x: int\n    clock: InitVar[IClock]\n",
        "@dataclass\nclass Ctx:\n    thing: IThing\n\n@dataclass\nclass Narrower(Ctx):\n    n: int = 0\n",
        "class StepContext(Protocol):\n    @property\n    def thing(self) -> IThing: ...\n\n"
        "@dataclass\nclass Step:\n    n: int\n    ctx: StepContext\n",
        "class Stores(Protocol):\n    thing: IThing\n\nclass BaseContext(Protocol):\n    stores: Stores\n\n"
        "class StepContext(BaseContext, Protocol): ...\n\n@dataclass\nclass Step:\n    n: int\n    ctx: StepContext\n",
        "@collaborator\n@dataclass\nclass Runner:\n    url: str\n\n    def run(self) -> None: ...\n",
        "@dataclass\nclass Uses:\n    x: int\n    driver: Driver\n",
        "@dataclass\nclass Daemon:\n    verb: str\n    client: httpx2.Client\n",
        "import sqlalchemy as sa\n\n@dataclass\nclass Check:\n    conn: sa.Connection\n",
        "class Worker:\n    def __init__(self, x: int) -> None:\n        self.x = x\n\n    def go(self) -> int:\n        return self.x\n",
        "class Held(AppError):\n    def __init__(self, x: int) -> None:\n        self.x = x\n",
        "def keep(cls):\n    return cls\n\n@keep\nclass Kept:\n    def __init__(self, x: int) -> None:\n        self.x = x\n",
    ],
)
def test_role_marker_check_admits_a_declared_or_inferred_role(tmp_path: Path, source: str) -> None:
    assert _role_marker_violations(_plant_roles(tmp_path, {"hub/domain/mod.py": source})) == []


_ROW_MODEL = "@adapter_model\n@dataclass\nclass NodeRow:\n    x: int\n"
_ROW_IMPORT = "from winter_fleet.hub.store.internal.rows import NodeRow\n\n"


@pytest.mark.parametrize(
    "member",
    [
        "def get(self) -> NodeRow: ...",
        "def put(self, row: NodeRow) -> None: ...",
        "def put(self, *, row: NodeRow) -> None: ...",
        "async def put(self, *rows: NodeRow) -> None: ...",
        "def pairs(self) -> list[tuple[str, NodeRow]]: ...",
        "def find(self) -> 'NodeRow | None': ...",
        "def each(self, fn: Callable[[NodeRow], None]) -> None: ...",
        "def all(self) -> Rows: ...",
        "row: NodeRow",
    ],
)
def test_adapter_model_check_catches_one_in_a_protocol_signature(tmp_path: Path, member: str) -> None:
    protocol = f"{_ROW_IMPORT}Rows = list[NodeRow]\n\nclass IRepo(Protocol):\n    {member}\n"
    src = _plant_roles(tmp_path, {"hub/store/internal/rows.py": _ROW_MODEL, "hub/domain/repo.py": protocol})
    violations = _adapter_model_violations(src)
    assert len(violations) == 1, violations
    assert "IRepo" in violations[0]


def test_adapter_model_check_catches_one_under_an_import_alias(tmp_path: Path) -> None:
    protocol = (
        "from winter_fleet.hub.store.internal.rows import NodeRow as R\n\n"
        "class IRepo(Protocol):\n    def get(self) -> R: ...\n"
    )
    src = _plant_roles(tmp_path, {"hub/store/internal/rows.py": _ROW_MODEL, "hub/domain/repo.py": protocol})
    violations = _adapter_model_violations(src)
    assert len(violations) == 1, violations
    assert "IRepo.get names @adapter_model ['NodeRow']" in violations[0]


def test_adapter_model_check_admits_one_its_adapter_maps_to_a_domain_model(tmp_path: Path) -> None:
    adapter = f"{_ROW_IMPORT}class Adapter:\n    def get(self) -> NodeRow: ...\n"
    protocol = (
        "@domain_model\n@dataclass\nclass Node:\n    x: int\n\n"
        "class IRepo(Protocol):\n    def get(self) -> Node: ...\n    def kind(self) -> Literal['NodeRow']: ...\n"
    )
    src = _plant_roles(
        tmp_path,
        {
            "hub/store/internal/rows.py": _ROW_MODEL,
            "hub/store/internal/adapter.py": adapter,
            "hub/domain/repo.py": protocol,
        },
    )
    assert _adapter_model_violations(src) == []


_PAGE_DTO = "@dto\n@dataclass\nclass Page:\n    x: int\n"
_VIEW_MODEL = "from pydantic import BaseModel\n\nclass View(BaseModel):\n    x: int\n\nclass Sub(View):\n    y: int\n"


@pytest.mark.parametrize(
    ("rel", "source", "expected"),
    [
        ("hub/domain/mod.py", _PAGE_DTO, 1),
        ("runner/hub/client.py", _PAGE_DTO, 1),
        ("client/mod.py", _PAGE_DTO, 1),
        ("hub/domain/mod.py", _VIEW_MODEL, 2),
        ("hub/api/mod.py", "@domain_model\n@dataclass\nclass Model:\n    x: int\n", 1),
        ("wire/mod.py", _ROW_MODEL, 1),
    ],
)
def test_boundary_check_catches_a_class_on_the_wrong_side(tmp_path: Path, rel: str, source: str, expected: int) -> None:
    violations = _boundary_violations(_plant_roles(tmp_path, {rel: source}))
    assert len(violations) == expected, violations


@pytest.mark.parametrize(
    ("rel", "source"),
    [
        ("hub/api/mod.py", _PAGE_DTO),
        ("runner/cli/mod.py", _PAGE_DTO),
        ("cli/mod.py", _PAGE_DTO),
        ("wire/mod.py", _VIEW_MODEL),
        ("hub/domain/mod.py", "@domain_model\n@dataclass\nclass Model:\n    x: int\n"),
        ("hub/store/internal/rows.py", _ROW_MODEL),
        ("runner/harness/claude_code/adapter.py", _ROW_MODEL),
    ],
)
def test_boundary_check_admits_a_class_on_its_own_side(tmp_path: Path, rel: str, source: str) -> None:
    assert _boundary_violations(_plant_roles(tmp_path, {rel: source})) == []


_WIRE_IMPORT = "from winter_fleet.wire.chunk import ChunkView\n"


@pytest.mark.parametrize(
    ("rel", "source"),
    [
        ("hub/domain/mod.py", _WIRE_IMPORT),
        ("runner/leases/mod.py", "import winter_fleet.wire.chunk\n"),
        ("hub/store/internal/mod_store.py", _WIRE_IMPORT),
        ("runner/transcripts/internal/other.py", _WIRE_IMPORT),
    ],
)
def test_wire_import_check_catches_an_importer_outside_the_boundary(tmp_path: Path, rel: str, source: str) -> None:
    violations = _wire_import_violations(_plant_roles(tmp_path, {rel: source}), exempt=frozenset())
    assert violations == [f"{rel} imports a wire/ model outside the app boundary"]


def test_wire_import_check_admits_the_boundary_the_wire_adapters_and_a_root(tmp_path: Path) -> None:
    importers = (
        "hub/api/mod.py",
        "wire/view.py",
        "runner/hub/client.py",
        "hub/events/broker.py",
        "runner/events/broker.py",
        "runner/transcripts/internal/segment_projection.py",
        "hub/app.py",
    )
    src = _plant_roles(tmp_path, dict.fromkeys(importers, _WIRE_IMPORT))
    assert _wire_import_violations(src, exempt=frozenset({src / "hub/app.py"})) == []


@pytest.mark.parametrize(
    "fields",
    [
        "thing: IThing",
        "thing: IThing | None = None",
        "things: list[IThing]",
        "clock: 'IClock'",
        "clock: SystemClock",
        "clock: InitVar[IClock]",
        "thing: IThing = field(init=False)",
        "service: Service",
        "things: Things",
        "client: httpx2.Client | None = None",
        "conns: list[Connection]",
        "drivers: tuple[Driver, ...] = ()",
    ],
)
def test_domain_model_check_catches_a_collaborator_field(tmp_path: Path, fields: str) -> None:
    source = f"Things = dict[str, IThing]\n\n@domain_model\n@dataclass\nclass Model:\n    x: int\n    {fields}\n"
    violations = _domain_model_collaborator_violations(_plant_roles(tmp_path, {"hub/domain/mod.py": source}))
    assert len(violations) == 1, violations


def test_domain_model_check_catches_an_inherited_collaborator_field(tmp_path: Path) -> None:
    source = "@dataclass\nclass Ctx:\n    thing: IThing\n\n@domain_model\n@dataclass\nclass Model(Ctx):\n    x: int\n"
    violations = _domain_model_collaborator_violations(_plant_roles(tmp_path, {"hub/domain/mod.py": source}))
    assert len(violations) == 1, violations
    assert violations[0].endswith("Model.thing holds collaborator ['IThing']")


def test_domain_model_check_admits_data_fields(tmp_path: Path) -> None:
    source = (
        "@domain_model\n@dataclass\nclass Model:\n    x: int\n    net: IPv4Network\n"
        "    kind: Literal['IThing']\n    tags: tuple[str, ...] = ()\n"
    )
    assert _domain_model_collaborator_violations(_plant_roles(tmp_path, {"hub/domain/mod.py": source})) == []


_DTO_PAGE = "@dto\n@dataclass(frozen=True)\nclass Page:\n    x: int\n"


@pytest.mark.parametrize(
    "method",
    [
        "def scaled(self, k: int) -> int:\n    return self.x * k",
        "def touch(self) -> int:\n    object.__setattr__(self, 'x', 1)\n    return 1",
        "def bump(self) -> int:\n    self.x[0] = 1\n    return 1",
        "def log(self) -> None:\n    print(self.x)",
        "def unannotated(self):\n    return self.x",
        "async def fetch(self) -> int:\n    return self.x",
        "@classmethod\ndef count(cls) -> int:\n    return 1",
        "@staticmethod\ndef label() -> str:\n    return 'x'",
        "@x.setter\ndef x(self, value: int) -> None:\n    pass",
        "def __eq__(self, other: object) -> bool:\n    return True",
    ],
)
def test_dto_check_catches_a_behavior_method(tmp_path: Path, method: str) -> None:
    source = _DTO_PAGE + textwrap.indent(method, "    ") + "\n"
    violations = _dto_method_violations(_plant_roles(tmp_path, {"hub/domain/mod.py": source}))
    assert len(violations) == 1, violations


@pytest.mark.parametrize(
    "binding",
    ["scaled = _scaled", "scaled = staticmethod(_scaled)", "scaled = classmethod(_scaled)", "scaled = lambda self: 1"],
)
def test_dto_check_catches_a_method_bound_by_assignment(tmp_path: Path, binding: str) -> None:
    source = "def _scaled(self) -> int:\n    return 1\n\n" + _DTO_PAGE + f"    {binding}\n    label = 'page'\n"
    violations = _dto_method_violations(_plant_roles(tmp_path, {"hub/domain/mod.py": source}))
    assert len(violations) == 1, violations
    assert "Page.scaled binds a method by assignment" in violations[0]


@pytest.mark.parametrize(
    "source",
    [
        "@collaborator\n@dataclass\nclass Idle:\n    url: str\n",
        "@collaborator\n@dataclass\nclass Built:\n    url: str\n\n    @classmethod\n    def of(cls) -> Self: ...\n",
        "@domain_model\n@dataclass\nclass FakeClock:\n    at: float\n\n    def now(self) -> float: ...\n",
        "@dto\n@dataclass\nclass ManualClock:\n    at: float\n",
    ],
)
def test_collaborator_check_catches_a_misdeclared_collaborator(tmp_path: Path, source: str) -> None:
    violations = _collaborator_violations(_plant_roles(tmp_path, {"hub/domain/mod.py": source}))
    assert len(violations) == 1, violations


@pytest.mark.parametrize(
    "source",
    [
        "@collaborator\n@dataclass\nclass FakeClock:\n    at: float\n\n    def now(self) -> float: ...\n",
        "@collaborator\n@dataclass\nclass File:\n    path: str\n\n    @property\n    def text(self) -> str: ...\n",
        "@collaborator\n@dataclass\nclass Base:\n    def run(self) -> None: ...\n\n"
        "@collaborator\n@dataclass\nclass Sub(Base):\n    url: str\n",
        "@dataclass\nclass HeldClock:\n    thing: IThing\n",
    ],
)
def test_collaborator_check_admits_a_class_that_does_work(tmp_path: Path, source: str) -> None:
    assert _collaborator_violations(_plant_roles(tmp_path, {"hub/domain/mod.py": source})) == []


def test_dto_check_admits_constructors_projections_and_properties(tmp_path: Path) -> None:
    methods = [
        "def __post_init__(self) -> None:\n    object.__setattr__(self, 'x', abs(self.x))",
        "@classmethod\ndef of(cls, x: int) -> Page:\n    return cls(x)",
        "@classmethod\ndef parse(cls, raw: str) -> 'Page | None':\n    return None",
        "@classmethod\ndef empty(cls) -> Self:\n    return cls(0)",
        "@staticmethod\ndef zero() -> Page:\n    return Page(0)",
        "@property\ndef doubled(self) -> int:\n    return self.x * 2",
        "@cached_property\ndef tripled(self) -> int:\n    return self.x * 3",
        "def to_wire(self) -> dict[str, int]:\n    return {'x': self.x}",
        "def __str__(self) -> str:\n    return str(self.x)",
    ]
    source = _DTO_PAGE + "".join(textwrap.indent(m, "    ") + "\n\n" for m in methods)
    assert _dto_method_violations(_plant_roles(tmp_path, {"hub/domain/mod.py": source})) == []


_CONFIGURED_RECORD_VERBS = {"create", "list", "get", "edit", "retire", "enable"}
_CONFIGURED_RECORD_NOUNS = {
    "source": _CONFIGURED_RECORD_VERBS,
    "repo": _CONFIGURED_RECORD_VERBS,
    "secret": (_CONFIGURED_RECORD_VERBS - {"edit"}) | {"set"},
    "scope": _CONFIGURED_RECORD_VERBS,
    "routine": _CONFIGURED_RECORD_VERBS,
}


def test_every_configured_record_noun_carries_its_whole_verb_set() -> None:
    import click

    from winter_fleet.hub.cli import hub

    ctx = click.Context(hub)
    missing: dict[str, set[str]] = {}
    for noun, required in _CONFIGURED_RECORD_NOUNS.items():
        group = hub.get_command(ctx, noun)
        assert isinstance(group, click.Group), f"hub {noun} is not a command group"
        absent = required - set(group.list_commands(click.Context(group, parent=ctx)))
        if absent:
            missing[noun] = absent
    assert missing == {}, f"configured-record nouns missing verbs: {missing}"


#: The exemplar package (``bzh:exemplar-conformance``): checked by the same scans as ``src/``.
_EXEMPLAR_DIR = _REPO_ROOT / "exemplars" / "python" / "exemplar"


def test_the_exemplars_declare_their_data_roles() -> None:
    """Every exemplar data class meets the same role checks ``src/`` does (``bzh:data-roles``)."""
    checks = (
        _role_marker_violations,
        _boundary_violations,
        _adapter_model_violations,
        _domain_model_collaborator_violations,
        _collaborator_violations,
        _dto_method_violations,
    )
    violations = [violation for check in checks for violation in check(_EXEMPLAR_DIR)]
    violations += _wire_import_violations(_EXEMPLAR_DIR, exempt=frozenset())
    assert not violations, f"exemplar data roles: {violations}"


def test_the_exemplar_domain_core_imports_no_framework_or_driver() -> None:
    """An exemplar ``hub/domain/`` module imports nothing ``src/``'s domain core may not (``bzh:domain-core``)."""
    violations = [
        f"{path.relative_to(_EXEMPLAR_DIR)} imports {module}"
        for path in sorted((_EXEMPLAR_DIR / "hub" / "domain").rglob("*.py"))
        for module in sorted(_imported_modules(path))
        if any(module == prefix or module.startswith(f"{prefix}.") for prefix in _DOMAIN_CORE_FORBIDDEN)
    ]
    assert not violations, f"exemplar domain core: {violations}"


def test_the_exemplars_cross_no_internal_package() -> None:
    """An exemplar imports another package's ``internal/`` only from a composition root (``bzh:internal-visibility``)."""
    roots = frozenset(_EXEMPLAR_DIR.rglob("composition.py"))
    violations = _internal_crossings(_EXEMPLAR_DIR, exempt=roots)
    assert not violations, f"exemplar internal crossings: {violations}"


def test_the_exemplars_keep_every_block_within_its_cap() -> None:
    """Every exemplar comment and docstring fits its ``bzh:prose-budget`` cap outright."""
    spec = importlib.util.spec_from_file_location("prose_caps", _REPO_ROOT / "scripts" / "prose_caps.py")
    assert spec is not None and spec.loader is not None
    prose_caps = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prose_caps)
    trees = (_EXEMPLAR_DIR, _EXEMPLAR_DIR.parent / "tests")
    violations = [v for tree in trees for path in sorted(tree.rglob("*.py")) for v in prose_caps.over_cap_blocks(path)]
    assert not violations, f"exemplar prose over cap: {violations}"


def _test_module_imports(tests_root: Path) -> list[str]:
    """Every import, in a ``test_*.py`` module under ``tests_root``, of a module whose last component starts with
    ``test_``. Absolute, relative, ``from <package> import test_x``, and function-local imports all resolve to the
    module path they name."""
    top = tests_root.name
    violations: list[str] = []
    for path in scan_test_tree(tests_root, "test_*.py"):
        importer = list(path.relative_to(tests_root.parent).with_suffix("").parts)
        package = importer[:-1]
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                named = [alias.name.split(".") for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = package[: len(package) - (node.level - 1)] if node.level else []
                base = [*base, *(node.module.split(".") if node.module else [])]
                named = [base, *([*base, alias.name] for alias in node.names)]
            else:
                continue
            for module in named:
                if module[:1] == [top] and module[-1].startswith("test_"):
                    violations.append(
                        f"{path.relative_to(tests_root.parent)}:{node.lineno} imports {'.'.join(module)}"
                        " (bzh:test-imports-support-only)"
                    )
                    break
    return violations


def test_no_test_module_imports_another_test_module() -> None:
    """A test module shares code through a support module, never by importing another test module
    (``bzh:test-imports-support-only``)."""
    violations = _test_module_imports(_REPO_ROOT / "tests")
    assert not violations, f"test modules import test modules: {violations}"


def _plant_tests(tmp_path: Path, importer: str, statement: str) -> list[str]:
    """A ``tests`` package holding a test module, a support module, and a kind folder, where ``importer``
    holds one ``statement``."""
    tests = tmp_path / "tests"
    for rel, text in {
        "__init__.py": "",
        "test_a.py": "VALUE = 1\n",
        "support_a.py": "VALUE = 1\n",
        "kind/__init__.py": "",
        "kind/test_b.py": "VALUE = 1\n",
    }.items():
        (tests / rel).parent.mkdir(parents=True, exist_ok=True)
        (tests / rel).write_text(text)
    (tests / importer).write_text(f"{statement}\n")
    return _test_module_imports(tests)


@pytest.mark.parametrize(
    ("importer", "statement"),
    [
        ("test_c.py", "from tests.test_a import VALUE"),
        ("test_c.py", "import tests.test_a"),
        ("test_c.py", "from tests import test_a"),
        ("test_c.py", "from . import test_a"),
        ("test_c.py", "from .test_a import VALUE"),
        ("test_c.py", "def f():\n    from tests.test_a import VALUE"),
        ("kind/test_c.py", "from tests.test_a import VALUE"),
        ("test_c.py", "from tests.kind.test_b import VALUE"),
        ("kind/test_c.py", "from .test_b import VALUE"),
        ("kind/test_c.py", "from ..test_a import VALUE"),
    ],
)
def test_the_test_import_check_catches_every_import_form(tmp_path: Path, importer: str, statement: str) -> None:
    violations = _plant_tests(tmp_path, importer, statement)
    assert len(violations) == 1
    assert violations[0].endswith("(bzh:test-imports-support-only)")


@pytest.mark.parametrize(
    ("importer", "statement"),
    [
        ("test_c.py", "from tests.support_a import VALUE"),
        ("test_c.py", "from tests import support_a"),
        ("kind/test_c.py", "from tests.support_a import VALUE"),
        ("support_c.py", "from tests.test_a import VALUE"),
    ],
)
def test_the_test_import_check_admits_support_modules(tmp_path: Path, importer: str, statement: str) -> None:
    assert _plant_tests(tmp_path, importer, statement) == []


def _offline_runner_checker_breaches(source: str) -> list[str]:
    """The offline runner checker must use only the store wiring's bounded factories."""
    tree = ast.parse(source)
    imported: dict[str, tuple[str, str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                imported[alias.asname or alias.name] = (node.module or "", alias.name)
    function = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "runner_invariants"), None)
    if function is None:
        return ["missing runner_invariants"]
    calls = [node for node in ast.walk(function) if isinstance(node, ast.Call)]
    called = {node.func.id for node in calls if isinstance(node.func, ast.Name)}
    required = {"build_runner_audit", "runner_invariant_checker"}
    used = {
        name
        for name in called
        if imported.get(name) in {("winter_fleet.runner.store.wiring", required_name) for required_name in required}
    }
    found = {imported[name][1] for name in used}
    breaches = sorted(required - found)
    for name in called:
        module, original = imported.get(name, ("", name))
        if original in {"RunnerInvariants", "RunnerAudit", "build_host_stores", "host_stores"} or (
            module == "winter_fleet.runner.composition"
        ):
            breaches.append(name)
    return breaches


def test_offline_runner_checker_uses_bounded_registered_store_factories() -> None:
    source = (_SRC_DIR / "tools" / "invariants.py").read_text()
    assert not _offline_runner_checker_breaches(source)
    wiring = ast.parse((_SRC_DIR / "runner" / "store" / "wiring.py").read_text())
    registrations = {
        node.args[0].id
        for node in ast.walk(wiring)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "factory"
        and node.args
        and isinstance(node.args[0], ast.Name)
    }
    assert {"build_runner_audit", "runner_invariant_checker"} <= registrations


@pytest.mark.parametrize("replacement", ["RunnerInvariants", "build_host_stores", "RunnerAudit"])
def test_offline_runner_checker_guard_refuses_bypasses(replacement: str) -> None:
    source = f"""
from winter_fleet.runner.store.wiring import build_runner_audit, runner_invariant_checker
from elsewhere import {replacement}
def runner_invariants(engine):
    return {replacement}(engine)
"""
    assert _offline_runner_checker_breaches(source)


def _hub_proxy_of_names(root: Path) -> list[str]:
    """Each place a module under ``root`` names ``HubProxy.of``."""
    found: list[str] = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        found.extend(
            f"{path.relative_to(root)}:{node.lineno} names HubProxy.of"
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute)
            and node.attr == "of"
            and isinstance(node.value, ast.Name)
            and node.value.id == "HubProxy"
        )
    return found


def test_no_runner_module_names_hub_proxy_of() -> None:
    """``bzh:dependency-injection``: a runner route names its hub channel through its declared ``HubProxies``."""
    assert _hub_proxy_of_names(_RUNNER_DIR) == []


def test_the_hub_proxy_of_check_fails_a_planted_caller(tmp_path: Path) -> None:
    (tmp_path / "api").mkdir()
    (tmp_path / "api" / "planted.py").write_text(
        "def route(request, proxies):\n    proxies.named('reads')\n    return HubProxy.of(request, 'reads')\n"
    )
    assert _hub_proxy_of_names(tmp_path) == ["api/planted.py:3 names HubProxy.of"]

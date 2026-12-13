"""The operator docs' references resolve (unit tier, blizzard:docs-references).

Two halves. Every relative link under ``docs/`` names a file that exists and, when it
carries a ``#fragment``, a heading in that file. Every ``blizzard hub …`` invocation the
deployment pages show — in an inline code span or a fenced block — walks to a command in
``contracts/cli/hub.json``, and every option it passes is one that command declares. The
CLI contract is itself pinned to the live tree by ``blizzard:cli-contract``, so a page
naming a verb or option the hub does not have goes red here. The settings inventory
is checked against live declarations, their accounts, and reciprocal pairs."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import MISSING, fields
from pathlib import Path
from typing import Any

import pytest

from blizzard.foundation.config_keys import Lifetime
from blizzard.hub.config_keys import HUB_REGISTRY
from blizzard.hub.domain.config.forges import ForgeFields
from blizzard.hub.domain.config.repositories import RepositoryFields
from blizzard.hub.domain.config.work_sources import WorkSourceFields
from blizzard.hub.domain.graph.model import NodeDoc
from blizzard.runner.config_keys import HOST_REGISTRY
from tests.support.repo_files import repo_root

_DOCS = repo_root() / "docs"
_DEPLOYMENT = _DOCS / "deployment"
_HUB_CONTRACT = repo_root() / "contracts" / "cli" / "hub.json"

_FENCE = re.compile(r"^\s*(```|~~~)")
_INLINE_CODE = re.compile(r"(`+)(.+?)\1")
_INLINE_LINK = re.compile(r"!?\[(?:[^\[\]]|\[[^\]]*\])*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_REFERENCE_DEF = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*<?(\S+?)>?(?:\s+.*)?$")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_HTML_ANCHOR = re.compile(r"<a\s+(?:id|name)=\"([^\"]+)\"")
_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:", re.IGNORECASE)
_INVOCATION = re.compile(r"\bblizzard hub\b(.*)")
_SHELL_BREAK = re.compile(r"\s(?:\||&&|\|\||;|>|>>|2>|<)\s|\s#|\$\(|\)")
_ALWAYS_ACCEPTED = {"--help", "-h"}


def _prose_lines(text: str) -> Iterator[tuple[int, str]]:
    """Every line outside a fenced block, with inline code spans blanked out."""
    fenced = False
    for number, line in enumerate(text.splitlines(), start=1):
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if not fenced:
            yield number, _INLINE_CODE.sub("", line)


def _code_snippets(text: str) -> Iterator[tuple[int, str, bool]]:
    """Every code snippet: each fenced line (continuations joined) and each inline span.
    The flag is true for an inline span, where ``\\|`` is a markdown-escaped
    alternation bar rather than a shell pipe."""
    fenced = False
    pending = ""
    start = 0
    for number, line in enumerate(text.splitlines(), start=1):
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            if not pending:
                start = number
            if line.rstrip().endswith("\\"):
                pending += line.rstrip()[:-1] + " "
                continue
            yield start, pending + line, False
            pending = ""
        else:
            for match in _INLINE_CODE.finditer(line):
                yield number, match.group(2), True


def _slug(heading: str) -> str:
    """GitHub's heading anchor: markdown stripped, lowercased, punctuation dropped,
    spaces hyphenated."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", heading)
    text = re.sub(r"<[^>]+>", "", text).replace("`", "").replace("*", "")
    text = text.strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def anchors(text: str) -> set[str]:
    found: set[str] = set()
    seen: dict[str, int] = {}
    fenced = False
    for line in text.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        found.update(_HTML_ANCHOR.findall(line))
        heading = _HEADING.match(line)
        if heading:
            slug = _slug(heading.group(1))
            count = seen.get(slug, 0)
            seen[slug] = count + 1
            found.add(slug if count == 0 else f"{slug}-{count}")
    return found


def link_offenders(page: Path) -> list[str]:
    text = page.read_text()
    offenders: list[str] = []
    for number, line in _prose_lines(text):
        targets = [m.group(1) for m in _INLINE_LINK.finditer(line)]
        definition = _REFERENCE_DEF.match(line)
        if definition:
            targets.append(definition.group(1))
        for target in targets:
            if _SCHEME.match(target) or target.startswith("//"):
                continue
            path_part, _, fragment = target.partition("#")
            resolved = (page.parent / path_part).resolve() if path_part else page
            where = f"{_shown(page)}:{number}: {target}"
            if not resolved.exists():
                offenders.append(f"{where} — no such file")
                continue
            if fragment and resolved.suffix == ".md" and fragment not in anchors(resolved.read_text()):
                offenders.append(f"{where} — no heading #{fragment}")
    return offenders


def _shown(page: Path) -> Path:
    return page.relative_to(repo_root()) if page.is_relative_to(repo_root()) else page


def _tokens(invocation: str, inline: bool) -> list[str]:
    if inline:
        invocation = invocation.replace("\\|", " ")
    invocation = _SHELL_BREAK.split(f" {invocation} ", maxsplit=1)[0]
    cleaned = re.sub(r"[\[\](){}|]", " ", invocation)
    return cleaned.split()


def _children(node: dict[str, Any]) -> dict[str, dict[str, Any]]:
    by_name: dict[str, dict[str, Any]] = {}
    for name, child in node.get("commands", {}).items():
        by_name[name] = child
        for alias in child.get("aliases", []):
            by_name[alias] = child
    return by_name


def _declared_options(node: dict[str, Any]) -> set[str]:
    return {
        opt
        for param in node.get("params", [])
        if param["kind"] == "option"
        for opt in [*param["opts"], *param["secondary_opts"]]
    }


def invocation_offenders(snippet: str, inline: bool, contract: dict[str, Any]) -> list[str]:
    offenders: list[str] = []
    for match in _INVOCATION.finditer(snippet):
        node = contract
        path = ["blizzard", "hub"]
        walking = True
        for token in _tokens(match.group(1), inline):
            if walking and token.startswith("<"):
                # A placeholder where a command goes names a family; the walk can go no further.
                break
            if walking and not token.startswith("-"):
                child = _children(node).get(token)
                if child is not None:
                    node = child
                    path.append(token)
                    continue
                if node.get("commands"):
                    offenders.append(f"`{' '.join(path)}` has no command {token!r}")
                    break
                walking = False
            if token.startswith("-") and not set(token) <= {"-"}:
                option = token.split("=", 1)[0]
                if option not in _ALWAYS_ACCEPTED and option not in _declared_options(node):
                    offenders.append(f"`{' '.join(path)}` declares no option {option!r}")
    return offenders


def _hub_contract() -> dict[str, Any]:
    return json.loads(_HUB_CONTRACT.read_text())


def _pages(root: Path) -> list[Path]:
    return sorted(root.rglob("*.md"))


@pytest.mark.parametrize("page", _pages(_DOCS), ids=lambda p: str(p.relative_to(_DOCS)))
def test_every_relative_link_resolves_to_a_file_and_heading(page: Path) -> None:
    offenders = link_offenders(page)
    assert not offenders, "\n".join(offenders)


@pytest.mark.parametrize("page", _pages(_DEPLOYMENT), ids=lambda p: str(p.relative_to(_DOCS)))
def test_every_hub_invocation_resolves_in_the_cli_contract(page: Path) -> None:
    contract = _hub_contract()
    offenders = [
        f"{_shown(page)}:{number}: {offender}"
        for number, snippet, inline in _code_snippets(page.read_text())
        for offender in invocation_offenders(snippet, inline, contract)
    ]
    assert not offenders, "\n".join(offenders)


def test_the_scan_covers_the_deployment_pages() -> None:
    """A moved docs tree would otherwise reduce this guard to a green no-op."""
    assert len(_pages(_DEPLOYMENT)) > 10
    assert any(_INVOCATION.search(s) for p in _pages(_DEPLOYMENT) for _, s, _ in _code_snippets(p.read_text()))


# Seeded failures: each defect the guard exists to catch goes red.


def test_a_link_to_a_missing_file_is_an_offender(tmp_path: Path) -> None:
    page = _seeded(tmp_path, "See [gone](./gone.md).\n")
    assert any("no such file" in o for o in link_offenders(page))


def test_a_link_to_a_missing_heading_is_an_offender(tmp_path: Path) -> None:
    (tmp_path / "other.md").write_text("# Other\n\n## The forge token\n")
    page = _seeded(tmp_path, "[ok](./other.md#the-forge-token) and [bad](./other.md#the-forge-tokens).\n")
    offenders = link_offenders(page)
    assert len(offenders) == 1 and "no heading #the-forge-tokens" in offenders[0]


def test_a_same_page_anchor_to_a_missing_heading_is_an_offender(tmp_path: Path) -> None:
    page = _seeded(tmp_path, "# Page\n\n## Real `code` heading\n\n[ok](#real-code-heading) [bad](#unreal)\n")
    offenders = link_offenders(page)
    assert len(offenders) == 1 and "#unreal" in offenders[0]


def test_a_link_inside_code_is_not_checked(tmp_path: Path) -> None:
    page = _seeded(tmp_path, "`[x](./gone.md)`\n\n```\n[y](./gone.md)\n```\n")
    assert link_offenders(page) == []


def test_an_unknown_verb_is_an_offender() -> None:
    offenders = invocation_offenders("blizzard hub repo frobnicate blizzard", True, _hub_contract())
    assert offenders == ["`blizzard hub repo` has no command 'frobnicate'"]


def test_an_unknown_option_is_an_offender() -> None:
    offenders = invocation_offenders(
        "blizzard hub repo create x --owner o --repo r --colour red", True, _hub_contract()
    )
    assert offenders == ["`blizzard hub repo create` declares no option '--colour'"]


def test_a_known_invocation_with_placeholders_and_alternations_is_clean() -> None:
    snippet = "blizzard hub project position <project> <repository> (--after <repository> \\| --first \\| --unranked)"
    assert invocation_offenders(snippet, True, _hub_contract()) == []


def test_a_piped_fenced_invocation_is_walked_from_the_hub_root() -> None:
    contract = _hub_contract()
    assert invocation_offenders("printf '%s' \"$T\" | blizzard hub secret create gh-token", False, contract) == []
    assert invocation_offenders("blizzard hub secret mint gh-token | jq .", False, contract) != []


def _seeded(directory: Path, body: str) -> Path:
    page = directory / "page.md"
    page.write_text(body)
    return page


# These live daemon keys have no dedicated account yet. A new key must not be added here.
UNDOCUMENTED = {
    ("HUB_REGISTRY", key)
    for key in [
        "route_token_mode",
        "produces_mode",
        "annotation_interval_seconds",
        "action_pass_seconds",
        "runner_offline_after_seconds",
        "close_forge_writes_enabled",
        "auth.login_throttle.enabled",
        "auth.login_throttle.capacity",
        "auth.login_throttle.refill_seconds",
        "transcripts.chunk_budget_max_bytes",
        "transcripts.runner_daily_rate_max_bytes",
        "tracing.sweep_seconds",
        "tracing.settle_seconds",
        "tracing.batch_limit",
        "tracing.max_lag_seconds",
        "tracing.replay_max_window",
        "egress.datasets",
        "egress.sweep_seconds",
        "egress.settle_seconds",
        "egress.batch_limit",
        "egress.max_rows_per_file",
        "egress.min_free_bytes",
        "egress.backfill_max_window",
        "egress.extractor_versions",
    ]
} | {
    ("HOST_REGISTRY", key)
    for key in [
        "tick_seconds",
        "tracing.sweep_seconds",
        "tracing.settle_seconds",
        "tracing.batch_limit",
        "tracing.max_lag_seconds",
        "tracing.replay_max_window",
        "tracing.worker_programs",
        "tracing.worker_program_services",
        "tracing.harness_telemetry",
        "transcripts.ship",
        "transcripts.chunk_max_bytes",
        "worker_stdout.retention_days",
        "tools.path_prepend",
        "tools.env_passthrough",
        "subscription[].name",
        "subscription[].credentials_path",
        "subscription[].usage_api_base",
        "subscription[].sample_interval_seconds",
        "workspace[].root",
        "workspace[].provider",
        "workspace[].envs",
        "workspace[].max_environments",
        "workspace[].repo[].name",
        "workspace[].repo[].url",
        "workspace[].base_branch",
        "workspace[].prompt",
        "workspace[].prompt_file",
        "workspace[].prompt_package",
        "runner[].name",
        "runner[].subscription",
        "runner[].projects[].project",
        "runner[].projects[].workspace",
        "runner[].agents",
        "runner[].gates",
        "runner[].runner_prompt",
        "runner[].runner_prompt_file",
        "runner[].transcripts_root",
        "runner[].harness.autonomy",
        "runner[].harness.config_dir",
        "runner[].worker.env_passthrough",
        "runner[].worker.path_prepend",
        "runner[].worker.shell",
        "runner[].queue.strict",
        "runner[].cost.chunk_cap_usd",
        "runner[].cost.runner_ceiling_usd",
        "runner[].cost.window_hours",
        "runner[].throttle.pace.window",
        "runner[].throttle.pace.lead_pct",
        "runner[].throttle.pace.taper[].from_pct",
        "runner[].throttle.pace.taper[].lead_pct",
        "runner[].throttle.utilization.below_pct",
        "runner[].throttle.utilization.windows",
        "runner[].throttle.budget.usd",
        "runner[].throttle.budget.window_hours",
        "runner[].throttle.schedule.days",
        "runner[].throttle.schedule.hours",
        "runner[].throttle.on_decline",
        "runner[].throttle.on_usage_limit",
        "runner[].context.warn_tokens",
        "runner[].context.sample_interval_seconds",
        "runner[].claude_code.enabled",
        "runner[].claude_code.binary",
        "runner[].models.supported",
        "runner[].models.aliases",
        "runner[].effort.aliases",
        "runner[].opencode.enabled",
        "runner[].opencode.binary",
        "runner[].opencode.auth_path",
        "runner[].opencode.worker_config_path",
        "runner[].opencode.models.supported",
        "runner[].opencode.models.aliases",
        "runner[].opencode.effort.aliases",
    ]
}

_RECORD_TYPES = (RepositoryFields, ForgeFields, WorkSourceFields, NodeDoc)
_NOT_KNOBS = {
    "RepositoryFields": {
        "forge_id",
        "owner",
        "repo",
        "base_branch",
        "landing_policy",
        "allow_no_ci",
        "credential_id",
        "history",
    },
    "ForgeFields": {"api_base", "web_base"},
    "WorkSourceFields": {"provider", "locator", "forge_id", "annotate", "credential_id"},
    "NodeDoc": {
        "name",
        "executor",
        "prompt",
        "checks",
        "produces",
        "session",
        "retries_exhausted",
        "judgement",
        "run",
        "names_run",
        "action",
        "action_args",
        "malformed_action_args",
        "session_source",
        "session_malformed",
        "checks_cwd",
        "retired_keys",
        "mode",
        "forbidden_shell_fields",
    },
}
_NODE_NAMES = {
    "retries_max": "retries.max",
    "poll_interval_seconds": "poll_interval",
    "poll_timeout_seconds": "poll_timeout",
}
_KNOBS: dict[str, set[str]] = {
    "RepositoryFields": {"park_timeout_hours"},
    "ForgeFields": set(),
    "WorkSourceFields": set(),
    "NodeDoc": {"bounce_cap", "poll_interval_seconds", "poll_timeout_seconds", "retries_max", "checks_timeout"},
}
_ACCOUNT_PAGES = {
    "HUB_REGISTRY": "hub-settings.md",
    "HOST_REGISTRY": "runner-settings.md",
    "NodeDoc": "graph-node-keys.md",
    "RepositoryFields": "repositories.md",
    "ForgeFields": "forges.md",
    "WorkSourceFields": "work-sources.md",
}


def _level(registry: str, name: str) -> str:
    if registry == "hub":
        return "hub"
    for prefix, level in (("workspace[]", "workspace"), ("subscription[]", "subscription"), ("runner[]", "runner")):
        if name.startswith(prefix):
            return "harness" if any(f".{part}." in name for part in ("harness", "claude_code", "opencode")) else level
    return "host"


def _declarations() -> tuple[dict[tuple[str, str], tuple[object, str]], dict[str, set[str]]]:
    declared: dict[tuple[str, str], tuple[object, str]] = {}
    classified: dict[str, set[str]] = {}
    for registry in (HUB_REGISTRY, HOST_REGISTRY):
        for key in registry.keys:
            if key.lifetime in (Lifetime.PASS, Lifetime.SESSION) and not key.deprecated:
                owner = "HUB_REGISTRY" if registry.name == "hub" else "HOST_REGISTRY"
                default = "required" if key.required and key.default is None else key.default
                declared[owner, key.path] = (default, _level(registry.name, key.path))
    for cls in _RECORD_TYPES:
        name = cls.__name__
        omitted_node = NodeDoc.of("omitted", {}) if cls is NodeDoc else None
        classified[name] = set()
        for item in fields(cls):
            if item.name in _NOT_KNOBS[name]:
                classified[name].add(item.name)
            elif item.name in _KNOBS[name]:
                authored = _NODE_NAMES.get(item.name, item.name) if cls is NodeDoc else item.name
                default = (
                    getattr(omitted_node, item.name)
                    if omitted_node is not None
                    else item.default
                    if item.default is not MISSING
                    else None
                )
                level = {
                    "RepositoryFields": "repository",
                    "ForgeFields": "forge",
                    "WorkSourceFields": "work source",
                    "NodeDoc": "graph node",
                }[name]
                declared[name, authored] = (default, level)
    return declared, classified


def _section(text: str, title: str) -> str:
    match = re.search(rf"^## {re.escape(title)}\s*$([\s\S]*?)(?=^## |\Z)", text, re.MULTILINE)
    return match.group(1) if match else ""


def _table(section: str, columns: tuple[str, ...]) -> list[list[str]]:
    lines = [line for line in section.splitlines() if line.strip().startswith("|")]
    rows = [[cell.strip() for cell in line.strip().strip("|").split("|")] for line in lines]
    if len(rows) < 2 or tuple(rows[0]) != columns or not all(re.fullmatch(r":?-{3,}:?", c) for c in rows[1]):
        return []
    return rows[2:]


def _code(cell: str) -> str:
    return cell[1:-1] if cell.startswith("`") and cell.endswith("`") else cell


def _target(page: Path, cell: str) -> tuple[Path, str] | None:
    match = _INLINE_LINK.search(cell)
    if not match:
        return None
    path, _, fragment = match.group(1).partition("#")
    return ((page.parent / path).resolve() if path else page.resolve(), fragment)


def _entry(target: tuple[Path, str], knob: str) -> str | None:
    path, fragment = target
    if not path.is_file() or not fragment:
        return None
    text = path.read_text()
    lines = text.splitlines()
    for index, line in enumerate(lines):
        heading = _HEADING.match(line)
        if heading and _slug(heading.group(1)) == fragment and heading.group(1) == f"`{knob}`":
            level = len(line.lstrip()) - len(line.lstrip().lstrip("#"))
            end = index + 1
            while end < len(lines):
                next_heading = re.match(r"^\s*(#+)\s", lines[end])
                if next_heading and len(next_heading.group(1)) <= level:
                    break
                end += 1
            return "\n".join(lines[index + 1 : end])
    return None


def inventory_offenders(
    page: Path,
    declared: dict[tuple[str, str], tuple[object, str]],
    undocumented: set[tuple[str, str]],
    unclassified: dict[str, set[str]],
) -> list[str]:
    text = page.read_text()
    errors: list[str] = []
    titles = ("Resolution order", "Every tuning knob", "Pairs", "Left in code")
    positions = [text.find(f"## {title}\n") for title in titles]
    if any(pos < 0 for pos in positions) or positions != sorted(positions):
        errors.append("missing or out-of-order sections")
    for owner, names in unclassified.items():
        errors.extend(f"unclassified field {owner}.{name}" for name in sorted(names))
    errors.extend(f"stale exemption {owner}.{name}" for owner, name in sorted(undocumented - declared.keys()))
    rows = _table(_section(text, "Every tuning knob"), ("Knob", "Where it lives", "Default", "Level", "Account"))
    if not rows:
        errors.append("missing or empty knob table")
    seen: set[tuple[str, str]] = set()
    for row in rows:
        if len(row) != 5:
            errors.append(f"malformed knob row: {row}")
            continue
        knob, owner, default, level, account = row
        identity = (_code(owner), _code(knob))
        if identity in seen:
            errors.append(f"duplicate row {identity}")
        seen.add(identity)
        if identity not in declared:
            errors.append(f"unknown row {identity}")
            continue
        expected, expected_level = declared[identity]
        try:
            actual = "required" if _code(default) == "required" else json.loads(_code(default))
        except json.JSONDecodeError:
            errors.append(f"invalid default {identity}: {default}")
            continue
        normalized = json.loads(json.dumps(expected))
        if type(actual) is not type(normalized) or actual != normalized:
            errors.append(f"wrong default {identity}: {default}, expected {normalized!r}")
        if level != expected_level:
            errors.append(f"wrong level {identity}: {level}, expected {expected_level}")
        target = _target(page, account)
        owner_page = (page.parent / _ACCOUNT_PAGES[identity[0]]).resolve()
        if identity in undocumented:
            if account != "UNDOCUMENTED" or _entry((owner_page, _slug(f"`{identity[1]}`")), identity[1]) is not None:
                errors.append(f"stale exemption {identity}: account is written")
        elif target is None or target[0] != owner_page or _entry(target, identity[1]) is None:
            errors.append(f"missing account {identity}")
    errors.extend(f"missing row {identity}" for identity in sorted(declared.keys() - seen))
    pairs = _table(_section(text, "Pairs"), ("First", "Second", "Rule"))
    for row in pairs:
        if len(row) != 3:
            errors.append(f"malformed pair {row}")
            continue
        first, second = (_target(page, cell) for cell in row[:2])
        if first is None or second is None:
            errors.append(f"invalid pair {row}")
            continue
        for source, target in ((first, second), (second, first)):
            if not source[0].is_file():
                errors.append(f"missing pair account {source}")
                continue
            name_match = re.search(r"`([^`]+)`", row[0] if source == first else row[1])
            entry = _entry(source, name_match.group(1)) if name_match else None
            links = {_target(source[0], m.group(0)) for m in _INLINE_LINK.finditer(entry or "")}
            if target not in links:
                errors.append(f"one-way pair {source} -> {target}")
    return errors


def _unclassified() -> dict[str, set[str]]:
    return {
        cls.__name__: {f.name for f in fields(cls)} - _NOT_KNOBS[cls.__name__] - _KNOBS[cls.__name__]
        for cls in _RECORD_TYPES
    }


def test_settings_inventory_matches_live_declarations() -> None:
    declared, _ = _declarations()
    offenders = inventory_offenders(_DEPLOYMENT / "settings-resolution.md", declared, UNDOCUMENTED, _unclassified())
    assert not offenders, "\n".join(offenders)


def test_inventory_reports_changed_omitted_node_retry_default(monkeypatch: pytest.MonkeyPatch) -> None:
    def changed_retry_default(raw: object) -> tuple[int | None, str | None]:
        return (7, None)

    monkeypatch.setattr(NodeDoc, "_retries", staticmethod(changed_retry_default))
    declared, _ = _declarations()
    offenders = inventory_offenders(_DEPLOYMENT / "settings-resolution.md", declared, UNDOCUMENTED, _unclassified())
    assert "wrong default ('NodeDoc', 'retries.max'): `null`, expected 7" in offenders


def test_settings_reference_has_resolution_cases_pair_and_backlinks() -> None:
    page = _DEPLOYMENT / "settings-resolution.md"
    text = page.read_text()
    rows = _table(_section(text, "Resolution order"), ("Value", "Precedence, first to last"))
    assert {row[0] for row in rows if len(row) == 2} == {
        "Boot key",
        "Pass or session key",
        "Node value",
        "Record field",
        "Captured landing term",
        "Worker environment",
    }
    pairs = _table(_section(text, "Pairs"), ("First", "Second", "Rule"))
    expected = {
        ((_DEPLOYMENT / "hub-settings.md").resolve(), "transcriptsrecord_max_bytes"),
        ((_DEPLOYMENT / "runner-settings.md").resolve(), "transcriptsrecord_max_bytes"),
    }
    assert any(len(row) == 3 and {_target(page, row[0]), _target(page, row[1])} == expected for row in pairs)
    for name in (
        "hub-settings.md",
        "runner-settings.md",
        "graph-node-keys.md",
        "repositories.md",
        "forges.md",
        "work-sources.md",
    ):
        source = _DEPLOYMENT / name
        targets = {
            _target(source, m.group(0))
            for _, line in _prose_lines(source.read_text())
            for m in _INLINE_LINK.finditer(line)
        }
        assert any(target is not None and target[0] == page.resolve() for target in targets), name


def _inventory_fixture(root: Path) -> Path:
    page = root / "settings-resolution.md"
    page.write_text(
        "## Resolution order\n\n## Every tuning knob\n\n"
        "| Knob | Where it lives | Default | Level | Account |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| `a` | `HUB_REGISTRY` | `1` | hub | [Account](./hub-settings.md#a) |\n"
        "| `b` | `HOST_REGISTRY` | `null` | host | [Account](./runner-settings.md#b) |\n\n"
        "## Pairs\n\n| First | Second | Rule |\n| --- | --- | --- |\n"
        "| [`a`](./hub-settings.md#a) | [`b`](./runner-settings.md#b) | bounded |\n\n## Left in code\n"
    )
    (root / "hub-settings.md").write_text("## `a`\n\nSee [b](./runner-settings.md#b).\n")
    (root / "runner-settings.md").write_text("## `b`\n\nSee [a](./hub-settings.md#a).\n")
    return page


_FIXTURE_DECLARED: dict[tuple[str, str], tuple[object, str]] = {
    ("HUB_REGISTRY", "a"): (1, "hub"),
    ("HOST_REGISTRY", "b"): (None, "host"),
}


def test_inventory_fixture_is_clean(tmp_path: Path) -> None:
    assert inventory_offenders(_inventory_fixture(tmp_path), _FIXTURE_DECLARED, set(), {}) == []


def test_missing_row_is_reported_even_when_exempt(tmp_path: Path) -> None:
    page = _inventory_fixture(tmp_path)
    page.write_text(
        page.read_text().replace("| `b` | `HOST_REGISTRY` | `null` | host | [Account](./runner-settings.md#b) |\n", "")
    )
    errors = inventory_offenders(page, _FIXTURE_DECLARED, {("HOST_REGISTRY", "b")}, {})
    assert errors == ["missing row ('HOST_REGISTRY', 'b')"]


def test_missing_account_is_reported(tmp_path: Path) -> None:
    page = _inventory_fixture(tmp_path)
    (tmp_path / "hub-settings.md").write_text("# No account\n")
    errors = inventory_offenders(page, _FIXTURE_DECLARED, set(), {})
    assert "missing account ('HUB_REGISTRY', 'a')" in errors


def test_unclassified_field_is_reported(tmp_path: Path) -> None:
    page = _inventory_fixture(tmp_path)
    errors = inventory_offenders(page, _FIXTURE_DECLARED, set(), {"NodeDoc": {"new_field"}})
    assert "unclassified field NodeDoc.new_field" in errors


def test_unknown_row_is_reported(tmp_path: Path) -> None:
    page = _inventory_fixture(tmp_path)
    page.write_text(page.read_text().replace("`a` | `HUB_REGISTRY`", "`unknown` | `HUB_REGISTRY`"))
    assert "unknown row ('HUB_REGISTRY', 'unknown')" in inventory_offenders(page, _FIXTURE_DECLARED, set(), {})


def test_wrong_typed_default_is_reported(tmp_path: Path) -> None:
    page = _inventory_fixture(tmp_path)
    page.write_text(page.read_text().replace("`1` | hub", "`true` | hub"))
    assert "wrong default ('HUB_REGISTRY', 'a'): `true`, expected 1" in inventory_offenders(
        page, _FIXTURE_DECLARED, set(), {}
    )


def test_one_way_pair_is_reported(tmp_path: Path) -> None:
    page = _inventory_fixture(tmp_path)
    (tmp_path / "runner-settings.md").write_text("## `b`\n\nNo return link.\n")
    errors = inventory_offenders(page, _FIXTURE_DECLARED, set(), {})
    assert errors == [f"one-way pair {(tmp_path / 'runner-settings.md', 'b')} -> {(tmp_path / 'hub-settings.md', 'a')}"]


def test_stale_exemption_is_reported(tmp_path: Path) -> None:
    page = _inventory_fixture(tmp_path)
    errors = inventory_offenders(page, _FIXTURE_DECLARED, {("host", "removed")}, {})
    assert errors == ["stale exemption host.removed"]


def test_an_account_on_the_wrong_page_is_reported(tmp_path: Path) -> None:
    page = _inventory_fixture(tmp_path)
    (tmp_path / "other.md").write_text("## `a`\n")
    page.write_text(page.read_text().replace("[Account](./hub-settings.md#a)", "[Account](./other.md#a)"))
    assert inventory_offenders(page, _FIXTURE_DECLARED, set(), {}) == ["missing account ('HUB_REGISTRY', 'a')"]


def test_an_exemption_is_stale_when_its_owner_page_gains_an_account(tmp_path: Path) -> None:
    page = _inventory_fixture(tmp_path)
    page.write_text(page.read_text().replace("[Account](./hub-settings.md#a)", "UNDOCUMENTED"))
    assert inventory_offenders(page, _FIXTURE_DECLARED, {("HUB_REGISTRY", "a")}, {}) == [
        "stale exemption ('HUB_REGISTRY', 'a'): account is written"
    ]

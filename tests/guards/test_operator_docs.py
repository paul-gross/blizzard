"""The operator docs' references resolve (unit tier, blizzard:docs-references).

Every relative link under ``docs/`` names a file that exists and, when it carries a
``#fragment``, a heading in that file. Every command a current page shows — in an inline
code span or a fenced block — exists where its name says it does, with the options it
passes: ``winter hub`` and ``winter runner`` in the Rust clients' ``commands.json``,
``winter-fleet`` and ``blizzard`` in ``contracts/cli``. A ``blizzard`` command is refused
by naming the program that has it now. The
settings inventory is checked against live declarations, their accounts, and reciprocal
pairs."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import MISSING, fields
from pathlib import Path

import pytest

from tests.support.client_commands import INVOCATION, command_trees, invocation_offenders
from tests.support.repo_files import repo_root
from winter_fleet.foundation.config_keys import Lifetime
from winter_fleet.hub.config_keys import HUB_REGISTRY
from winter_fleet.hub.domain.config.forges import ForgeFields
from winter_fleet.hub.domain.config.repositories import RepositoryFields
from winter_fleet.hub.domain.config.work_sources import WorkSourceFields
from winter_fleet.hub.domain.graph.model import NodeDoc
from winter_fleet.runner.config_keys import HOST_REGISTRY

_DOCS = repo_root() / "docs"
_DEPLOYMENT = _DOCS / "deployment"
#: Upgrade steps name the commands of the release each section is for. The README's quickstart likewise runs a
#: published release, so it is not scanned either.
_VERSIONED = {_DOCS / "upgrade.md"}
#: The page that maps each deprecated command to its replacement.
_MIGRATION_INDEX = _DOCS / "install.md"

_FENCE = re.compile(r"^\s*(```|~~~)")
_INLINE_CODE = re.compile(r"(`+)(.+?)\1")
_INLINE_LINK = re.compile(r"!?\[(?:[^\[\]]|\[[^\]]*\])*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_REFERENCE_DEF = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*<?(\S+?)>?(?:\s+.*)?$")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_HTML_ANCHOR = re.compile(r"<a\s+(?:id|name)=\"([^\"]+)\"")
_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:", re.IGNORECASE)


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


def _pages(root: Path) -> list[Path]:
    return sorted(root.rglob("*.md"))


def _current_pages() -> list[Path]:
    return [p for p in _pages(_DOCS) if p not in _VERSIONED]


@pytest.mark.parametrize("page", _pages(_DOCS), ids=lambda p: str(p.relative_to(_DOCS)))
def test_every_relative_link_resolves_to_a_file_and_heading(page: Path) -> None:
    offenders = link_offenders(page)
    assert not offenders, "\n".join(offenders)


@pytest.mark.parametrize("page", _current_pages(), ids=lambda p: str(p.relative_to(_DOCS)))
def test_every_shown_command_exists_and_is_current(page: Path) -> None:
    trees = command_trees()
    offenders = [
        f"{_shown(page)}:{number}: {offender}"
        for number, snippet, inline in _code_snippets(page.read_text())
        for offender in invocation_offenders(snippet, inline, trees)
    ]
    assert not offenders, "\n".join(offenders)


def test_the_scan_covers_the_deployment_pages() -> None:
    """A moved docs tree would otherwise reduce this guard to a green no-op."""
    assert len(_pages(_DEPLOYMENT)) > 10
    assert any(INVOCATION.search(s) for p in _pages(_DEPLOYMENT) for _, s, _ in _code_snippets(p.read_text()))


def test_the_migration_index_maps_each_old_name_to_its_replacement() -> None:
    rows = {
        tuple(re.sub(r"`", "", cell).strip() for cell in line.strip().strip("|").split("|")[:2])
        for line in _MIGRATION_INDEX.read_text().splitlines()
        if line.startswith("|")
    }
    assert {("Blizzard", "Winter Fleet"), ("blizzard hub", "winter hub"), ("blizzard runner", "winter runner")} <= rows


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
    offenders = invocation_offenders("winter hub repo frobnicate blizzard", True, command_trees())
    assert offenders == ["`winter hub repo` has no command 'frobnicate'"]


def test_an_unknown_option_is_an_offender() -> None:
    offenders = invocation_offenders("winter hub repo create x --owner o --repo r --colour red", True, command_trees())
    assert offenders == ["`winter hub repo create` declares no option '--colour'"]


def test_a_replaced_command_is_an_offender() -> None:
    trees = command_trees()
    assert invocation_offenders("blizzard hub chunk get ch_1", True, trees) == [
        "`blizzard hub chunk get` is deprecated; show `winter hub chunk get`"
    ]
    assert invocation_offenders("winter-fleet runner token set", True, trees) == []
    assert invocation_offenders("winter-fleet hub migrate --dir hub", True, trees) == []


def test_an_unknown_context_topic_is_an_offender() -> None:
    trees = command_trees()
    assert invocation_offenders("winter hub context work/inspect", True, trees) == []
    assert invocation_offenders("winter hub context gone", True, trees) == ["`winter hub context` has no topic 'gone'"]


def test_a_service_command_is_not_the_clients() -> None:
    assert invocation_offenders("winter runner host runner", True, command_trees()) == [
        "`winter runner` has no command 'host'"
    ]
    assert invocation_offenders("winter-hubd host hub", True, command_trees()) == []


def test_a_known_invocation_with_placeholders_and_alternations_is_clean() -> None:
    snippet = "winter hub project position <project> <repository> (--after <repository> \\| --first \\| --unranked)"
    assert invocation_offenders(snippet, True, command_trees()) == []


def test_a_piped_fenced_invocation_is_walked_from_the_hub_root() -> None:
    trees = command_trees()
    assert invocation_offenders("printf '%s' \"$T\" | winter hub secret create gh-token", False, trees) == []
    assert invocation_offenders("winter hub secret mint gh-token | jq .", False, trees) != []


def _seeded(directory: Path, body: str) -> Path:
    page = directory / "page.md"
    page.write_text(body)
    return page


UNDOCUMENTED: set[tuple[str, str]] = set()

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
        "mark",
        "acts_on_hub",
    },
}
_NODE_NAMES = {
    "retries_max": "retries.max",
    "poll_interval_seconds": "poll_interval",
    "poll_timeout_seconds": "poll_timeout",
}
_KNOBS: dict[str, set[str]] = {
    "RepositoryFields": {"park_timeout_hours", "no_ci_grace_seconds"},
    "ForgeFields": {
        "rate_reserve_watching_pct",
        "rate_reserve_sweeping_pct",
        "attempt_timeout_seconds",
        "retry_delays_seconds",
    },
    "WorkSourceFields": {"held_for_seconds", "timeout_seconds"},
    "NodeDoc": {
        "bounce_cap",
        "poll_interval_seconds",
        "poll_timeout_seconds",
        "stuck_after",
        "park_poll_floor_seconds",
        "action_timeout_seconds",
        "ci_reruns",
        "retries_max",
        "checks_timeout",
        "time_limit_seconds",
        "nudges",
    },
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
    def changed_retry_default(raw: object, *, where: str) -> tuple[int | None, str | None]:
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

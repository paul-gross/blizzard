"""blizzard:compat — the gate decision and the CLI, on real throwaway repositories whose tags hold
hand-built contract documents."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import TypedDict

import pytest
from click.testing import CliRunner, Result

from winter_fleet.tools.compat import allowances, gate
from winter_fleet.tools.compat.cli import main
from winter_fleet.tools.compat.releases import Window
from winter_fleet.tools.compat.surfaces.wire import Document, Operation, Schema
from winter_fleet.tools.compat.violation import Violation

_ROUTE = "/api/fleet/widgets"


def _empty_spec() -> Document:
    return {"paths": {}, "components": {"schemas": {}}}


_EMPTY: dict[str, object] = {
    "openapi/hub.openapi.json": _empty_spec(),
    "openapi/runner.openapi.json": _empty_spec(),
    "contracts/sse/manifest.json": {"kinds": []},
    "contracts/sse/runner/manifest.json": {"kinds": []},
    "contracts/cli/hub.json": {"path": "hub", "params": [], "commands": {}},
    "contracts/cli/runner.json": {"path": "runner", "params": [], "commands": {}},
    "contracts/cli/winter-fleet.json": {"path": "winter-fleet", "params": [], "commands": {}},
    "contracts/config/hub.json": {"daemon": "hub", "keys": [], "paths": []},
    "contracts/config/host.json": {"daemon": "host", "keys": [], "paths": []},
    "contracts/traces/dictionary.json": {},
    "contracts/egress/dictionary.json": {"datasets": []},
    "contracts/store/hub.json": {"tables": {}},
    "contracts/store/runner.json": {"tables": {}},
}
_WINDOW = "src/winter_fleet/wire/window.toml"


def _spec(*, route: bool, deprecated: bool = False) -> Document:
    document = _empty_spec()
    if route:
        operation: Operation = {"responses": {"204": {}}}
        if deprecated:
            operation["deprecated"] = True
        document["paths"] = {_ROUTE: {"get": operation}}
    return document


class _Repo:
    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir()
        self.git("init", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.com")

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.root), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    def commit(
        self,
        message: str,
        *,
        floor: str = "0.2",
        opening: str | None = None,
        hub: Document | None = None,
        drop: tuple[str, ...] = (),
        notes: dict[str, str] | None = None,
        store: Mapping[str, object] | None = None,
        files: Mapping[str, object] | None = None,
        **extra: object,
    ) -> str:
        documents: dict[str, object] = {
            **_EMPTY,
            "openapi/hub.openapi.json": hub or _EMPTY["openapi/hub.openapi.json"],
            **extra,
            **(files or {}),
        }
        if store is not None:
            documents["contracts/store/hub.json"] = store
        for path, document in documents.items():
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(document))
        for path in drop:
            (self.root / path).unlink(missing_ok=True)
        window = self.root / _WINDOW
        window.parent.mkdir(parents=True, exist_ok=True)
        window.write_text(f'floor = "{floor}"\n' + (f'opening = "{opening}"\n' if opening else ""))
        for path, text in (notes or {}).items():
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text(text)
        self.git("add", "-A")
        self.git("commit", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")


def _note(*, surfaces: str = "wire", breaks: str = _ROUTE) -> str:
    return (
        f"---\nkind: changed\nsurfaces: [{surfaces}]\nbreaking: true\nbreaks: [{breaks}]\n---\n\n"
        "The widgets route is gone.\n\n## Upgrade\n\nStop calling it.\n"
    )


_NOTE_PATH = "changes/unreleased/drop-widgets.md"


def _run(repo: _Repo, monkeypatch: pytest.MonkeyPatch, *args: str) -> Result:
    monkeypatch.chdir(repo.root)
    return CliRunner().invoke(main, list(args))


def _shipped(repo: _Repo, *, deprecated_in: dict[str, bool]) -> str:
    """Tag each release with a hub document carrying the route, deprecated or not; return a base commit."""
    for tag, deprecated in deprecated_in.items():
        repo.commit(f"chore: cut {tag}", hub=_spec(route=True, deprecated=deprecated))
        repo.git("tag", tag)
    return repo.git("rev-parse", "HEAD")


# --- the pure decision ----------------------------------------------------------------------


def _finding(*, deprecated: bool) -> Violation:
    return Violation("wire", _ROUTE, "surface path removed", deprecated)


def test_a_deprecated_finding_passes_only_when_the_change_acknowledges_a_break() -> None:
    findings = {"v0.2.0": [_finding(deprecated=True)]}
    assert [v.passes for v in gate.judge(findings, acknowledged=True, line=False)] == [True]
    assert [v.passes for v in gate.judge(findings, acknowledged=False, line=False)] == [False]


def test_an_undeprecated_finding_never_passes() -> None:
    assert [v.passes for v in gate.judge({"v0.2.0": [_finding(deprecated=False)]}, acknowledged=True, line=False)] == [
        False
    ]


def test_on_a_release_line_nothing_passes() -> None:
    assert [v.passes for v in gate.judge({"v0.2.0": [_finding(deprecated=True)]}, acknowledged=True, line=True)] == [
        False
    ]


def test_the_acknowledging_marker_reads_a_subject_with_or_without_a_scope() -> None:
    assert gate.is_acknowledged(["fix: a", "feat(runner)!: drop"])
    assert not gate.is_acknowledged(["feat(runner): add", "fix: wording ! not a marker"])


def test_an_opening_at_or_below_the_newest_stable_major_is_a_finding_naming_both() -> None:
    findings = gate.judge_window(Window("0.2", "1"), None, base_verdicts=[], head_verdicts=[], newest_stable_major=1)
    assert len(findings) == 1
    assert "opening 1" in findings[0].reason and "major 1" in findings[0].reason
    assert not gate.judge_window(Window("0.2", "2"), None, base_verdicts=[], head_verdicts=[], newest_stable_major=1)


# --- the CLI on throwaway repositories -----------------------------------------------------------


def test_a_removed_deprecated_route_passes_with_a_marked_commit_in_the_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    base = _shipped(repo, deprecated_in={"v0.2.0": True})
    repo.commit("feat!: remove the widgets route")
    result = _run(repo, monkeypatch, "--commits", f"{base}..HEAD")
    assert result.exit_code == 0, result.output
    assert "allowed" in result.output


def test_a_removed_deprecated_route_fails_without_a_marked_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    base = _shipped(repo, deprecated_in={"v0.2.0": True})
    repo.commit("feat: remove the widgets route")
    result = _run(repo, monkeypatch, "--commits", f"{base}..HEAD")
    assert result.exit_code == 1
    assert "BREAK" in result.output


def test_without_a_range_no_finding_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    _shipped(repo, deprecated_in={"v0.2.0": True})
    repo.commit("feat!: remove the widgets route")
    assert _run(repo, monkeypatch).exit_code == 1


def test_a_removal_fails_when_one_supported_release_does_not_mark_the_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    base = _shipped(repo, deprecated_in={"v0.2.0": False, "v0.3.0-rc.1": True})
    repo.commit("feat!: remove the widgets route")
    result = _run(repo, monkeypatch, "--commits", f"{base}..HEAD")
    assert result.exit_code == 1
    assert "supported releases: v0.2.0, v0.3.0-rc.1" in result.output


def test_a_line_holds_every_release_on_it_and_lets_nothing_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    base = _shipped(repo, deprecated_in={"v0.2.0-rc.1": True, "v0.2.0": True, "v0.3.0": True})
    repo.commit("feat!: remove the widgets route")
    result = _run(repo, monkeypatch, "--line", "release/0.2", "--commits", f"{base}..HEAD")
    assert result.exit_code == 1
    assert "supported releases: v0.2.0-rc.1, v0.2.0" in result.output


def test_an_additive_change_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    base = _shipped(repo, deprecated_in={"v0.2.0": False})
    repo.commit("feat: deprecate the route", hub=_spec(route=True, deprecated=True))
    result = _run(repo, monkeypatch, "--commits", f"{base}..HEAD")
    assert result.exit_code == 0, result.output
    assert "additive" in result.output


def test_a_floor_raised_to_a_line_that_deprecates_the_removal_passes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    base = _shipped(repo, deprecated_in={"v0.2.0": False, "v0.3.0": True})
    repo.commit("feat!: remove the widgets route", floor="0.3")
    result = _run(repo, monkeypatch, "--commits", f"{base}..HEAD")
    assert result.exit_code == 0, result.output


def test_the_same_removal_without_raising_the_floor_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    base = _shipped(repo, deprecated_in={"v0.2.0": False, "v0.3.0": True})
    repo.commit("feat!: remove the widgets route")
    assert _run(repo, monkeypatch, "--commits", f"{base}..HEAD").exit_code == 1


def test_a_floor_raised_with_no_finding_needing_it_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    base = _shipped(repo, deprecated_in={"v0.2.0": True, "v0.3.0": True})
    repo.commit("feat: raise the floor", hub=_spec(route=True, deprecated=True), floor="0.3")
    result = _run(repo, monkeypatch, "--commits", f"{base}..HEAD")
    assert result.exit_code == 1
    assert "floor raised from 0.2 to 0.3" in result.output


def test_a_lowered_floor_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    repo.commit("chore: base", floor="0.3")
    base = repo.git("rev-parse", "HEAD")
    repo.commit("feat: lower the floor", floor="0.2")
    result = _run(repo, monkeypatch, "--commits", f"{base}..HEAD")
    assert result.exit_code == 1
    assert "floor lowered from 0.3 to 0.2" in result.output


def test_an_opening_at_or_below_the_newest_stable_major_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    repo.commit("chore: base")
    repo.git("tag", "v1.0.0")
    (repo.root / _WINDOW).write_text('floor = "0.2"\nopening = "1"\n')
    repo.git("commit", "-am", "feat: reopen a shipped major")
    result = _run(repo, monkeypatch, "--commits", "HEAD~1..HEAD")
    assert result.exit_code == 1
    assert "opening 1" in result.output


def test_a_release_missing_a_document_has_no_baseline_for_it_and_the_rest_is_still_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    repo.commit("chore: cut", hub=_spec(route=True), drop=("contracts/config/hub.json",))
    repo.git("tag", "v0.2.0")
    repo.commit("feat: remove the route")
    result = _run(repo, monkeypatch)
    assert result.exit_code == 1
    assert "contracts/config/hub.json (config): no baseline" in result.output
    assert "BREAK" in result.output


def test_a_config_key_moved_from_pass_to_boot_breaks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def hub_config(lifetime: str) -> dict[str, object]:
        key = {"path": "a", "type": "string", "required": False, "default": None, "lifetime": lifetime}
        return {"daemon": "hub", "keys": [key], "paths": []}

    repo = _Repo(tmp_path / "r")
    repo.commit("chore: cut", files={"contracts/config/hub.json": hub_config("pass")})
    repo.git("tag", "v0.2.0")
    repo.commit("feat: hold the key for the boot", files={"contracts/config/hub.json": hub_config("boot")})
    result = _run(repo, monkeypatch)
    assert result.exit_code == 1
    assert "configuration key lifetime moved later from pass to boot" in result.output


def test_head_missing_a_document_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    repo.commit("chore: cut", drop=("contracts/store/hub.json",))
    result = _run(repo, monkeypatch)
    assert result.exit_code != 0
    assert "HEAD has no contracts/store/hub.json" in result.output


def test_head_missing_its_window_is_an_error_naming_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    repo.commit("chore: cut")
    (repo.root / _WINDOW).unlink()
    result = _run(repo, monkeypatch, "releases", "--json")
    assert result.exit_code != 0
    assert "cannot read the window file" in result.output
    assert _WINDOW in result.output


def test_releases_json_emits_the_baseline_shape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    _shipped(repo, deprecated_in={"v0.2.0-rc.1": False, "v0.2.0": False})
    repo.git("tag", "v0.3.0-rc.1")
    result = _run(repo, monkeypatch, "releases", "--json")
    assert result.exit_code == 0
    assert json.loads(result.stdout) == {
        "floor": "0.2",
        "opening": None,
        "releases": [
            {"tag": "v0.2.0", "line": "0.2", "stable": True, "oldest": True},
            {"tag": "v0.3.0-rc.1", "line": "0.3", "stable": False, "oldest": False},
        ],
    }


def test_releases_line_lists_the_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    _shipped(repo, deprecated_in={"v0.2.0-rc.1": False, "v0.2.0": False})
    result = _run(repo, monkeypatch, "releases", "--line", "release/0.2")
    assert result.output.split() == ["v0.2.0-rc.1", "v0.2.0"]


def test_an_empty_supported_set_exits_zero_and_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    repo.commit("chore: base")
    repo.git("tag", "v0.1.0-rc.1")
    listed = _run(repo, monkeypatch, "releases", "--json")
    assert listed.exit_code == 0 and json.loads(listed.stdout)["releases"] == []
    checked = _run(repo, monkeypatch)
    assert checked.exit_code == 0
    assert "no release is supported yet" in checked.output


def test_a_malformed_range_is_a_usage_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    repo.commit("chore: base")
    assert _run(repo, monkeypatch, "--commits", "HEAD").exit_code != 0


@pytest.mark.parametrize("args", [("releases",), ("releases", "--json"), ()])
def test_outside_a_git_repository_the_command_ends_with_a_one_line_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: tuple[str, ...]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    result = CliRunner().invoke(main, list(args))
    assert result.exit_code == 1
    assert result.output.startswith("Error: git rev-parse --show-toplevel failed")
    assert "Traceback" not in result.output


# --- inherited findings ---------------------------------------------------------------------------


def test_a_finding_the_base_already_carries_is_inherited_and_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    _shipped(repo, deprecated_in={"v0.2.0": False})
    repo.commit("feat: remove the widgets route")
    base = repo.git("rev-parse", "HEAD")
    repo.commit("feat: unrelated")
    result = _run(repo, monkeypatch, "--commits", f"{base}..HEAD")
    assert result.exit_code == 0, result.output
    assert "[inherited]" in result.output


def test_a_new_finding_beside_an_inherited_one_still_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    table: dict[str, object] = {"tables": {"t": {"columns": {}}}}
    repo.commit("chore: cut", hub=_spec(route=True), store=table)
    repo.git("tag", "v0.2.0")
    repo.commit("feat: remove the widgets route", store=table)
    base = repo.git("rev-parse", "HEAD")
    repo.commit("feat: drop the table")
    result = _run(repo, monkeypatch, "--commits", f"{base}..HEAD")
    assert result.exit_code == 1
    assert "[inherited] wire" in result.output and "[BREAK] store" in result.output


# --- a declared break on an open master ---------------------------------------------------------


def test_with_an_opening_a_marked_commit_and_a_matching_note_admit_an_undeprecated_break(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    base = _shipped(repo, deprecated_in={"v0.2.0": False})
    repo.commit("feat!: remove the widgets route", opening="1", notes={_NOTE_PATH: _note()})
    result = _run(repo, monkeypatch, "--commits", f"{base}..HEAD")
    assert result.exit_code == 0, result.output
    assert "[allowed]" in result.output


@pytest.mark.parametrize(
    ("message", "opening", "notes"),
    [
        ("feat!: remove the widgets route", "1", {}),
        ("feat: remove the widgets route", "1", {_NOTE_PATH: _note()}),
        ("feat!: remove the widgets route", None, {_NOTE_PATH: _note()}),
        ("feat!: remove the widgets route", "1", {_NOTE_PATH: _note(breaks="/api/fleet/other")}),
        ("feat!: remove the widgets route", "1", {_NOTE_PATH: _note(surfaces="http-api")}),
    ],
    ids=["no-note", "no-marker", "no-opening", "other-name", "other-surface"],
)
def test_an_undeprecated_break_fails_unless_opening_marker_and_note_all_agree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, message: str, opening: str | None, notes: dict[str, str]
) -> None:
    repo = _Repo(tmp_path / "r")
    base = _shipped(repo, deprecated_in={"v0.2.0": False})
    repo.commit(message, opening=opening, notes=notes)
    assert _run(repo, monkeypatch, "--commits", f"{base}..HEAD").exit_code == 1


def test_a_note_already_at_the_base_declares_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    _shipped(repo, deprecated_in={"v0.2.0": False})
    repo.commit("docs: note", opening="1", hub=_spec(route=True), notes={_NOTE_PATH: _note()})
    base = repo.git("rev-parse", "HEAD")
    repo.commit("feat!: remove the widgets route", opening="1")
    assert _run(repo, monkeypatch, "--commits", f"{base}..HEAD").exit_code == 1


# --- tag mode -----------------------------------------------------------------------------------


class _BreaksFile(TypedDict):
    tag: str
    breaks: list[dict[str, object]]


def _breaks_file(repo: _Repo) -> _BreaksFile:
    return json.loads((repo.root / "compat-breaks.json").read_text())


def test_a_tag_with_nothing_let_through_writes_an_empty_breaks_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    _shipped(repo, deprecated_in={"v0.2.0-rc.1": False})
    repo.commit("feat: add things", hub=_spec(route=True))
    result = _run(repo, monkeypatch, "--tag", "0.2.0-rc.2")
    assert result.exit_code == 0, result.output
    assert _breaks_file(repo) == {"tag": "v0.2.0-rc.2", "breaks": []}


def test_a_candidate_above_every_stable_major_admits_a_declared_break_and_names_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    _shipped(repo, deprecated_in={"v0.2.0-rc.1": False})
    repo.commit("feat!: remove the widgets route", notes={_NOTE_PATH: _note()})
    result = _run(repo, monkeypatch, "--tag", "0.2.0-rc.2")
    assert result.exit_code == 0, result.output
    assert _breaks_file(repo)["breaks"] == [
        {
            "release": "v0.2.0-rc.1",
            "surface": "wire",
            "where": _ROUTE,
            "reason": "surface path removed",
            "allowance": None,
        }
    ]


def test_a_tag_fails_the_same_break_without_its_note_and_still_writes_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    _shipped(repo, deprecated_in={"v0.2.0-rc.1": False})
    repo.commit("feat!: remove the widgets route")
    assert _run(repo, monkeypatch, "--tag", "0.2.0-rc.2").exit_code == 1
    assert _breaks_file(repo)["breaks"] == []


def test_a_tag_reads_the_marker_and_note_over_each_releases_own_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    _shipped(repo, deprecated_in={"v0.2.0-rc.1": False})
    repo.commit("feat!: remove the widgets route", notes={_NOTE_PATH: _note()})
    repo.git("tag", "v0.2.0-rc.2")
    repo.commit("feat: more")
    result = _run(repo, monkeypatch, "--tag", "0.2.0-rc.3", "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["releases"] == ["v0.2.0-rc.2"]


def test_a_minor_at_or_below_a_stable_major_admits_only_a_deprecated_break(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    _shipped(repo, deprecated_in={"v0.2.0": False, "v0.3.0": True})
    repo.git("tag", "v1.0.0")
    repo.commit("feat!: remove the widgets route", notes={_NOTE_PATH: _note()})
    assert _run(repo, monkeypatch, "--tag", "1.1.0").exit_code == 1


def test_a_major_above_the_newest_stable_admits_a_declared_break(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    _shipped(repo, deprecated_in={"v0.2.0": False})
    repo.git("tag", "v1.0.0")
    repo.commit("feat!: remove the widgets route", notes={_NOTE_PATH: _note()})
    assert _run(repo, monkeypatch, "--tag", "2.0.0").exit_code == 0


def test_a_patch_admits_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    _shipped(repo, deprecated_in={"v0.2.0": True})
    repo.commit("feat!: remove the widgets route", notes={_NOTE_PATH: _note()})
    assert _run(repo, monkeypatch, "--tag", "0.2.1").exit_code == 1


def test_a_tag_excludes_itself_from_the_supported_releases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    _shipped(repo, deprecated_in={"v0.2.0-rc.1": False})
    repo.commit("feat: more")
    repo.git("tag", "v0.2.0-rc.2")
    result = _run(repo, monkeypatch, "--tag", "0.2.0-rc.2", "--json")
    assert json.loads(result.stdout)["releases"] == ["v0.2.0-rc.1"]


def test_a_stable_tag_is_held_to_what_its_candidates_were_never_to_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    _shipped(repo, deprecated_in={"v0.2.0": False, "v0.3.0": False})
    repo.commit("chore: cut 0.4.0")
    repo.git("tag", "v0.4.0-rc.1")
    candidate = _run(repo, monkeypatch, "--tag", "0.4.0-rc.1", "--json")
    stable = _run(repo, monkeypatch, "--tag", "0.4.0", "--json")
    assert json.loads(candidate.stdout)["releases"] == ["v0.2.0", "v0.3.0"]
    assert json.loads(stable.stdout)["releases"] == ["v0.2.0", "v0.3.0"]
    listed = _run(repo, monkeypatch, "releases", "--json", "--tag", "0.4.0")
    assert [r["tag"] for r in json.loads(listed.stdout)["releases"]] == ["v0.2.0", "v0.3.0"]


def test_a_candidate_is_still_held_to_its_earlier_candidates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    _shipped(repo, deprecated_in={"v0.2.0": False, "v0.3.0-rc.1": False})
    repo.commit("feat: more")
    result = _run(repo, monkeypatch, "--tag", "0.3.0-rc.2", "--json")
    assert json.loads(result.stdout)["releases"] == ["v0.2.0", "v0.3.0-rc.1"]


def test_releases_with_a_tag_leaves_that_tag_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    _shipped(repo, deprecated_in={"v0.2.0-rc.1": False})
    repo.commit("feat: more")
    repo.git("tag", "v0.2.0-rc.2")
    tagged = _run(repo, monkeypatch, "releases", "--json", "--tag", "0.2.0-rc.2")
    assert [r["tag"] for r in json.loads(tagged.stdout)["releases"]] == ["v0.2.0-rc.1"]
    untagged = _run(repo, monkeypatch, "releases", "--json")
    assert [r["tag"] for r in json.loads(untagged.stdout)["releases"]] == ["v0.2.0-rc.2"]


def test_releases_with_a_malformed_tag_is_a_usage_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    repo.commit("chore: base")
    assert _run(repo, monkeypatch, "releases", "--tag", "banana").exit_code == 2


@pytest.mark.parametrize("extra", [("--commits", "HEAD~1..HEAD"), ("--line", "release/0.2")])
def test_a_tag_cannot_be_combined_with_a_range_or_a_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: tuple[str, ...]
) -> None:
    repo = _Repo(tmp_path / "r")
    repo.commit("chore: base")
    result = _run(repo, monkeypatch, "--tag", "0.2.0", *extra)
    assert result.exit_code == 2 and "--tag cannot be combined" in result.output


def test_a_malformed_tag_is_a_usage_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    repo.commit("chore: base")
    assert _run(repo, monkeypatch, "--tag", "banana").exit_code == 2


# --- --json -------------------------------------------------------------------------------------


def test_json_emits_every_finding_with_its_verdict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    base = _shipped(repo, deprecated_in={"v0.2.0": True})
    repo.commit("feat: remove the widgets route")
    result = _run(repo, monkeypatch, "--commits", f"{base}..HEAD", "--json")
    assert result.exit_code == 1
    assert json.loads(result.stdout) == {
        "releases": ["v0.2.0"],
        "findings": [
            {
                "release": "v0.2.0",
                "surface": "wire",
                "where": _ROUTE,
                "reason": "surface path removed",
                "deprecated": True,
                "inherited": False,
                "passes": False,
                "allowance": None,
            }
        ],
        "window": [],
        "allowances": [],
    }


# --- the pure decision, with inheritance and declaration -----------------------------------------


def test_a_declared_break_passes_only_when_declarable_and_acknowledged() -> None:
    findings = {"v0.2.0": [_finding(deprecated=False)]}
    declared = {("wire", _ROUTE)}

    def passes(*, acknowledged: bool, declarable: bool) -> bool:
        verdicts = gate.judge(findings, acknowledged=acknowledged, line=False, declarable=declarable, declared=declared)
        return verdicts[0].passes

    assert passes(acknowledged=True, declarable=True)
    assert not passes(acknowledged=True, declarable=False)
    assert not passes(acknowledged=False, declarable=True)


def test_an_inherited_finding_passes_even_on_a_line() -> None:
    inherited = {("v0.2.0", "wire", _ROUTE, "surface path removed")}
    verdict = gate.judge({"v0.2.0": [_finding(deprecated=False)]}, acknowledged=False, line=True, inherited=inherited)[
        0
    ]
    assert verdict.passes and verdict.inherited


def test_a_new_kind_of_break_on_an_inherited_name_is_not_inherited() -> None:
    inherited = {("v0.2.0", "wire", _ROUTE, "an earlier reason")}
    verdict = gate.judge({"v0.2.0": [_finding(deprecated=False)]}, acknowledged=False, line=False, inherited=inherited)[
        0
    ]
    assert not verdict.passes and not verdict.inherited


# --- the open mark and recorded allowances ---------------------------------------------------------

_STATE_GAIN = ("wire", "State", "response enum gained value(s) ['paused']")
_ALLOWANCES = "contracts/compat/allowances.toml"


def _enum_spec(values: list[str], *, marked: bool = False) -> Document:
    """A wire route answering a ``Widget`` whose ``state`` is the ``State`` enum, open-marked or not."""
    position: Schema = {"$ref": "#/components/schemas/State"}
    if marked:
        position["x-blizzard-open"] = True
    widget: Schema = {"$ref": "#/components/schemas/Widget"}
    return {
        "paths": {_ROUTE: {"get": {"responses": {"200": {"content": {"application/json": {"schema": widget}}}}}}},
        "components": {
            "schemas": {
                "Widget": {"type": "object", "properties": {"state": position}},
                "State": {"type": "string", "enum": values},
            }
        },
    }


def _allowance(line: str = "0.2", *, where: str = "State") -> str:
    surface, _where, reason = _STATE_GAIN
    return (
        f'[[allowance]]\nline = "{line}"\nsurface = "{surface}"\nwhere = "{where}"\nreason = "{reason}"\n'
        'because = "its one consumer shows an unknown state raw"\n'
    )


def _cut(repo: _Repo, *tags: str, marked: bool = False) -> None:
    for tag in tags:
        repo.commit(f"chore: cut {tag}", hub=_enum_spec(["ready"], marked=marked))
        repo.git("tag", tag)


def _gain(repo: _Repo, *, allowances: str | None = None, floor: str = "0.2") -> None:
    notes = {_ALLOWANCES: allowances} if allowances is not None else None
    repo.commit(
        "feat: a widget can be paused", hub=_enum_spec(["ready", "paused"], marked=True), notes=notes, floor=floor
    )


def test_a_gain_against_a_release_that_marked_its_position_open_is_additive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    _cut(repo, "v0.2.0", marked=True)
    _gain(repo)
    result = _run(repo, monkeypatch)
    assert result.exit_code == 0, result.output
    assert "openapi/hub.openapi.json (wire, http-api): additive" in result.output


def test_the_same_gain_against_a_release_that_did_not_mark_it_is_a_break(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    _cut(repo, "v0.2.0")
    _gain(repo)
    result = _run(repo, monkeypatch)
    assert result.exit_code == 1
    assert "[BREAK] wire State: response enum gained value(s) ['paused']" in result.output


def test_an_allowance_passes_its_finding_under_its_own_state_with_its_because(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    _cut(repo, "v0.2.0")
    _gain(repo, allowances=_allowance())
    result = _run(repo, monkeypatch)
    assert result.exit_code == 0, result.output
    assert "[allowance] wire State: response enum gained value(s) ['paused']" in result.output
    assert "because (line 0.2): its one consumer shows an unknown state raw" in result.output


def test_a_tag_on_a_later_line_admits_the_allowance_and_keeps_it_in_both_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    _cut(repo, "v0.2.0")
    _gain(repo, allowances=_allowance())
    result = _run(repo, monkeypatch, "--tag", "0.3.0", "--json")
    assert result.exit_code == 0, result.output
    allowance = {"line": "0.2", "because": "its one consumer shows an unknown state raw"}
    surface, where, reason = _STATE_GAIN
    assert _breaks_file(repo)["breaks"] == [
        {"release": "v0.2.0", "surface": surface, "where": where, "reason": reason, "allowance": allowance}
    ]
    [finding] = json.loads(result.stdout)["findings"]
    assert finding["passes"] and not finding["inherited"] and finding["allowance"] == allowance


def test_a_patch_of_a_later_line_admits_the_allowance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    _cut(repo, "v0.2.0")
    _gain(repo, allowances=_allowance())
    assert _run(repo, monkeypatch, "--tag", "0.3.1").exit_code == 0


def test_a_candidate_on_the_allowances_own_line_admits_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    _cut(repo, "v0.2.0")
    _gain(repo, allowances=_allowance())
    result = _run(repo, monkeypatch, "--tag", "0.2.1")
    assert result.exit_code == 1
    assert "[BREAK] wire State" in result.output
    assert _breaks_file(repo)["breaks"] == []


def test_an_allowance_admits_its_finding_against_no_other_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    _cut(repo, "v0.2.0", "v0.3.0")
    _gain(repo, allowances=_allowance())
    result = _run(repo, monkeypatch, "--tag", "0.4.0", "--json")
    assert result.exit_code == 1
    verdicts = {f["release"]: (f["passes"], f["allowance"] is not None) for f in json.loads(result.stdout)["findings"]}
    assert verdicts == {"v0.2.0": (True, True), "v0.3.0": (False, False)}


def test_an_allowance_for_a_line_outside_the_window_fails_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    _cut(repo, "v0.1.0", "v0.2.0", marked=True)
    _gain(repo, allowances=_allowance("0.1"))
    result = _run(repo, monkeypatch, "--json")
    assert result.exit_code == 1
    [stale] = json.loads(result.stdout)["allowances"]
    assert stale["line"] == "0.1" and stale["problem"] == "line 0.1 is outside the window"


def test_an_allowance_matching_no_finding_of_its_lines_judged_release_fails_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    _cut(repo, "v0.2.0")
    _gain(repo, allowances=_allowance(where="Other"))
    result = _run(repo, monkeypatch, "--tag", "0.3.0")
    assert result.exit_code == 1
    assert "allowance: [BREAK] line 0.2 wire Other:" in result.output
    assert "matches no finding against v0.2.0" in result.output


def test_a_line_run_leaves_an_in_window_allowance_for_another_line_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    _cut(repo, "v0.2.0", "v0.3.0", marked=True)
    _gain(repo, allowances=_allowance())
    assert _run(repo, monkeypatch, "--line", "release/0.3").exit_code == 0
    assert _run(repo, monkeypatch).exit_code == 1


def test_a_line_run_admits_no_allowance_for_its_own_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    _cut(repo, "v0.2.0")
    _gain(repo, allowances=_allowance())
    result = _run(repo, monkeypatch, "--line", "release/0.2")
    assert result.exit_code == 1
    assert "[BREAK] wire State" in result.output


def test_a_malformed_allowance_file_is_an_error_naming_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    _cut(repo, "v0.2.0")
    _gain(repo, allowances='[[allowance]]\nline = "0.2"\n')
    result = _run(repo, monkeypatch)
    assert result.exit_code == 1
    assert "allowances.toml: allowance 1 needs exactly" in result.output


def test_a_patch_cut_on_the_allowances_line_keeps_it_matching_with_no_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    _cut(repo, "v0.2.0")
    _gain(repo, allowances=_allowance())
    repo.git("tag", "v0.2.1", "HEAD~1")
    result = _run(repo, monkeypatch, "--json")
    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert document["releases"] == ["v0.2.1"] and document["allowances"] == []
    [finding] = document["findings"]
    assert finding["release"] == "v0.2.1" and finding["allowance"]["line"] == "0.2"
    assert _run(repo, monkeypatch, "--tag", "0.3.0").exit_code == 0
    assert _run(repo, monkeypatch, "--tag", "0.2.2").exit_code == 1


def test_an_allowance_line_must_be_major_dot_minor() -> None:
    for line in ("v0.2.0", "0.2.0", "0.02"):
        with pytest.raises(allowances.AllowanceError, match="is not a release line"):
            allowances.parse(_allowance(line), "allowances.toml")


def test_an_allowed_finding_passes_even_on_a_line_and_carries_its_allowance() -> None:
    entry = allowances.Allowance("0.2", "wire", _ROUTE, "surface path removed", "nothing reads it")
    verdict = gate.judge(
        {"v0.2.0": [_finding(deprecated=False)]},
        acknowledged=False,
        line=True,
        allowed=allowances.admitting([entry], None, ["v0.2.0"]),
    )[0]
    assert verdict.passes and verdict.allowance == entry and not verdict.inherited


def test_an_allowance_admits_only_for_a_candidate_above_its_line_against_that_lines_releases() -> None:
    entry = allowances.Allowance("0.2", "wire", _ROUTE, "surface path removed", "nothing reads it")
    judged = ["v0.2.1", "v0.3.0"]
    admitted = {("v0.2.1", "wire", _ROUTE, "surface path removed"): entry}
    assert allowances.admitting([entry], None, judged) == admitted
    assert allowances.admitting([entry], (0, 3), judged) == admitted
    assert allowances.admitting([entry], (0, 2), judged) == {}
    assert allowances.admitting([entry], (0, 1), judged) == {}


# --- a patch inherits its line's own breaks ---------------------------------------------------------


def _opened(tmp_path: Path) -> _Repo:
    """``v0.2.0`` with a deprecated widgets route, and ``v0.3.0``, which removed it."""
    repo = _Repo(tmp_path / "r")
    _shipped(repo, deprecated_in={"v0.2.0": True})
    repo.commit("feat!: remove the widgets route", notes={_NOTE_PATH: _note()})
    repo.git("tag", "v0.3.0")
    return repo


@pytest.mark.parametrize("version", ["0.3.1-rc.1", "0.3.1"])
def test_a_patch_inherits_a_break_its_line_shipped_and_lists_it(
    version: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _opened(tmp_path)
    repo.commit("fix: one thing")
    printed = _run(repo, monkeypatch, "--tag", version)
    assert printed.exit_code == 0, printed.output
    assert f"[inherited] wire {_ROUTE}: surface path removed" in printed.output
    [finding] = json.loads(_run(repo, monkeypatch, "--tag", version, "--json").stdout)["findings"]
    assert finding["release"] == "v0.2.0" and finding["inherited"] and finding["passes"]
    assert _breaks_file(repo)["breaks"] == [
        {
            "release": "v0.2.0",
            "surface": "wire",
            "where": _ROUTE,
            "reason": "surface path removed",
            "allowance": None,
        }
    ]


def test_the_opening_release_itself_is_judged_as_before(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _opened(tmp_path)
    opening = _run(repo, monkeypatch, "--tag", "0.3.0")
    assert opening.exit_code == 0 and f"[allowed] wire {_ROUTE}" in opening.output
    unmarked = _Repo(tmp_path / "unmarked")
    _shipped(unmarked, deprecated_in={"v0.2.0": True})
    unmarked.commit("feat: remove the widgets route")
    unmarked.git("tag", "v0.3.0")
    refused = _run(unmarked, monkeypatch, "--tag", "0.3.0")
    assert refused.exit_code == 1 and f"[BREAK] wire {_ROUTE}" in refused.output


def test_the_next_minor_and_an_untagged_run_inherit_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    _shipped(repo, deprecated_in={"v0.2.0": False})
    repo.commit("feat!: remove the widgets route")
    repo.git("tag", "v0.3.0")
    repo.commit("feat: more")
    for args in (("--tag", "0.4.0"), (), ("--commits", "v0.2.0..HEAD")):
        result = _run(repo, monkeypatch, *args)
        assert result.exit_code == 1 and f"[BREAK] wire {_ROUTE}" in result.output, args


def test_a_break_new_in_the_patch_is_refused_beside_an_inherited_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = "/api/fleet/gadgets"
    gadgets: Operation = {"deprecated": True, "responses": {"204": {}}}
    both, one = _spec(route=True, deprecated=True), _empty_spec()
    both["paths"] = {**both.get("paths", {}), other: {"get": gadgets}}
    one["paths"] = {other: {"get": gadgets}}
    repo = _Repo(tmp_path / "r")
    for tag, hub in (("v0.2.0", both), ("v0.3.0", one)):
        repo.commit(f"feat!: cut {tag}", hub=hub)
        repo.git("tag", tag)
    repo.commit("fix!: remove the gadgets route", notes={_NOTE_PATH: _note(breaks=other)})
    result = _run(repo, monkeypatch, "--tag", "0.3.1")
    assert result.exit_code == 1
    assert f"[inherited] wire {_ROUTE}" in result.output and f"[BREAK] wire {other}" in result.output
    assert {entry["where"] for entry in _breaks_file(repo)["breaks"]} == {_ROUTE}


def test_a_wider_break_in_an_inherited_place_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    _cut(repo, "v0.2.0")
    _gain(repo)
    repo.git("tag", "v0.3.0")
    _gain(repo)
    assert _run(repo, monkeypatch, "--tag", "0.3.1").exit_code == 0
    repo.commit("fix: a widget can stop", hub=_enum_spec(["ready", "paused", "stopped"], marked=True))
    result = _run(repo, monkeypatch, "--tag", "0.3.1")
    assert result.exit_code == 1
    assert "[BREAK] wire State: response enum gained value(s) ['paused', 'stopped']" in result.output


def test_a_patch_may_not_drop_what_an_earlier_patch_added(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    for tag, route in (("v0.2.0", False), ("v0.3.0", False), ("v0.3.1", True)):
        repo.commit(f"chore: cut {tag}", hub=_spec(route=route))
        repo.git("tag", tag)
    repo.commit("fix: drop the widgets route")
    result = _run(repo, monkeypatch, "--tag", "0.3.2")
    assert result.exit_code == 1 and f"[BREAK] wire {_ROUTE}" in result.output


def test_a_patch_whose_line_has_no_opening_tag_inherits_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _opened(tmp_path)
    repo.git("tag", "-d", "v0.3.0")
    repo.commit("fix: one thing")
    assert _run(repo, monkeypatch, "--tag", "0.3.1").exit_code == 1


_SSE_MANIFEST = "contracts/sse/manifest.json"
_SSE_KIND = "contracts/sse/chunk-changed.json"


def _stream(*fields: str) -> dict[str, object]:
    """The files of a hub scope listing one kind whose one case carries ``fields``."""
    return {_SSE_MANIFEST: {"kinds": ["chunk-changed"]}, _SSE_KIND: {"case": dict.fromkeys(fields, 1)}}


def test_a_composed_document_is_read_at_head_and_at_a_release_tag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    repo.commit("chore: cut", files=_stream("chunk_id", "status"))
    repo.git("tag", "v0.2.0")
    repo.commit("feat: drop a field", files=_stream("chunk_id"))
    result = _run(repo, monkeypatch)
    assert result.exit_code == 1
    assert "[BREAK] event-stream hub chunk-changed.status: frame field removed" in result.output


def test_an_added_field_in_a_composed_document_is_additive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _Repo(tmp_path / "r")
    repo.commit("chore: cut", files=_stream("chunk_id"))
    repo.git("tag", "v0.2.0")
    repo.commit("feat: add a field", files=_stream("chunk_id", "status"))
    result = _run(repo, monkeypatch)
    assert result.exit_code == 0
    assert f"{_SSE_MANIFEST} (event-stream): additive" in result.output


def test_a_release_without_a_composed_documents_manifest_has_no_baseline_for_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    repo.commit("chore: cut", drop=(_SSE_MANIFEST,))
    repo.git("tag", "v0.2.0")
    repo.commit("feat: add the stream", files=_stream("chunk_id"))
    result = _run(repo, monkeypatch)
    assert result.exit_code == 0
    assert f"{_SSE_MANIFEST} (event-stream): no baseline" in result.output


def test_head_missing_a_composed_documents_manifest_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    repo.commit("chore: cut", drop=(_SSE_MANIFEST,))
    result = _run(repo, monkeypatch)
    assert result.exit_code != 0
    assert f"HEAD has no {_SSE_MANIFEST}" in result.output

"""blizzard:unit-test for the native client availability note — it cuts and renders once beside the service notes,
whether it updates the pending source-build note or a cut carried that note first and a fresh one follows."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from tests.support.change_notes_repo import commit, git, repo
from tests.support.compat_stub import stub_compat
from winter_fleet.tools.change_notes.cli import main

# Re-exported so pytest resolves the shared `repo` fixture here; the tests request it by name.
_FIXTURES = (repo,)

_NOTE = (
    "---\nkind: added\nsurfaces: [cli]\n---\n\n"
    "Each release attaches `winter hub` and `winter runner` as separate downloads for Linux and macOS on x86_64 and "
    "ARM64, so a machine installs only the client it needs "
    "([install.md](../../docs/install.md#installing-a-fleet-client)).\n"
)
_SERVICE = "---\nkind: fixed\nsurfaces: [http-api]\n---\n\nThe hub answers faster.\n"
_SOURCE_BUILD = (
    "---\nkind: added\nsurfaces: [cli]\n---\n\n"
    "Build `winter hub` and `winter runner` from source to operate running Blizzard daemons.\n"
)
_AVAILABILITY = "as separate downloads for Linux and macOS on x86_64 and ARM64"


def _invoke(*args: str) -> Result:
    return CliRunner().invoke(main, list(args))


def _cut(repo: Path, version: str) -> None:
    cut = _invoke("cut", version)
    assert cut.exit_code == 0, cut.output
    (repo / "compat-breaks.json").unlink(missing_ok=True)
    git(repo, "add", "-A")
    git(repo, "commit", "-m", f"chore(release): cut {version}\n\nRelease-Cut: {version}")
    git(repo, "tag", f"v{version}-rc.1")


def _render(tag: str) -> str:
    rendered = _invoke("render", tag)
    assert rendered.exit_code == 0, rendered.output
    return rendered.stdout


@pytest.fixture
def released(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    stub_compat(tmp_path, monkeypatch, supported=("v0.1.1", "v0.2.0"), breaks=[])
    monkeypatch.chdir(repo)
    return repo


def test_without_an_intervening_cut_the_pending_note_renders_once_beside_the_service_notes(released: Path) -> None:
    commit(
        released,
        "feat(cli): publish the clients",
        {"changes/unreleased/native-fleet-clients.md": _NOTE, "changes/unreleased/service.md": _SERVICE},
    )
    _cut(released, "0.3.0")

    body = _render("v0.3.0-rc.1")
    assert body.count(_AVAILABILITY) == 1
    assert "The hub answers faster." in body
    assert "from source to operate" not in body


def test_after_an_intervening_cut_a_fresh_note_renders_once_and_the_shipped_one_stays_in_its_release(
    released: Path,
) -> None:
    commit(released, "feat(cli): build the clients", {"changes/unreleased/native-fleet-clients.md": _SOURCE_BUILD})
    _cut(released, "0.3.0")
    commit(
        released,
        "feat(cli): publish the clients",
        {
            "changes/unreleased/native-fleet-client-downloads.md": _NOTE,
            "changes/unreleased/service.md": _SERVICE,
        },
    )
    _cut(released, "0.4.0")

    assert (released / "changes/0.3.0/native-fleet-clients.md").read_text() == _SOURCE_BUILD
    body = _render("v0.4.0-rc.1")
    assert body.count(_AVAILABILITY) == 1
    assert "The hub answers faster." in body
    assert "from source to operate" not in body
    assert "from source to operate" in _render("v0.3.0-rc.1")

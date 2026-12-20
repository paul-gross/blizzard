"""blizzard:unit-test for the promotion note selector — the pure selector, and the client and service notes a candidate
cuts and renders over a real repository before its stable promotion publishes that candidate's body."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from tests.support.change_notes_repo import commit, git, repo
from tests.support.compat_stub import entry, stub_compat
from winter_fleet.tools.change_notes.cli import main
from winter_fleet.tools.change_notes.promotion import (
    CandidateRelease,
    PromotionRefused,
    parse_candidate_release,
    select,
)

# Re-exported so pytest resolves the shared `repo` fixture here; the tests request it by name.
_FIXTURES = (repo,)

_BODY = "## Upgrade notes\r\n\r\nKeep the CRLF and the trailing space. \n"
_DIGEST = hashlib.sha256(_BODY.encode("utf-8")).hexdigest()
_REGISTRY = "src/winter_fleet/foundation/flags/registry.toml"
_FLAG_OFF = '[flag.alpha]\ndefault = "off"\nsummary = "Alpha capability"\n'
_UPGRADE_DOC = "# Upgrading\n\n## Upgrading to the next release\n\n### Runner verb renamed\n\nRename it.\n\n## Upgrading to 0.2.0\n\n"
_BREAK = "winter runner old"
_NOTES = {
    "changes/unreleased/hub-client.md": "---\nkind: added\nsurfaces: [cli]\nflag: alpha\n---\n\n`winter hub` gains alpha.\n",
    "changes/unreleased/runner-client.md": "---\nkind: fixed\nsurfaces: [cli]\n---\n\n`winter runner` stops hanging.\n",
    "changes/unreleased/both-clients.md": "---\nkind: changed\nsurfaces: [cli]\n---\n\nBoth clients print ids.\n",
    "changes/unreleased/service.md": "---\nkind: fixed\nsurfaces: [http-api]\n---\n\nThe hub answers faster.\n",
    "changes/unreleased/runner-verb.md": (
        "---\nkind: changed\nsurfaces: [cli]\nbreaking: true\n"
        f"breaks: ['{_BREAK}']\nupgrade-guide: runner-verb-renamed\n---\n\n"
        "`winter runner old` is now `winter runner new`.\n\n## Upgrade\n\nCall `winter runner new`.\n"
    ),
}


def _release(tag: str = "v0.3.0-rc.1", *, body: str | None = _BODY, prerelease: bool = True) -> CandidateRelease:
    return CandidateRelease(tag=tag, prerelease=prerelease, draft=False, body=body)


def test_select_returns_the_candidate_body_bytes_unchanged() -> None:
    assert select("v0.3.0", "v0.3.0-rc.1", _DIGEST, _release()) == _BODY.encode("utf-8")


@pytest.mark.parametrize(
    ("stable", "candidate", "digest", "release", "reason"),
    [
        ("v0.3.0-rc.2", "v0.3.0-rc.1", _DIGEST, _release(), "not a stable release tag"),
        ("v0.3.0", "v0.2.0-rc.1", _DIGEST, _release("v0.2.0-rc.1"), "not a candidate of v0.3.0"),
        ("v0.3.0", "v0.3.0", _DIGEST, _release("v0.3.0"), "not a candidate of v0.3.0"),
        ("v0.3.0", "v0.3.0-rc.1", _DIGEST, _release("v0.3.0-rc.2"), "not the verified candidate"),
        ("v0.3.0", "v0.3.0-rc.1", _DIGEST, _release(prerelease=False), "not a published prerelease"),
        ("v0.3.0", "v0.3.0-rc.1", _DIGEST, _release(body=""), "no release notes"),
        ("v0.3.0", "v0.3.0-rc.1", _DIGEST, _release(body=_BODY + "edited"), "SHA-256 does not match"),
        ("v0.3.0", "v0.3.0-rc.1", _DIGEST.upper(), _release(), "not a lowercase hex"),
    ],
)
def test_select_refuses_anything_but_the_proved_candidate(
    stable: str, candidate: str, digest: str, release: CandidateRelease, reason: str
) -> None:
    with pytest.raises(PromotionRefused, match=reason):
        select(stable, candidate, digest, release)


def test_a_draft_is_refused() -> None:
    draft = CandidateRelease(tag="v0.3.0-rc.1", prerelease=True, draft=True, body=_BODY)
    with pytest.raises(PromotionRefused, match="not a published prerelease"):
        select("v0.3.0", "v0.3.0-rc.1", _DIGEST, draft)


def test_parse_candidate_release_reads_the_github_response_and_refuses_a_malformed_one() -> None:
    text = json.dumps({"tag_name": "v0.3.0-rc.1", "prerelease": True, "draft": False, "body": _BODY, "id": 7})
    assert parse_candidate_release(text) == _release()
    with pytest.raises(PromotionRefused, match="tag_name"):
        parse_candidate_release(json.dumps({"tag_name": "v0.3.0-rc.1"}))
    with pytest.raises(PromotionRefused, match="not JSON"):
        parse_candidate_release("{")


def _breaks(repo: Path, tag: str, *, named: bool = True) -> str:
    where = _BREAK if named else "winter runner gone"
    path = repo.parent / f"breaks-{tag}.json"
    path.write_text(json.dumps({"tag": tag, "breaks": [entry("v0.2.0", "cli", where)]}))
    return str(path)


def _invoke(*args: str) -> Result:
    return CliRunner().invoke(main, list(args))


@pytest.fixture
def promoted(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A candidate cut with client, service and upgrade notes on the commit that turns ``alpha`` on, tagged as both
    ``v0.3.0-rc.1`` and its stable promotion ``v0.3.0``."""
    commit(
        repo,
        "feat(cli)!: client and service changes",
        {_REGISTRY: _FLAG_OFF, "docs/upgrade.md": _UPGRADE_DOC, **_NOTES},
    )
    commit(repo, "feat: turn alpha on", {_REGISTRY: _FLAG_OFF.replace('"off"', '"on"')})
    stub_compat(tmp_path, monkeypatch, supported=("v0.1.0", "v0.1.1"), breaks=[entry("v0.2.0", "cli", _BREAK)])
    monkeypatch.chdir(repo)
    cut = _invoke("cut", "0.3.0")
    assert cut.exit_code == 0, cut.output
    assert sorted(p.name for p in (repo / "changes/0.3.0").iterdir()) == sorted(Path(p).name for p in _NOTES)
    (repo / "compat-breaks.json").unlink()
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "chore(release): cut 0.3.0\n\nRelease-Cut: 0.3.0")
    git(repo, "tag", "v0.3.0-rc.1")
    git(repo, "tag", "v0.3.0")
    return repo


def _candidate_body(repo: Path) -> str:
    candidate = _invoke("render", "v0.3.0-rc.1", "--breaks", _breaks(repo, "v0.3.0-rc.1"))
    assert candidate.exit_code == 0, candidate.output
    return candidate.stdout


def _release_file(repo: Path, body: str, tag: str = "v0.3.0-rc.1") -> str:
    path = repo.parent / "release.json"
    path.write_text(json.dumps({"tag_name": tag, "prerelease": True, "draft": False, "body": body}))
    return str(path)


def _promote(
    repo: Path, body: str, *, digest: str | None = None, tag: str = "v0.3.0-rc.1", named: bool = True
) -> Result:
    return _invoke(
        "render",
        "v0.3.0",
        "--breaks",
        _breaks(repo, "v0.3.0", named=named),
        "--promote-from",
        "v0.3.0-rc.1",
        "--notes-sha256",
        digest or hashlib.sha256(body.encode("utf-8")).hexdigest(),
        "--candidate-release",
        _release_file(repo, body, tag),
    )


def test_a_candidate_renders_client_service_and_upgrade_notes_with_its_flag(promoted: Path) -> None:
    body = _candidate_body(promoted)
    for text in (
        "`winter hub` gains alpha.",
        "`winter runner` stops hanging.",
        "Both clients print ids.",
        "The hub answers faster.",
        "Call `winter runner new`.",
    ):
        assert text in body
    assert "## Turned on\n\n- Alpha capability" in body


def test_the_promotion_publishes_the_candidate_body_byte_for_byte_though_the_stable_render_omits_the_flag(
    promoted: Path,
) -> None:
    body = _candidate_body(promoted)
    stable = _invoke("render", "v0.3.0", "--breaks", _breaks(promoted, "v0.3.0"))
    assert stable.exit_code == 0, stable.output
    assert "## Turned on" not in stable.stdout
    promotion = _promote(promoted, body)
    assert promotion.exit_code == 0, promotion.output
    assert promotion.stdout_bytes == body.encode("utf-8")


def test_an_unmarked_stable_render_is_unchanged(promoted: Path) -> None:
    plain = _invoke("render", "v0.3.0", "--breaks", _breaks(promoted, "v0.3.0"))
    assert plain.exit_code == 0
    assert "## Turned on" not in plain.stdout
    assert "`winter hub` gains alpha." in plain.stdout


def test_the_promotion_refuses_a_wrong_tag_a_changed_body_and_an_unnamed_break(promoted: Path) -> None:
    body = _candidate_body(promoted)
    wrong_tag = _promote(promoted, body, tag="v0.3.0-rc.2")
    assert wrong_tag.exit_code == 1 and "not the verified candidate" in wrong_tag.stderr
    changed = _promote(promoted, body + "edited\n", digest=hashlib.sha256(body.encode("utf-8")).hexdigest())
    assert changed.exit_code == 1 and "SHA-256 does not match" in changed.stderr
    unnamed = _promote(promoted, body, named=False)
    assert unnamed.exit_code == 1 and "winter runner gone" in unnamed.stderr
    assert unnamed.stdout == ""


def test_a_partial_promotion_is_a_usage_error(promoted: Path) -> None:
    result = _invoke("render", "v0.3.0", "--promote-from", "v0.3.0-rc.1")
    assert result.exit_code == 2
    assert "a promotion takes" in result.output

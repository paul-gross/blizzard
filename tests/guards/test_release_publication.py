"""`scripts/release_publication.py` — the refusals at each protected boundary of a marked release."""

from __future__ import annotations

import hashlib
import importlib
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.support.repo_files import repo_root

_SCRIPT = repo_root() / "scripts/release_publication.py"
_VERSION = "0.7.0"
_TAG = "v0.7.0"
_CANDIDATE = "v0.7.0-rc.2"


@pytest.fixture
def publication(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.syspath_prepend(str(repo_root() / "scripts"))  # pyright: ignore[reportUnknownMemberType] -- pytest's untyped path parameter
    return importlib.import_module("release_publication")


def _run(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(_SCRIPT), *args], capture_output=True, text=True, env=env, check=False)


# --- pushing attempt ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("attempt", "pushed"), [("2", "1"), ("1", "2"), ("3", ""), ("", ""), ("01", "01"), ("", "1")])
def test_a_job_outside_the_attempt_that_pushed_is_refused(attempt: str, pushed: str) -> None:
    result = _run("pushing-attempt", "publish", pushed, env={"GITHUB_RUN_ATTEMPT": attempt})
    assert result.returncode == 1
    assert result.stderr.startswith("release-publication pushing-attempt: publish refuses run attempt")
    assert "the version is spent: cut the next version or candidate instead" in result.stderr


@pytest.mark.parametrize("attempt", ["1", "3"])
def test_the_attempt_that_pushed_passes(attempt: str) -> None:
    assert _run("pushing-attempt", "verify", attempt, env={"GITHUB_RUN_ATTEMPT": attempt}).returncode == 0


# --- unpushed ---------------------------------------------------------------------------------------------------------

_BUILD = "build the image, sign and attest, assemble the inventory"
_GUARD_STEP = "refuse a pushed version or an existing release immediately before the image push"


def _build(attempt: int, conclusion: str, guard: str | None = None, status: str = "completed") -> dict[str, object]:
    steps = [{"name": "fetch", "status": "completed", "conclusion": "success"}]
    if guard is not None:
        steps.append({"name": _GUARD_STEP, "status": "completed", "conclusion": guard})
    return {"name": _BUILD, "run_attempt": attempt, "status": status, "conclusion": conclusion, "steps": steps}


def _listing(*jobs: dict[str, object], extra: int = 0) -> list[object]:
    entries = [{"name": "clients", "run_attempt": 1, "status": "completed", "conclusion": "failure"}, *jobs]
    return [{"total_count": len(entries) + extra, "jobs": entries}]


def _attempts(publication: Any, monkeypatch: pytest.MonkeyPatch, attempts: dict[int, object]) -> list[tuple[str, bool]]:
    calls: list[tuple[str, bool]] = []

    def api(path: str, paginate: bool = False) -> object:
        calls.append((path, paginate))
        answer = attempts[int(path.split("/attempts/")[1].split("/")[0])]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(sys.modules["borrowed_proof"], "api", api)
    return calls


def test_the_first_attempt_reads_nothing_and_passes(publication: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _attempts(publication, monkeypatch, {})
    publication.unpushed("77", "1")
    assert calls == []


@pytest.mark.parametrize(
    "history",
    [
        # The first attempt never reached `build`: a client build found no machine.
        {1: _listing(_build(1, "skipped"))},
        # `build` failed or was cancelled before its push guard ran, or the guard itself refused.
        {1: _listing(_build(1, "failure", "skipped"))},
        {1: _listing(_build(1, "cancelled", "cancelled"))},
        {1: _listing(_build(1, "failure", "failure"))},
        # A second attempt that also stopped short, its `build` reused as skipped in the third's listing.
        {1: _listing(_build(1, "skipped")), 2: _listing(_build(2, "failure", "skipped"))},
        # `build` never got a runner, or was cancelled while queued.
        {1: _listing({"name": _BUILD, "status": "completed", "conclusion": "failure", "runner_name": "", "steps": []})},
        {
            1: _listing(
                {"name": _BUILD, "status": "completed", "conclusion": "cancelled", "runner_name": None, "steps": []}
            )
        },
    ],
)
def test_a_run_that_stopped_before_the_push_is_continued(
    publication: Any, monkeypatch: pytest.MonkeyPatch, history: dict[int, object]
) -> None:
    attempt = max(history) + 1
    calls = _attempts(publication, monkeypatch, history)
    publication.unpushed("77", str(attempt))
    assert calls == [(f"actions/runs/77/attempts/{n}/jobs?per_page=100", True) for n in history]


@pytest.mark.parametrize(
    ("history", "reason"),
    [
        # The push guard passed: the push succeeded, failed or was cancelled after it.
        ({1: _listing(_build(1, "success", "success"))}, "attempt 1's build reached the image push"),
        ({1: _listing(_build(1, "failure", "success"))}, "attempt 1's build reached the image push"),
        ({1: _listing(_build(1, "cancelled", "success"))}, "attempt 1's build reached the image push"),
        ({1: _listing(_build(1, "skipped")), 2: _listing(_build(2, "failure", "success"))}, "attempt 2's build"),
        # A state that cannot show where `build` stopped.
        ({1: _listing(_build(1, "failure"))}, "attempt 1's build reached"),
        ({1: _listing(_build(1, "failure", "success", status="in_progress"))}, "attempt 1's build reached"),
        ({1: _listing({"name": _BUILD, "run_attempt": 1, "status": "completed", "conclusion": "failure"})}, "no steps"),
        ({1: _listing()}, "lists 0 build jobs"),
        ({1: _listing(_build(1, "skipped"), _build(1, "skipped"))}, "lists 2 build jobs"),
        # A reused `build` is listed under the later attempt with its original, passed guard.
        ({1: _listing(_build(1, "skipped")), 2: _listing(_build(2, "success", "success"))}, "attempt 2's build"),
        # Steps that ran on a runner without the guard cannot show where it stopped.
        ({1: _listing({**_build(1, "failure"), "runner_name": "r", "steps": []})}, "attempt 1's build reached"),
        ({1: _listing(_build(1, "skipped"), extra=1)}, "incomplete listing"),
        ({1: subprocess.CalledProcessError(1, "gh")}, "gh"),
        ({1: _listing(_build(1, "skipped")), 2: subprocess.TimeoutExpired("gh", 10)}, "timed out"),
    ],
)
def test_an_earlier_push_or_an_unreadable_history_is_refused(
    publication: Any, monkeypatch: pytest.MonkeyPatch, history: dict[int, object], reason: str
) -> None:
    _attempts(publication, monkeypatch, history)
    with pytest.raises((ValueError, subprocess.SubprocessError), match=reason):
        publication.unpushed("77", str(max(history) + 1))


@pytest.mark.parametrize(("run_id", "attempt"), [("77", ""), ("77", "0"), ("77", "02"), ("x", "2")])
def test_a_malformed_run_or_attempt_is_refused(
    publication: Any, monkeypatch: pytest.MonkeyPatch, run_id: str, attempt: str
) -> None:
    _attempts(publication, monkeypatch, {})
    with pytest.raises(ValueError):
        publication.unpushed(run_id, attempt)


def test_the_build_names_match_the_workflow(publication: Any) -> None:
    workflow = (repo_root() / ".github/workflows/release.yml").read_text()
    assert f"name: {publication.PUSH_GUARD}\n" in workflow
    assert f"name: {publication.BUILD}\n" in workflow


@pytest.mark.parametrize(
    "args", [[], ["pushing-attempt", "verify"], ["unpushed", "1"], ["unknown", "x"], ["transfer", "a"]]
)
def test_a_wrong_command_line_is_a_usage_error(args: list[str]) -> None:
    result = _run(*args)
    assert result.returncode == 2 and result.stderr.startswith("usage:")


# --- unpublished ------------------------------------------------------------------------------------------------------


def _releases(publication: Any, monkeypatch: pytest.MonkeyPatch, pages: object) -> list[tuple[str, bool]]:
    calls: list[tuple[str, bool]] = []

    def api(path: str, paginate: bool = False) -> object:
        calls.append((path, paginate))
        if isinstance(pages, Exception):
            raise pages
        return pages

    monkeypatch.setattr(sys.modules["borrowed_proof"], "api", api)
    return calls


def test_a_tag_without_any_release_or_draft_passes_after_reading_every_page(
    publication: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _releases(publication, monkeypatch, [[{"tag_name": "v0.6.0"}], [{"tag_name": _CANDIDATE}]])
    publication.unpublished(_TAG)
    assert calls == [("releases?per_page=100", True)]


@pytest.mark.parametrize(("draft", "state"), [(True, "a draft"), (False, "a published release")])
def test_a_draft_or_published_release_for_the_tag_is_refused(
    publication: Any, monkeypatch: pytest.MonkeyPatch, draft: bool, state: str
) -> None:
    _releases(publication, monkeypatch, [[{"tag_name": "v0.6.0"}], [{"tag_name": _TAG, "draft": draft}]])
    with pytest.raises(ValueError, match=f"already has {state}"):
        publication.unpublished(_TAG)


@pytest.mark.parametrize(
    "pages",
    [subprocess.CalledProcessError(1, ["gh"]), [[{"name": "no tag"}]], {"message": "Not Found"}, [["x"]]],
)
def test_a_failed_or_malformed_lookup_fails_closed(
    publication: Any, monkeypatch: pytest.MonkeyPatch, pages: object
) -> None:
    _releases(publication, monkeypatch, pages)
    with pytest.raises((ValueError, subprocess.SubprocessError)):
        publication.unpublished(_TAG)


# --- transfer and inventory -------------------------------------------------------------------------------------------


def _checked(publication: Any, root: Path) -> Path:
    checked = root / "checked"
    checked.mkdir()
    for name in publication.client_files():
        (checked / name).write_bytes(f"bytes of {name}".encode())
    return checked


def _originals(publication: Any, inventory: Path, version: str = _VERSION) -> None:
    inventory.mkdir(exist_ok=True)
    for name in publication.original_files(version):
        (inventory / name).write_text(name)


def _sum(inventory: Path) -> None:
    lines = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}" for p in sorted(inventory.iterdir())]
    (inventory / "SHA256SUMS").write_text("\n".join(lines) + "\n")


def test_exactly_sixteen_client_files_eight_pairs(publication: Any) -> None:
    files = publication.client_files()
    assert len(files) == 16 and len({f for f in files if f.endswith(".sha256")}) == 8


def test_the_transfer_copies_identical_bytes_beside_the_originals(publication: Any, tmp_path: Path) -> None:
    checked = _checked(publication, tmp_path)
    inventory = tmp_path / "inventory"
    _originals(publication, inventory)
    publication.transfer(checked, inventory)
    for name in publication.client_files():
        assert (inventory / name).read_bytes() == (checked / name).read_bytes()


def test_the_transfer_never_overwrites(publication: Any, tmp_path: Path) -> None:
    checked = _checked(publication, tmp_path)
    inventory = tmp_path / "inventory"
    inventory.mkdir()
    clash = publication.client_files()[3]
    (inventory / clash).write_text("earlier")
    with pytest.raises(ValueError, match="already in the inventory"):
        publication.transfer(checked, inventory)
    assert (inventory / clash).read_text() == "earlier"


@pytest.mark.parametrize("change", ["missing", "extra"])
def test_the_transfer_refuses_anything_but_the_checked_set(publication: Any, tmp_path: Path, change: str) -> None:
    checked = _checked(publication, tmp_path)
    if change == "missing":
        (checked / publication.client_files()[0]).unlink()
    else:
        (checked / "winter-x.tar.xz").write_text("x")
    with pytest.raises(ValueError, match="exactly the 16 checked client files"):
        publication.transfer(checked, tmp_path / "inventory")
    assert not (tmp_path / "inventory").exists()


@pytest.mark.parametrize("version", [_VERSION, "0.7.0-rc.2"])
def test_the_marked_inventory_passes_with_sums_over_every_file(publication: Any, tmp_path: Path, version: str) -> None:
    inventory = tmp_path / "inventory"
    _originals(publication, inventory, version)
    publication.transfer(_checked(publication, tmp_path), inventory)
    _sum(inventory)
    publication.inventory(version, inventory)
    assert any(name.endswith("rc2-py3-none-any.whl") for name in publication.original_files("0.7.0-rc.2"))


def _break(inventory: Path, breakage: str) -> None:
    sums = inventory / "SHA256SUMS"
    if breakage == "client missing":
        (inventory / "winter-hub-x86_64-apple-darwin.tar.xz").unlink()
    elif breakage == "compat missing":
        (inventory / "compat-breaks.json").unlink()
    elif breakage == "extra":
        (inventory / "extra.txt").write_text("x")
    elif breakage == "no sums":
        sums.unlink()
    elif breakage == "changed":
        (inventory / "winter-runner-x86_64-apple-darwin.tar.xz").write_text("changed")
    elif breakage == "partial sums":
        sums.write_text(sums.read_text().splitlines()[0] + "\n")
    else:
        sums.write_text(sums.read_text() * 2)


@pytest.mark.parametrize(
    ("breakage", "reason"),
    [
        ("client missing", "missing"),
        ("compat missing", "missing"),
        ("extra", "extra"),
        ("no sums", "no SHA256SUMS"),
        ("changed", "SHA256SUMS says"),
        ("partial sums", "cover exactly"),
        ("repeated sums", "twice"),
    ],
)
def test_an_inventory_outside_the_data_rule_is_refused_before_attestation(
    publication: Any, tmp_path: Path, breakage: str, reason: str
) -> None:
    inventory = tmp_path / "inventory"
    _originals(publication, inventory)
    publication.transfer(_checked(publication, tmp_path), inventory)
    _sum(inventory)
    _break(inventory, breakage)
    with pytest.raises(ValueError, match=reason):
        publication.inventory(_VERSION, inventory)


def test_the_inventory_set_matches_what_the_verifier_expects(publication: Any) -> None:
    verifier = (repo_root() / "scripts/verify-release.sh").read_text()
    for name in publication.original_files(_VERSION):
        template = name.replace("winter-fleet", "$DIST").replace(_VERSION, "$VERSION")
        assert template in verifier or name in ("compat-breaks.json", f"winter_fleet-{_VERSION}-py3-none-any.whl"), name
    assert "compat-breaks.json" in verifier and "$PEP440-py3-none-any.whl" in verifier


# --- the pushed image report ------------------------------------------------------------------------------------------


def test_a_pushed_image_without_a_release_is_reported_with_every_moved_tag(tmp_path: Path) -> None:
    summary = tmp_path / "summary.md"
    digest = "sha256:" + "a" * 64
    refs = "ghcr.io/paul-gross/blizzard-hub:0.7.0\nghcr.io/paul-gross/blizzard-hub:0.7\n"
    result = subprocess.run(
        [str(repo_root() / "scripts/release-image-spent.sh"), digest, refs],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "GITHUB_STEP_SUMMARY": str(summary)},
        check=False,
    )
    assert result.returncode == 0
    assert f"::error::image {digest} was pushed without a release; the version is spent" in result.stdout
    assert f"::error::moved ghcr.io/paul-gross/blizzard-hub:0.7 to {digest}" in result.stdout
    assert "Never rerun publication or reuse the tag." in summary.read_text()


def test_nothing_pushed_reports_nothing_spent() -> None:
    result = subprocess.run(
        [str(repo_root() / "scripts/release-image-spent.sh"), "", ""], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0 and "nothing is spent" in result.stdout

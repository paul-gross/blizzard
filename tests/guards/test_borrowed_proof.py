"""Guard the sparse-checkout promotion proof against incomplete evidence."""

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.support.repo_files import repo_root

ROOT = repo_root()
FIXTURES = ROOT / "tests/fixtures/borrowed-proof"
TREE = "b" * 40
TARGETS = ("x86_64-unknown-linux-musl", "aarch64-unknown-linux-musl", "x86_64-apple-darwin", "aarch64-apple-darwin")


def load(root: Path, name: str) -> Any:
    return json.loads((root / name).read_text())


def write(root: Path, name: str, data: Any) -> None:
    (root / name).write_text(json.dumps(data))


@pytest.fixture
def scenario(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    root = tmp_path / "fixture"
    shutil.copytree(FIXTURES / "complete", root)
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    routes = load(root, "routes.json")
    routes[:0] = [
        {"path": "repos/o/r/" + p, "body": b}
        for p, b in [
            ("git/ref/tags/*", "event.json"),
            ("git/commits/*", "commit.json"),
            ("git/trees/*", "tree.json"),
            ("releases", "releases.json"),
        ]
    ]
    write(root, "routes.json", routes)
    write(root, "event.json", {"ref": "refs/tags/v1.2.0", "object": {"type": "commit", "sha": sha}})
    write(root, "commit.json", {"sha": sha, "tree": {"sha": TREE}})
    write(root, "tree.json", {"sha": TREE, "truncated": False, "tree": []})
    for n in (9, 10):
        data = load(root, f"release-{n}.json")
        data.update(draft=False, prerelease=True)
        write(root, f"release-{n}.json", data)
    env = {
        **os.environ,
        "PATH": f"{FIXTURES / 'bin'}:{os.environ['PATH']}",
        "BORROWED_PROOF_FIXTURE": str(root),
        "BORROWED_PROOF_COMMIT": sha,
        "BORROWED_PROOF_CALLS": str(tmp_path / "calls"),
        "GITHUB_REPOSITORY": "o/r",
        "GH_REPO": "o/r",
        "GITHUB_REF_NAME": "v1.2.0",
        "GITHUB_REF_TYPE": "tag",
        "GITHUB_SHA": sha,
    }
    return root, env


def run(scenario: tuple[Path, dict[str, str]], tag: str = "v1.2.0") -> subprocess.CompletedProcess[str]:
    root, env = scenario
    env["GITHUB_REF_NAME"] = tag
    event = load(root, "event.json")
    event["ref"] = f"refs/tags/{tag}"
    write(root, "event.json", event)
    return subprocess.run(
        [str(ROOT / "scripts/borrowed-proof.sh"), tag, env["BORROWED_PROOF_COMMIT"]],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
    )


def mark(root: Path) -> None:
    tree = load(root, "tree.json")
    tree["tree"] = [{"path": "fleet-cli-release.toml", "type": "blob", "mode": "100644"}]
    write(root, "tree.json", tree)


def test_latest_numeric_candidate_borrows(scenario: tuple[Path, dict[str, str]]) -> None:
    result = run(scenario)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "borrowed=true\n"
    calls: list[list[str]] = [
        json.loads(line) for line in Path(scenario[1]["BORROWED_PROOF_CALLS"]).read_text().splitlines()
    ]
    endpoints = [arg for call in calls for arg in call if arg.startswith("repos/")]
    assert "repos/o/r/releases/tags/v1.2.0-rc.10" in endpoints
    runs = [urlsplit(endpoint) for endpoint in endpoints if "/actions/workflows/release.yml/runs?" in endpoint]
    assert len(runs) == 1
    query = parse_qs(runs[0].query)
    assert query["head_sha"] == [scenario[1]["BORROWED_PROOF_COMMIT"]]
    assert query["event"] == ["push"]
    assert "status" not in query


@pytest.mark.parametrize(("status", "conclusion"), [("completed", "failure"), ("in_progress", None)])
def test_newer_unusable_run_cannot_be_masked_by_older_green_run(
    scenario: tuple[Path, dict[str, str]], status: str, conclusion: str | None
) -> None:
    root, _ = scenario
    data = load(root, "runs.json")
    latest = {**data["workflow_runs"][-1], "id": 111, "status": status, "conclusion": conclusion}
    data["workflow_runs"].insert(0, latest)
    data["total_count"] += 1
    write(root, "runs.json", data)
    result = run(scenario)
    assert result.returncode != 0
    assert result.stdout == ""
    assert "candidate run not successful" in result.stderr


def test_slurped_multiple_pages_are_examined(scenario: tuple[Path, dict[str, str]]) -> None:
    root, _ = scenario
    runs = load(root, "runs.json")
    write(root, "runs-a.json", {"total_count": 2, "workflow_runs": runs["workflow_runs"][:1]})
    write(root, "runs-b.json", {"total_count": 2, "workflow_runs": runs["workflow_runs"][1:]})
    refs = load(root, "refs.json")
    write(root, "refs-a.json", refs[:1])
    write(root, "refs-b.json", refs[1:])
    routes = load(root, "routes.json")
    for route in routes:
        if route.get("body") == "runs.json":
            route["pages"] = ["runs-a.json", "runs-b.json"]
        if route.get("body") == "refs.json":
            route["pages"] = ["refs-a.json", "refs-b.json"]
    write(root, "routes.json", routes)
    result = run(scenario)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "borrowed=true\n"
    assert "releases/tags/v1.2.0-rc.10" in Path(scenario[1]["BORROWED_PROOF_CALLS"]).read_text()


def test_incomplete_slurped_pages_refused(scenario: tuple[Path, dict[str, str]]) -> None:
    root, _ = scenario
    runs = load(root, "runs.json")
    write(root, "runs.json", {"total_count": 2, "workflow_runs": runs["workflow_runs"][:1]})
    result = run(scenario)
    assert result.returncode != 0 and result.stdout == ""


def test_failed_later_page_refused(scenario: tuple[Path, dict[str, str]]) -> None:
    root, _ = scenario
    routes = load(root, "routes.json")
    for route in routes:
        if route.get("body") == "runs.json":
            route["pages"] = ["runs.json", {"error": "second page failed"}]
    write(root, "routes.json", routes)
    result = run(scenario)
    assert result.returncode != 0 and result.stdout == ""


def test_unrelated_run_with_null_branch_does_not_prevent_proof(scenario: tuple[Path, dict[str, str]]) -> None:
    root, _ = scenario
    runs = load(root, "runs.json")
    runs["workflow_runs"].append({**runs["workflow_runs"][0], "id": 108, "head_branch": None})
    runs["total_count"] += 1
    write(root, "runs.json", runs)
    result = run(scenario)
    assert result.returncode == 0, result.stderr


def test_github_run_search_limit_refused(scenario: tuple[Path, dict[str, str]]) -> None:
    root, _ = scenario
    runs = load(root, "runs.json")
    runs["workflow_runs"] = [runs["workflow_runs"][0]] * 998 + runs["workflow_runs"]
    runs["total_count"] = 1000
    write(root, "runs.json", runs)
    result = run(scenario)
    assert result.returncode != 0 and result.stdout == ""


def continued(root: Path) -> None:
    """Rerun run 110's failed jobs: attempt 1 stopped before the push and attempt 2 pushed, published and installed.

    GitHub lists every job under attempt 2, a reused one with its original start.
    """
    data = load(root, "runs.json")
    data["workflow_runs"][-1].update(run_attempt=2, run_started_at="2026-01-01T12:00:00Z")
    write(root, "runs.json", data)
    jobs = load(root, "jobs-110.json")
    for job in jobs["jobs"]:
        job["run_attempt"] = 2
        if job["name"].startswith(("build the image", "publish GitHub", "verify the published", "client-install")):
            job["started_at"] = "2026-01-01T12:30:00Z"
    write(root, "jobs-110.json", jobs)
    routes = load(root, "routes.json")
    routes.insert(0, {"path": "repos/o/r/actions/runs/110/attempts/2/jobs", "body": "jobs-110.json"})
    write(root, "routes.json", routes)


def test_marked_promotion_borrows_a_candidate_published_on_a_later_attempt(
    scenario: tuple[Path, dict[str, str]],
) -> None:
    root, _ = scenario
    mark(root)
    continued(root)
    result = run(scenario)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("borrowed=true\ncandidate_tag=v1.2.0-rc.10\n")
    assert "actions/runs/110/attempts/2/jobs" in Path(scenario[1]["BORROWED_PROOF_CALLS"]).read_text()


def test_marked_promotion_exports_exact_body_digest(scenario: tuple[Path, dict[str, str]]) -> None:
    root, _ = scenario
    mark(root)
    result = run(scenario)
    digest = hashlib.sha256(load(root, "release-10.json")["body"].encode()).hexdigest()
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"borrowed=true\ncandidate_tag=v1.2.0-rc.10\nnotes_sha256={digest}\n"


@pytest.mark.parametrize("tag", ["v01.2.0", "v1.2.0-rc.0", "v1.2.0-rc.01", "v1.2.0x", "v1.2"])
def test_invalid_tags_refused_without_output(scenario: tuple[Path, dict[str, str]], tag: str) -> None:
    result = run(scenario, tag)
    assert result.returncode != 0 and result.stdout == ""


def test_candidate_never_borrows(scenario: tuple[Path, dict[str, str]]) -> None:
    result = run(scenario, "v1.2.0-rc.3")
    assert result.returncode == 0 and result.stdout == "borrowed=false\n"


def test_patch_without_candidate_only_unmarked(scenario: tuple[Path, dict[str, str]]) -> None:
    root, _ = scenario
    write(root, "refs.json", [])
    assert run(scenario, "v1.2.1").stdout == "borrowed=false\n"
    mark(root)
    result = run(scenario, "v1.2.1")
    assert result.returncode != 0 and result.stdout == ""


@pytest.mark.parametrize(
    "mutation",
    [
        "newest_failed",
        "wrong_commit",
        "draft",
        "not_prerelease",
        "missing_verify",
        "partial_runs",
        "partial_jobs",
        "published",
        "bad_tree",
        "wrong_type",
        "missing_install",
        "duplicate_install",
        "verified_earlier",
        "published_earlier",
        "no_run_start",
        "no_job_start",
        "empty_notes",
        "duplicate_release",
        "wrong_release_id",
    ],
)
def test_evidence_refusals_never_emit_partial_output(scenario: tuple[Path, dict[str, str]], mutation: str) -> None:
    root, _ = scenario
    mark(root)
    if mutation in ("newest_failed", "partial_runs", "no_run_start"):
        data = load(root, "runs.json")
        if mutation == "newest_failed":
            data["workflow_runs"][-1]["conclusion"] = "failure"
        if mutation == "partial_runs":
            data["total_count"] += 1
        if mutation == "no_run_start":
            del data["workflow_runs"][-1]["run_started_at"]
        write(root, "runs.json", data)
    elif mutation in ("verified_earlier", "published_earlier"):
        continued(root)
        data = load(root, "jobs-110.json")
        prefix = {"verified_earlier": "verify the published", "published_earlier": "publish GitHub Release"}[mutation]
        next(j for j in data["jobs"] if j["name"].startswith(prefix))["started_at"] = "2026-01-01T10:05:00Z"
        write(root, "jobs-110.json", data)
    elif mutation == "wrong_commit":
        data = load(root, "refs.json")
        data[-1]["object"]["sha"] = "a" * 40
        write(root, "refs.json", data)
    elif mutation in ("draft", "not_prerelease", "empty_notes"):
        data = load(root, "release-10.json")
        data.update(
            {"draft": {"draft": True}, "not_prerelease": {"prerelease": False}, "empty_notes": {"body": ""}}[mutation]
        )
        write(root, "release-10.json", data)
    elif mutation in ("missing_verify", "partial_jobs", "missing_install", "duplicate_install", "no_job_start"):
        data = load(root, "jobs-110.json")
        if mutation == "no_job_start":
            data["jobs"][-1]["started_at"] = None
        if mutation == "missing_verify":
            data["jobs"] = [j for j in data["jobs"] if not j["name"].startswith("verify the published")]
        if mutation == "missing_install":
            data["jobs"].pop()
        if mutation == "duplicate_install":
            data["jobs"].append(data["jobs"][-1])
        data["total_count"] = len(data["jobs"]) + (mutation == "partial_jobs")
        write(root, "jobs-110.json", data)
    elif mutation == "published":
        write(root, "releases.json", [{"tag_name": "v1.2.0", "draft": False}])
    elif mutation == "duplicate_release":
        data = load(root, "releases.json")
        data.append(dict(data[-1]))
        write(root, "releases.json", data)
    elif mutation == "wrong_release_id":
        data = load(root, "releases.json")
        data[-1]["id"] += 1
        write(root, "releases.json", data)
    else:
        data = load(root, "tree.json")
        if mutation == "bad_tree":
            data["truncated"] = True
        if mutation == "wrong_type":
            data["tree"][0]["mode"] = "120000"
        write(root, "tree.json", data)
    result = run(scenario)
    assert result.returncode != 0 and result.stdout == "", (mutation, result.stderr)

import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from typing import TypeGuard

TARGETS = ("x86_64-unknown-linux-musl", "aarch64-unknown-linux-musl", "x86_64-apple-darwin", "aarch64-apple-darwin")
BUILD = "build the image, sign and attest, assemble the inventory"
PUBLISH = "publish GitHub Release with every file attached"
VERIFY = "verify the published release from outside (scripts/verify-release.sh)"
SHA = re.compile(r"[0-9a-f]{40}")
TAG = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-rc\.([1-9][0-9]*))?")


def require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def is_dict(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def is_object(value: object) -> TypeGuard[dict[str, object]]:
    return is_dict(value) and all(isinstance(key, str) for key in value)


def is_array(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def object_value(value: object, message: str) -> dict[str, object]:
    if not is_object(value):
        raise ValueError(message)
    return value


def array_value(value: object, message: str) -> list[object]:
    if not is_array(value):
        raise ValueError(message)
    return value


def string_value(value: object, message: str) -> str:
    if not isinstance(value, str):
        raise ValueError(message)
    return value


def integer_value(value: object, message: str) -> int:
    if type(value) is not int:
        raise ValueError(message)
    # The exact type check above excludes bool, a subclass of int.
    assert isinstance(value, int)
    return value


def api(path: str, paginate: bool = False) -> object:
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    args = ["gh", "api"] + (["--paginate", "--slurp"] if paginate else []) + [f"repos/{repo}/{path}"]
    result = subprocess.run(args, capture_output=True, timeout=10, check=True)
    return json.loads(result.stdout)


def listing(path: str, key: str | None = None) -> list[object]:
    data = api(path, True)
    # gh --slurp returns a page array; accept a single page from simple replayers.
    pages = data if key and is_array(data) else [data]
    if not key and is_array(data) and data and is_array(data[0]):
        pages = data
    require(bool(pages), "empty pagination response")
    result: list[object] = []
    total: int | None = None
    for page in pages:
        if key:
            obj = object_value(page, "malformed listing")
            count = integer_value(obj.get("total_count"), "malformed listing")
            require(count >= 0, "malformed listing")
            entries = array_value(obj.get(key), "malformed listing")
            require(total is None or total == count, "inconsistent listing")
            total = count
            result.extend(entries)
        else:
            result.extend(array_value(page, "malformed listing"))
    if total is not None:
        require(len(result) == total, "incomplete listing")
    return result


def peel(value: object) -> str:
    seen: set[str] = set()
    while True:
        obj = object_value(value, "malformed tag object")
        sha = string_value(obj.get("sha"), "malformed tag object")
        require(obj.get("type") in ("commit", "tag") and SHA.fullmatch(sha), "malformed tag object")
        require(sha not in seen, "cyclic tag")
        seen.add(sha)
        if obj["type"] == "commit":
            return sha
        tag_obj = object_value(api(f"git/tags/{sha}"), "malformed annotated tag")
        require(tag_obj.get("sha") == sha, "malformed annotated tag")
        value = tag_obj.get("object")


def instant(value: object, message: str) -> datetime:
    text = string_value(value, message)
    require(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", text), message)
    return datetime.fromisoformat(text)


def successful(job: dict[str, object]) -> bool:
    return job.get("status") == "completed" and job.get("conclusion") == "success"


def main() -> None:
    require(len(sys.argv) == 3, "usage: borrowed-proof.sh <tag> <commit-sha>")
    tag, sha = sys.argv[1:]
    match = TAG.fullmatch(tag)
    if match is None or not SHA.fullmatch(sha):
        raise ValueError("invalid tag or commit")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    require(
        re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) and os.environ.get("GH_REPO", repo) == repo,
        "repository mismatch",
    )
    require(
        os.environ.get("GITHUB_REF_NAME") == tag and os.environ.get("GITHUB_REF_TYPE") == "tag", "event tag mismatch"
    )
    require(os.environ.get("GITHUB_SHA") == sha, "event commit mismatch")
    head = subprocess.check_output(["git", "rev-parse", "HEAD^{commit}"], text=True).strip()
    require(head == sha, "HEAD mismatch")
    event = object_value(api(f"git/ref/tags/{tag}"), "event tag mismatch")
    require(event.get("ref") == f"refs/tags/{tag}" and peel(event.get("object")) == sha, "event tag mismatch")
    commit = object_value(api(f"git/commits/{sha}"), "malformed commit tree")
    require(commit.get("sha") == sha, "malformed commit tree")
    commit_tree = object_value(commit.get("tree"), "malformed commit tree")
    tree_sha = string_value(commit_tree.get("sha"), "malformed commit tree")
    require(SHA.fullmatch(tree_sha), "malformed commit tree")
    tree = object_value(api(f"git/trees/{tree_sha}"), "incomplete tree")
    require(tree.get("sha") == tree_sha and tree.get("truncated") is False, "incomplete tree")
    entries = array_value(tree.get("tree"), "incomplete tree")
    markers: list[dict[str, object]] = []
    for entry in entries:
        item = object_value(entry, "malformed tree")
        require(
            isinstance(item.get("path"), str)
            and item.get("type") in ("blob", "tree", "commit")
            and item.get("mode") in ("100644", "100755", "120000", "040000", "160000"),
            "malformed tree",
        )
        if item["path"] == "fleet-cli-release.toml":
            markers.append(item)
    require(len(markers) <= 1, "duplicate marker")
    if markers:
        require(markers[0].get("type") == "blob" and markers[0].get("mode") in ("100644", "100755"), "invalid marker")
    marked = bool(markers)
    releases: list[dict[str, object]] = []
    for value in listing("releases?per_page=100"):
        release = object_value(value, "malformed release listing")
        require(
            isinstance(release.get("tag_name"), str) and type(release.get("draft")) is bool,
            "malformed release listing",
        )
        require(release["tag_name"] != tag or release["draft"], "tag already published")
        releases.append(release)
    output = ["borrowed=false"]
    if match[4] is None:
        candidates: list[tuple[int, str, dict[str, object]]] = []
        for value in listing(f"git/matching-refs/tags/{tag}-rc.?per_page=100"):
            ref = object_value(value, "malformed ref")
            ref_name = string_value(ref.get("ref"), "malformed ref")
            found = re.fullmatch(re.escape(f"refs/tags/{tag}-rc.") + r"([1-9][0-9]*)", ref_name)
            if found:
                candidates.append((int(found[1]), ref_name, ref))
        if not candidates:
            require(not marked and match[3] != "0", "candidate required")
        else:
            require(len({n for n, _, _ in candidates}) == len(candidates), "duplicate candidate")
            _, ref_name, candidate = max(candidates, key=lambda item: item[0])
            candidate_tag = ref_name[len("refs/tags/") :]
            require(peel(candidate.get("object")) == sha, "candidate commit mismatch")
            published = [r for r in releases if r["tag_name"] == candidate_tag and not r["draft"]]
            require(len(published) == 1 and published[0].get("prerelease") is True, "candidate release listing invalid")
            release = object_value(api(f"releases/tags/{candidate_tag}"), "candidate release invalid")
            require(
                release.get("tag_name") == candidate_tag
                and release.get("draft") is False
                and release.get("prerelease") is True,
                "candidate release invalid",
            )
            require(
                type(published[0].get("id")) is int and release.get("id") == published[0]["id"],
                "candidate release identity mismatch",
            )
            run_values = listing(
                f"actions/workflows/release.yml/runs?head_sha={sha}&event=push&per_page=100", "workflow_runs"
            )
            require(len(run_values) < 1000, "workflow run listing reaches GitHub's 1000-result limit")
            runs: list[tuple[int, dict[str, object]]] = []
            for value in run_values:
                run = object_value(value, "malformed run")
                run_id = integer_value(run.get("id"), "malformed run")
                require(
                    (run.get("head_branch") is None or isinstance(run.get("head_branch"), str))
                    and isinstance(run.get("head_sha"), str)
                    and isinstance(run.get("event"), str),
                    "malformed run",
                )
                runs.append((run_id, run))
            matching = [
                (run_id, run)
                for run_id, run in runs
                if run["head_branch"] == candidate_tag and run["head_sha"] == sha and run["event"] == "push"
            ]
            require(matching, "candidate run missing")
            run_id, run = max(matching, key=lambda item: item[0])
            require(successful(run), "candidate run not successful")
            attempt = integer_value(run.get("run_attempt"), "candidate run not successful")
            require(attempt > 0, "candidate run not successful")
            jobs: list[dict[str, object]] = []
            for value in listing(f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100", "jobs"):
                job = object_value(value, "malformed jobs")
                require(
                    isinstance(job.get("name"), str) and isinstance(job.get("status"), str) and "conclusion" in job,
                    "malformed jobs",
                )
                jobs.append(job)
            # A marked candidate's run publishes, verifies and installs in the one attempt that pushed its image, and a
            # successful run ends on that attempt: every later one refuses and fails. Its jobs must have run there. A
            # job a partial rerun reuses is listed under the new attempt with its original start, so the start decides.
            started = instant(run.get("run_started_at"), "candidate run not successful") if marked else None
            names = [VERIFY] + ([PUBLISH] + [f"client-install ({q})" for q in TARGETS] if marked else [])
            for name in names:
                selected = [j for j in jobs if j["name"] == name]
                require(len(selected) == 1 and successful(selected[0]), f"missing or failed job: {name}")
                if marked:
                    assert started is not None
                    ran = instant(selected[0].get("started_at"), "malformed jobs")
                    require(ran >= started, f"{name} started before attempt {attempt}, the attempt that published")
            output = ["borrowed=true"]
            if marked:
                body = string_value(release.get("body"), "candidate notes missing")
                require(body, "candidate notes missing")
                digest = hashlib.sha256(body.encode("utf-8", "strict")).hexdigest()
                output.extend([f"candidate_tag={candidate_tag}", f"notes_sha256={digest}"])
    print("\n".join(output))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.SubprocessError, UnicodeError) as exc:
        print(f"borrowed-proof: {exc}", file=sys.stderr)
        sys.exit(1)

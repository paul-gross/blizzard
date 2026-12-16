#!/usr/bin/env bash
# This file is the complete sparse-checkout payload for the proof job.
set -euo pipefail
exec python3 - "$@" <<'PY'
import hashlib
import json
import os
import re
import subprocess
import sys

TARGETS = ("x86_64-unknown-linux-musl", "aarch64-unknown-linux-musl",
           "x86_64-apple-darwin", "aarch64-apple-darwin")
VERIFY = "verify the published release from outside (scripts/verify-release.sh)"
SHA = re.compile(r"[0-9a-f]{40}")
TAG = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-rc\.([1-9][0-9]*))?")

def require(condition, message):
    if not condition:
        raise ValueError(message)

def api(path, paginate=False):
    args = ["gh", "api"] + (["--paginate", "--slurp"] if paginate else []) + [f"repos/{repo}/{path}"]
    # A stricter ten-second overall limit also bounds connection establishment.
    result = subprocess.run(args, capture_output=True, timeout=10, check=True)
    return json.loads(result.stdout)

def listing(path, key=None):
    data = api(path, True)
    # gh --slurp returns a page array; accept a single page from simple replayers.
    pages = data if key and isinstance(data, list) else [data]
    if not key and isinstance(data, list) and data and isinstance(data[0], list):
        pages = data
    require(bool(pages), "empty pagination response")
    result = []
    total = None
    for page in pages:
        if key:
            require(isinstance(page, dict) and type(page.get("total_count")) is int and page["total_count"] >= 0 and isinstance(page.get(key), list), "malformed listing")
            require(total is None or total == page["total_count"], "inconsistent listing")
            total = page["total_count"]
            result.extend(page[key])
        else:
            require(isinstance(page, list), "malformed listing")
            result.extend(page)
    if total is not None:
        require(len(result) == total, "incomplete listing")
    return result

def peel(obj):
    seen = set()
    while True:
        require(isinstance(obj, dict) and obj.get("type") in ("commit", "tag") and isinstance(obj.get("sha"), str) and SHA.fullmatch(obj["sha"]), "malformed tag object")
        sha = obj["sha"]
        require(sha not in seen, "cyclic tag")
        seen.add(sha)
        if obj["type"] == "commit":
            return sha
        tag_obj = api(f"git/tags/{sha}")
        require(isinstance(tag_obj, dict) and tag_obj.get("sha") == sha, "malformed annotated tag")
        obj = tag_obj.get("object")

def successful(job):
    return job.get("status") == "completed" and job.get("conclusion") == "success"

try:
    require(len(sys.argv) == 3, "usage: borrowed-proof.sh <tag> <commit-sha>")
    tag, sha = sys.argv[1:]
    match = TAG.fullmatch(tag)
    require(match is not None and SHA.fullmatch(sha), "invalid tag or commit")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    require(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) and os.environ.get("GH_REPO", repo) == repo, "repository mismatch")
    require(os.environ.get("GITHUB_REF_NAME") == tag and os.environ.get("GITHUB_REF_TYPE") == "tag", "event tag mismatch")
    require(os.environ.get("GITHUB_SHA") == sha, "event commit mismatch")
    head = subprocess.check_output(["git", "rev-parse", "HEAD^{commit}"], text=True).strip()
    require(head == sha, "HEAD mismatch")
    event = api(f"git/ref/tags/{tag}")
    require(isinstance(event, dict) and event.get("ref") == f"refs/tags/{tag}" and peel(event.get("object")) == sha, "event tag mismatch")
    commit = api(f"git/commits/{sha}")
    require(isinstance(commit, dict) and commit.get("sha") == sha and isinstance(commit.get("tree"), dict) and isinstance(commit["tree"].get("sha"), str) and SHA.fullmatch(commit["tree"]["sha"]), "malformed commit tree")
    tree = api(f"git/trees/{commit['tree']['sha']}")
    require(isinstance(tree, dict) and tree.get("sha") == commit["tree"]["sha"] and tree.get("truncated") is False and isinstance(tree.get("tree"), list), "incomplete tree")
    require(all(isinstance(e, dict) and isinstance(e.get("path"), str) and
                e.get("type") in ("blob", "tree", "commit") and
                e.get("mode") in ("100644", "100755", "120000", "040000", "160000")
                for e in tree["tree"]), "malformed tree")
    markers = [e for e in tree["tree"] if e["path"] == "fleet-cli-release.toml"]
    require(len(markers) <= 1, "duplicate marker")
    if markers:
        require(markers[0].get("type") == "blob" and markers[0].get("mode") in ("100644", "100755"), "invalid marker")
    marked = bool(markers)
    releases = listing("releases?per_page=100")
    for release in releases:
        require(isinstance(release, dict) and isinstance(release.get("tag_name"), str) and type(release.get("draft")) is bool, "malformed release listing")
        require(release["tag_name"] != tag or release["draft"], "tag already published")
    output = ["borrowed=false"]
    if match[4] is None:
        refs = listing(f"git/matching-refs/tags/{tag}-rc.?per_page=100")
        candidates = []
        for ref in refs:
            require(isinstance(ref, dict) and isinstance(ref.get("ref"), str), "malformed ref")
            found = re.fullmatch(re.escape(f"refs/tags/{tag}-rc.") + r"([1-9][0-9]*)", ref["ref"])
            if found:
                candidates.append((int(found[1]), ref))
        if not candidates:
            require(not marked and match[3] != "0", "candidate required")
        else:
            require(len({n for n, _ in candidates}) == len(candidates), "duplicate candidate")
            _, candidate = max(candidates, key=lambda item: item[0])
            candidate_tag = candidate["ref"][len("refs/tags/"):]
            require(peel(candidate.get("object")) == sha, "candidate commit mismatch")
            published = [r for r in releases if r["tag_name"] == candidate_tag and not r["draft"]]
            require(len(published) == 1 and published[0].get("prerelease") is True, "candidate release listing invalid")
            release = api(f"releases/tags/{candidate_tag}")
            require(isinstance(release, dict) and release.get("tag_name") == candidate_tag and release.get("draft") is False and release.get("prerelease") is True, "candidate release invalid")
            require(type(published[0].get("id")) is int and release.get("id") == published[0]["id"], "candidate release identity mismatch")
            runs = listing(f"actions/workflows/release.yml/runs?head_sha={sha}&event=push&per_page=100", "workflow_runs")
            require(len(runs) < 1000, "workflow run listing reaches GitHub's 1000-result limit")
            for run in runs:
                require(isinstance(run, dict) and type(run.get("id")) is int and (run.get("head_branch") is None or isinstance(run.get("head_branch"), str)) and isinstance(run.get("head_sha"), str) and isinstance(run.get("event"), str), "malformed run")
            matching = [r for r in runs if r["head_branch"] == candidate_tag and r["head_sha"] == sha and r["event"] == "push"]
            require(matching, "candidate run missing")
            run = max(matching, key=lambda r: r["id"])
            require(successful(run) and type(run.get("run_attempt")) is int and run["run_attempt"] > 0, "candidate run not successful")
            if marked:
                require(run["run_attempt"] == 1, "candidate run was retried")
            jobs = listing(f"actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100", "jobs")
            require(all(isinstance(j, dict) and isinstance(j.get("name"), str) and isinstance(j.get("status"), str) and "conclusion" in j for j in jobs), "malformed jobs")
            names = [VERIFY] + ([f"client-install ({q})" for q in TARGETS] if marked else [])
            for name in names:
                selected = [j for j in jobs if j["name"] == name]
                require(len(selected) == 1 and successful(selected[0]), f"missing or failed job: {name}")
            output = ["borrowed=true"]
            if marked:
                body = release.get("body")
                require(isinstance(body, str) and body, "candidate notes missing")
                digest = hashlib.sha256(body.encode("utf-8", "strict")).hexdigest()
                output.extend([f"candidate_tag={candidate_tag}", f"notes_sha256={digest}"])
    print("\n".join(output))
except (ValueError, KeyError, OSError, subprocess.SubprocessError, UnicodeError) as exc:
    print(f"borrowed-proof: {exc}", file=sys.stderr)
    sys.exit(1)
PY

"""Declaration-bound evidence that a repository required no merge."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from typing import cast

from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.repo_ref import RepoRef, repo_identity
from winter_fleet.hub.domain.artifact.model import StoredArtifact
from winter_fleet.hub.domain.chunk.model import LandedRepos


def no_code_marker(declaration: Mapping[str, str | None]) -> tuple[str, str]:
    """Return the durable name and payload for a fully resolved commit declaration."""
    payload = {key: declaration[key] for key in ("repo", "record", "base_branch", "branch", "commit")}
    data = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(data.encode()).hexdigest()
    return f"no-code/{digest}", data


def no_code_repos(
    artifacts: Iterable[StoredArtifact], declarations: Iterable[Mapping[str, str | None]]
) -> frozenset[str]:
    """Names whose exact current declaration has a matching, untampered marker."""
    markers = {(row.name, row.data) for row in artifacts}
    return frozenset(
        repo
        for declaration in declarations
        if (repo := declaration.get("repo")) is not None
        and all(declaration.get(key) for key in ("record", "base_branch", "branch", "commit"))
        and no_code_marker(declaration) in markers
    )


def finished_repos(
    artifacts: Sequence[StoredArtifact],
    markers: Iterable[StoredArtifact],
    declarations: Iterable[Mapping[str, str | None]],
) -> frozenset[str]:
    """Repos landed in artifacts or resolved without code in markers."""
    return LandedRepos.of(artifacts).names | no_code_repos(markers, declarations)


def commit_repo(row: StoredArtifact) -> str:
    """A ``git_commit`` row's repo: the ``owner/name`` its origin encodes, else the ``owner/name`` the row itself
    carries, else its bare name — only when no owner is known anywhere (a ``file://`` origin or none, and a bare row
    name) is it left to the name its repository record is matched by."""
    if RepoRef.parse(row.forge or "") is not None:
        return repo_identity(row.forge, row.repo or row.name)
    name = (row.repo or row.name).strip("/")
    return name if name.count("/") == 1 else name.rpartition("/")[2]


def _bare(repo: str) -> str:
    return repo.rpartition("/")[2].lower()


def current_no_code(
    markers: Iterable[StoredArtifact], commits: Iterable[StoredArtifact]
) -> list[tuple[str, StoredArtifact]]:
    """The repos the ``no-code/`` markers still resolve, with each marker, read from the markers alone for when no
    declaration resolves. A marker holds when it is untampered — its name the digest :func:`no_code_marker` gives its
    own payload — and a ``git_commit`` row of its repo's newest epoch carries its repo, branch and commit; a marker for
    a commit since redeclared holds no longer."""
    rows = [row for row in commits if row.kind is ArtifactKind.GIT_COMMIT]
    newest: dict[str, int] = {}
    for row in rows:
        newest[commit_repo(row).lower()] = max(newest.get(commit_repo(row).lower(), row.epoch), row.epoch)
    current = {
        (row.data, key)
        for row in rows
        if row.epoch == newest[commit_repo(row).lower()]
        for key in {commit_repo(row).lower(), _bare(commit_repo(row))}
    }
    held: list[tuple[str, StoredArtifact]] = []
    for row in markers:
        if not row.name.startswith("no-code/"):
            continue
        try:
            payload: object = json.loads(row.data)
        except ValueError:
            continue
        if not isinstance(payload, dict):
            continue
        fields = cast(dict[str, object], payload)
        declaration = {key: fields.get(key) for key in ("repo", "record", "base_branch", "branch", "commit")}
        if not all(isinstance(value, str) and value for value in declaration.values()):
            continue
        declared = cast(dict[str, str | None], declaration)
        if no_code_marker(declared) != (row.name, row.data):
            continue
        repo, branch, sha = cast(str, declared["repo"]), declared["branch"], declared["commit"]
        if (f"{branch}:{sha}", repo.lower()) in current or (f"{branch}:{sha}", _bare(repo)) in current:
            held.append((repo, row))
    return held

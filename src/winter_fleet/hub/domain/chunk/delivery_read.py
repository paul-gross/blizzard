"""Delivery's read projection, derived from durable markers."""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import cast
from urllib.parse import quote, urlsplit

from winter_fleet.foundation.artifacts import ArtifactKind
from winter_fleet.foundation.repo_ref import RepoRef, repo_identity
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.artifact.model import StoredArtifact
from winter_fleet.hub.domain.chunk.model import ChunkFacts, LandedRepos, is_landed_revision
from winter_fleet.hub.domain.chunk.no_code import no_code_repos
from winter_fleet.hub.domain.chunk.ports.commit_links import CommitLink, no_commit_link
from winter_fleet.hub.domain.chunk.pr_markers import AWAITING_MARKER, PrMarker, awaiting_marker_name, is_pr_marker_name


@domain_model
@dataclass(frozen=True)
class LandingFact:
    sequence: int
    repo: str
    commit_hash: str
    landed_at: datetime


def board_chunk_url(public_url: str | None, chunk_id: str) -> str | None:
    """The board's page for ``chunk_id`` under the hub's public URL, or ``None`` with no public URL configured."""
    return f"{public_url.rstrip('/')}/board/chunk/{chunk_id}" if public_url else None


@domain_model
@dataclass(frozen=True)
class DeliverySources:
    """The narrowed, page-keyed delivery read (not the chunk's whole artifact history): the ``merged/`` and
    ``awaiting-external-merge`` ``markers`` and the ``pr_markers``, each in durable write order."""

    markers: list[StoredArtifact] = field(default_factory=list[StoredArtifact])
    pr_markers: list[PrMarker] = field(default_factory=list[PrMarker])
    legacy_landed: dict[str, str] = field(default_factory=dict[str, str])
    commits: list[StoredArtifact] = field(default_factory=list[StoredArtifact])


@domain_model
@dataclass(frozen=True)
class DeliveryPr:
    repo: str
    number: int
    url: str


@domain_model
@dataclass(frozen=True)
class LandedRepo:
    repo: str
    commit_hash: str
    url: str | None


def _commit_url(repo: str, sha: str, pr_url: str) -> str | None:
    """The commit url derived from a PR on this very repo: the PR's own web origin is trusted only when its path names
    the repo. A repository record's forge origin, operator-configured, is trusted the same way through a
    :data:`CommitLink`."""
    parsed = urlsplit(pr_url)
    parts = parsed.path.strip("/").split("/")
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or len(parts) != 4
        or parts[2] not in {"pull", "pulls"}
        or not parts[3].isdigit()
        or ("/".join(parts[:2]) != repo and parts[1] != repo)
    ):
        return None
    return f"{parsed.scheme}://{parsed.netloc}/{'/'.join(parts[:2])}/commit/{quote(sha, safe='')}"


def _commit_repo(row: StoredArtifact) -> str:
    """A ``git_commit`` row's repo: the ``owner/name`` its origin encodes, else the ``owner/name`` the row itself
    carries, else its bare name — only when no owner is known anywhere (a ``file://`` origin or none, and a bare row
    name) is it left to the name its repository record is matched by."""
    if RepoRef.parse(row.forge or "") is not None:
        return repo_identity(row.forge, row.repo or row.name)
    name = (row.repo or row.name).strip("/")
    return name if name.count("/") == 1 else name.rpartition("/")[2]


def _declared_repos(sources: DeliverySources, declarations: Sequence[Mapping[str, str | None]]) -> list[str]:
    """The repos the chunk's commit declaration delivers to: the resolved declarations when given, else each
    ``git_commit`` row's own repo (:func:`_commit_repo`) — whether or not the declaration has converged on one branch
    per repo."""
    if declarations:
        return [repo for declaration in declarations if (repo := declaration.get("repo")) is not None]
    return list(dict.fromkeys(_commit_repo(row) for row in sources.commits if row.kind is ArtifactKind.GIT_COMMIT))


def current_no_code(markers: Iterable[StoredArtifact], commits: Iterable[StoredArtifact]) -> list[dict[str, object]]:
    """The payloads of the ``no-code/`` markers that still hold, read from each marker's own payload: a marker holds
    when a ``git_commit`` row of its repo's newest epoch carries its repo, branch and commit — a marker for a commit
    since redeclared holds no longer."""
    rows = [row for row in commits if row.kind is ArtifactKind.GIT_COMMIT]
    newest: dict[str, int] = {}
    for row in rows:
        newest[_commit_repo(row).lower()] = max(newest.get(_commit_repo(row).lower(), row.epoch), row.epoch)
    current = {
        (row.data, key)
        for row in rows
        if row.epoch == newest[_commit_repo(row).lower()]
        for key in {_commit_repo(row).lower(), _bare(_commit_repo(row))}
    }
    held: list[dict[str, object]] = []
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
        repo, branch, sha = fields.get("repo"), fields.get("branch"), fields.get("commit")
        if not (isinstance(repo, str) and isinstance(branch, str) and isinstance(sha, str) and repo):
            continue
        if (f"{branch}:{sha}", repo.lower()) in current or (f"{branch}:{sha}", _bare(repo)) in current:
            held.append(fields)
    return held


def _marked_no_code(sources: DeliverySources) -> set[str]:
    """Repos a current ``no-code/`` marker resolved, for when no declaration resolves. Only the landing count reads
    this."""
    return {cast(str, fields["repo"]) for fields in current_no_code(sources.markers, sources.commits)}


def _bare(repo: str) -> str:
    return repo.rpartition("/")[2].lower()


@domain_model
@dataclass(frozen=True)
class LandingCount:
    """How many of the repos a chunk delivers to have landed: ``total`` is the repos its current declaration delivers
    to and those that landed, less the ones resolved as needing no code — those finish without landing."""

    landed: int
    total: int

    @classmethod
    def of(cls, declared: Collection[str], landed: Collection[str], no_code: Collection[str]) -> LandingCount:
        """Repos compare as forges resolve them, case-insensitively. A repo known only by its bare name (an origin
        naming no owner, or a landing named bare) is the one ``owner/name`` on the other side sharing that name, when
        exactly one does — whichever side names it bare."""
        declared_keys = {repo.lower() for repo in declared}
        skipped = {repo.lower() for repo in no_code}
        landed_keys = {repo.lower() for repo in landed}
        named = skipped | landed_keys
        declared_keys = {_qualify(repo, named) for repo in declared_keys}
        skipped = {_qualify(repo, declared_keys) for repo in skipped}
        landed_keys = {_qualify(repo, declared_keys) for repo in landed_keys} - skipped
        total = (declared_keys - skipped) | landed_keys
        return cls(landed=len(landed_keys), total=len(total))


def _qualify(repo: str, named: Collection[str]) -> str:
    """``repo`` as the one key in ``named`` it names: itself when qualified or in ``named``, else the one qualified key
    sharing its bare name, else itself."""
    if "/" in repo or repo in named:
        return repo
    matches = [key for key in named if "/" in key and key.rpartition("/")[2] == repo]
    return matches[0] if len(matches) == 1 else repo


@domain_model
@dataclass(frozen=True)
class DeliveryRead:
    open_prs: list[DeliveryPr]
    closed_prs: list[DeliveryPr]
    awaiting_external_merge: bool
    landed_repos: list[LandedRepo]
    #: Whether any repo landed — informational; :attr:`landing` says whether any is left.
    landed: bool
    landing: LandingCount = LandingCount(landed=0, total=0)
    #: The repos resolved as needing no code, by their current declaration or a current ``no-code/`` marker, sorted.
    no_code_repos: tuple[str, ...] = ()

    @classmethod
    def of(
        cls,
        facts: ChunkFacts,
        sources: DeliverySources,
        declarations: Sequence[Mapping[str, str | None]] = (),
        commit_link: CommitLink = no_commit_link,
    ) -> DeliveryRead:
        """``commit_link`` gives a landed repo's address when no PR on that repo derives one; a PR-derived one wins."""
        prs: dict[tuple[str, int], DeliveryPr] = {}
        legacy = {repo: sha for repo, sha in sources.legacy_landed.items() if is_landed_revision(sha)}
        landed = {**legacy, **LandedRepos.of(sources.markers).shas}
        # Blank legacy revisions record no landing, so the count reads ``landed`` alone.
        resolved_no_code: dict[str, int] = {}
        for row in sources.markers:
            for repo in no_code_repos([row], declarations):
                resolved_no_code[repo] = max(resolved_no_code.get(repo, -1), row.epoch)
        script_prs: dict[str, tuple[str, int]] = {}
        script_epochs: dict[tuple[str, int], int] = {}
        external_markers = [
            row for row in sources.markers if row.name == AWAITING_MARKER or row.name.startswith(f"{AWAITING_MARKER}/")
        ]
        # Write order settles replacement references for the same repo.
        for pr in sources.pr_markers:
            if not is_pr_marker_name(pr):
                continue
            prs[(pr.repo, pr.number)] = DeliveryPr(pr.repo, pr.number, pr.url)
            script_prs[pr.repo] = (pr.repo, pr.number)
            script_epochs[(pr.repo, pr.number)] = pr.epoch
        open_prs = [
            p
            for p in prs.values()
            if p.repo not in landed
            and script_epochs.get((p.repo, p.number), 0) > resolved_no_code.get(p.repo, -1)
            and ((p.repo, p.number) not in script_epochs or script_prs[p.repo] == (p.repo, p.number))
        ]
        # A script-created PR is reviewable, not an external merge wait. Only the
        # explicitly authored marker signals that wait.
        latest_epoch = max((row.epoch for row in external_markers), default=-1)
        latest_markers = [row for row in external_markers if row.epoch == latest_epoch]
        scoped = {row.name for row in latest_markers if row.name != AWAITING_MARKER}
        external = any(
            awaiting_marker_name(p.repo, p.number) in scoped
            if scoped
            else script_epochs[(p.repo, p.number)] == latest_epoch
            for p in open_prs
        )
        closed_prs = [p for p in prs.values() if p not in open_prs]
        rows = [
            LandedRepo(
                repo,
                sha,
                next((_commit_url(repo, sha, pr.url) for pr in reversed(list(prs.values())) if pr.repo == repo), None)
                or commit_link(repo, sha),
            )
            for repo, sha in sorted(landed.items())
        ]
        no_code = set(resolved_no_code) if declarations else _marked_no_code(sources)
        return cls(
            open_prs=sorted(open_prs, key=lambda p: p.repo),
            closed_prs=sorted(closed_prs, key=lambda p: p.repo),
            awaiting_external_merge=external and bool(open_prs),
            landed_repos=rows,
            landed=facts.landed_with(landed.keys()),
            landing=LandingCount.of(_declared_repos(sources, declarations), landed, no_code),
            no_code_repos=tuple(sorted(no_code)),
        )


@domain_model
@dataclass(frozen=True)
class TraceLanding:
    """One landed repo as a source's note names it: merged PR, commit, and commit address."""

    repo: str
    pr_url: str | None
    commit_hash: str
    commit_url: str | None


@domain_model
@dataclass(frozen=True)
class DeliveryTrace:
    """What landed a chunk's work, forge-neutral; each source renders it in its own format."""

    chunk_id: str
    board_url: str | None
    landings: tuple[TraceLanding, ...]

    @classmethod
    def of(
        cls,
        chunk_id: str,
        sources: DeliverySources,
        *,
        board_url: str | None,
        commit_link: CommitLink = no_commit_link,
    ) -> DeliveryTrace | None:
        """Folded as :meth:`DeliveryRead.of` does; ``None`` when no repo landed."""
        read = DeliveryRead.of(ChunkFacts(minted=True), sources, commit_link=commit_link)
        landings = tuple(
            TraceLanding(
                repo=landed.repo,
                pr_url=next((p.url for p in reversed(read.closed_prs) if p.repo == landed.repo), None),
                commit_hash=landed.commit_hash,
                commit_url=landed.url,
            )
            for landed in read.landed_repos
        )
        return cls(chunk_id, board_url, landings) if landings else None

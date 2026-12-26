"""How a view names a work item's author: a fleet author's runner only to a caller with the tenant-wide view, and the
chunk that filed the item only when the caller sees it."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from winter_fleet.foundation.roles import dto
from winter_fleet.hub.domain.chunk.model import WorkItemAuthor
from winter_fleet.hub.domain.runners.registration import IReadRunnerRegistry
from winter_fleet.hub.scopes.narrowed import NarrowedReads
from winter_fleet.hub.work_sources.source import AuthorView
from winter_fleet.wire.work_source import WorkItemAuthorView


@dto
@dataclass(frozen=True)
class AuthorNames:
    """What the views of one response may say of its fleet authors, from one batched read of each kind."""

    runner_names: Mapping[str, str]
    names_runners: bool = True
    hidden_chunks: frozenset[str] = frozenset()


def author_view(author: AuthorView, names: AuthorNames) -> WorkItemAuthorView:
    """``author`` onto the wire, saying of it what ``names`` allows. The source already resolved it; this only
    reshapes and withholds."""
    runner_id = author.runner_id if names.names_runners else None
    return WorkItemAuthorView(
        kind=author.kind,
        user_id=author.user_id,
        login=author.login,
        runner_id=runner_id,
        runner_name=names.runner_names.get(runner_id) if runner_id is not None else None,
        chunk_id=None if author.chunk_id in names.hidden_chunks else author.chunk_id,
        node_name=author.node_name,
    )


def tenant_author_names(
    runners: IReadRunnerRegistry, authors: Iterable[AuthorView | WorkItemAuthor | None]
) -> AuthorNames:
    """The names of ``authors`` as a runner reads them: each in full."""
    return AuthorNames(runners.names_for(_runner_ids(authors)))


def author_names(reads: NarrowedReads, authors: Iterable[AuthorView | WorkItemAuthor | None]) -> AuthorNames:
    """The names of ``authors`` as the caller ``reads`` was opened for may see them. No read at all when every author
    is a person."""
    named = list(authors)
    if reads.tenant_view:
        return AuthorNames(reads.runners.names_for(_runner_ids(named)))
    filed_by = sorted({author.chunk_id for author in named if author is not None and author.chunk_id is not None})
    seen = reads.chunks.get_many(filed_by) if filed_by else {}
    return AuthorNames({}, names_runners=False, hidden_chunks=frozenset(filed_by) - seen.keys())


def _runner_ids(authors: Iterable[AuthorView | WorkItemAuthor | None]) -> list[str]:
    return [author.runner_id for author in authors if author is not None and author.runner_id is not None]

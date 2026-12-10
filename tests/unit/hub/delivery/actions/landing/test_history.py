"""Captured history decisions over forge comparison facts."""

import pytest

from blizzard.foundation.repository_history import RepositoryHistory
from blizzard.hub.delivery.actions.landing.history import Shape, methods, shape
from blizzard.hub.forge.landing import CommitSummary, MergeMethod
from tests.support.github_double import comparison


@pytest.mark.parametrize(
    ("history", "commits", "truncated", "expected"),
    [
        (RepositoryHistory.LINEAR, (CommitSummary("a", ("base",)),), False, Shape.CONFORMING),
        (RepositoryHistory.LINEAR, (CommitSummary("a", ("base", "other")),), False, Shape.NON_LINEAR),
        (RepositoryHistory.SINGLE_COMMIT, (CommitSummary("a", ("base", "other")),), False, Shape.NON_LINEAR),
        (RepositoryHistory.SINGLE_COMMIT, (CommitSummary("a", ()), CommitSummary("b", ())), True, Shape.MULTI_COMMIT),
        (RepositoryHistory.LINEAR, (CommitSummary("a", ("base",)),), True, Shape.INCOMPLETE),
        (RepositoryHistory.LINEAR, (CommitSummary("a", ()),), False, Shape.INCOMPLETE),
        (RepositoryHistory.LINEAR, (), False, Shape.INCOMPLETE),
    ],
)
def test_shape(
    history: RepositoryHistory, commits: tuple[CommitSummary, ...], truncated: bool, expected: Shape
) -> None:
    assert shape(history, comparison(commits=commits, commits_truncated=truncated)) is expected


def test_strict_methods_prefer_rebase_then_squash_and_never_merge() -> None:
    assert methods((MergeMethod.MERGE, MergeMethod.SQUASH, MergeMethod.REBASE)) == (
        MergeMethod.REBASE,
        MergeMethod.SQUASH,
    )
    assert methods((MergeMethod.MERGE,)) == ()

"""Captured history decisions over forge comparison facts."""

import pytest

from tests.support.github_double import comparison
from winter_fleet.foundation.repository_history import RepositoryHistory
from winter_fleet.hub.delivery.actions.landing.history import Shape, methods, required_method, shape
from winter_fleet.hub.forge.landing import CommitSummary, MergeMethod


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


@pytest.mark.parametrize(
    ("history", "required", "wrong"),
    [
        (RepositoryHistory.LINEAR, MergeMethod.REBASE, MergeMethod.SQUASH),
        (RepositoryHistory.SINGLE_COMMIT, MergeMethod.SQUASH, MergeMethod.REBASE),
    ],
)
def test_strict_methods_have_no_fallback(history: RepositoryHistory, required: MergeMethod, wrong: MergeMethod) -> None:
    assert required_method(history) is required
    assert methods(history, (MergeMethod.MERGE, wrong, required)) == (required,)
    assert methods(history, (MergeMethod.MERGE, wrong)) == ()

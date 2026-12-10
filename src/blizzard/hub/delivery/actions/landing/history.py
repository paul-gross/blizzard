"""Pure decisions for a repository's captured history requirement."""

from enum import StrEnum

from blizzard.foundation.repository_history import RepositoryHistory
from blizzard.hub.forge.landing import Comparison, MergeMethod


class Shape(StrEnum):
    CONFORMING = "conforming"
    INCOMPLETE = "incomplete"
    NON_LINEAR = "non-linear"
    MULTI_COMMIT = "multi-commit"


def shape(history: str, comparison: Comparison) -> Shape:
    if history == RepositoryHistory.SINGLE_COMMIT and comparison.ahead > 1:
        return Shape.MULTI_COMMIT
    if (
        comparison.commits_truncated
        or len(comparison.commits) != comparison.ahead
        or not comparison.ahead
        or any(not commit.parents for commit in comparison.commits)
    ):
        return Shape.INCOMPLETE
    if any(len(commit.parents) > 1 for commit in comparison.commits):
        return Shape.NON_LINEAR
    return Shape.CONFORMING


def methods(allowed: tuple[MergeMethod, ...]) -> tuple[MergeMethod, ...]:
    return tuple(method for method in (MergeMethod.REBASE, MergeMethod.SQUASH) if method in allowed)

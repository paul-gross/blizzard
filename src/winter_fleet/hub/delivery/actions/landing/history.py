"""Pure decisions for a repository's captured history requirement."""

from enum import StrEnum

from winter_fleet.foundation.repository_history import RepositoryHistory
from winter_fleet.hub.forge.landing import Comparison, MergeMethod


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


def required_method(history: str) -> MergeMethod:
    return MergeMethod.SQUASH if history == RepositoryHistory.SINGLE_COMMIT else MergeMethod.REBASE


def methods(history: str, allowed: tuple[MergeMethod, ...]) -> tuple[MergeMethod, ...]:
    required = required_method(history)
    return (required,) if required in allowed else ()

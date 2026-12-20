"""The commit history a repository requires."""

from enum import StrEnum

from winter_fleet.foundation.component_name import ComponentNamed


class RepositoryHistory(ComponentNamed, StrEnum):
    """History shapes accepted by a repository."""

    __component_name__ = "RepositoryHistoryName"

    ANY = "any"
    LINEAR = "linear"
    SINGLE_COMMIT = "single-commit"

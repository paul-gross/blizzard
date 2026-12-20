"""Repository record wire models — the ``/api/repositories`` record verbs."""

from __future__ import annotations

from typing import Annotated, Final, Literal

from pydantic import Field

from winter_fleet.foundation.landing_policy import LandingPolicy
from winter_fleet.foundation.repository_history import RepositoryHistory
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.forge import DEPRECATED_FIELD, MovedFieldsRequest, OldFieldWarning
from winter_fleet.wire.problem import ProblemDetails
from winter_fleet.wire.vocabulary import OPEN


class RepositorySummary(WireModel):
    """One repository — the ``GET /api/repositories`` listing row and every record verb's view. ``repository_id`` is
    what every stored reference holds; ``slug`` is the handle people type, and ``name`` a display label."""

    repository_id: str
    slug: str
    name: str
    forge_id: str
    forge_slug: str
    forge_name: str
    owner: str
    repo: str
    base_branch: str
    #: How the repository's changes land; a policy this build does not know is passed through as it reads.
    landing_policy: str
    history: Annotated[RepositoryHistory | Unrecognized, OPEN] = RepositoryHistory.ANY
    allow_no_ci: bool = False
    #: How long a commit whose checks read empty waits before it escalates, in seconds; ``None`` reads as the default.
    no_ci_grace_seconds: int | None = None
    #: How long a parked change may wait, in hours; ``None`` reads as the default.
    park_timeout_hours: int | None = None
    revision: int
    created_at: str
    created_by: str
    created_by_name: str | None = None
    retired: bool = False
    #: The credential the repository acts with, by id, slug and name.
    credential_id: str
    credential_slug: str
    credential_name: str
    #: Always empty.
    warnings: list[OldFieldWarning] = Field(default=[], json_schema_extra=DEPRECATED_FIELD)


#: The address field a repository's forge now carries.
REPOSITORY_MOVED_FIELDS = ("forge_api_url",)
#: The secret field a repository's credential now carries.
REPOSITORY_CREDENTIAL_FIELDS = ("secret_name",)


class RepositoryCreateRequest(MovedFieldsRequest):
    """The ``POST /api/repositories`` body: every field of a repository's document entry, with ``forge`` — a forge's id
    or slug — naming the forge it is on, and ``credential`` the credential it acts with. A body naming no forge or no
    credential is refused."""

    moved_fields = REPOSITORY_MOVED_FIELDS
    credential_fields = REPOSITORY_CREDENTIAL_FIELDS

    slug: str
    name: str | None = None
    forge: str | None = None
    owner: str
    repo: str
    base_branch: str
    #: The credential the repository acts with, by id or slug.
    credential: str | None = None
    landing_policy: LandingPolicy = LandingPolicy.MERGE_ON_CHECKS
    history: RepositoryHistory = RepositoryHistory.ANY
    allow_no_ci: bool = False
    park_timeout_hours: int | None = None
    no_ci_grace_seconds: int | None = None


class RepositoryPatchRequest(MovedFieldsRequest):
    """A sparse edit: an absent field is unchanged, a present one is set, and an explicit ``null`` is refused on every
    field but ``park_timeout_hours`` and ``no_ci_grace_seconds``, where it clears the field back to its default.
    ``forge`` re-points the repository at a forge by id or slug. A slug that changes keeps resolving to the repository
    until another claims it."""

    moved_fields = REPOSITORY_MOVED_FIELDS
    credential_fields = REPOSITORY_CREDENTIAL_FIELDS

    slug: str | None = None
    name: str | None = None
    forge: str | None = None
    owner: str | None = None
    repo: str | None = None
    base_branch: str | None = None
    #: Re-points the repository at a credential, by id or slug; an explicit ``null`` is refused, since a repository
    #: needs a credential.
    credential: str | None = None
    landing_policy: LandingPolicy | None = None
    history: RepositoryHistory | None = None
    allow_no_ci: bool | None = None
    park_timeout_hours: int | None = None
    no_ci_grace_seconds: int | None = None


class RepositoriesListView(WireModel):
    """Every stored repository — ``GET /api/repositories``."""

    repositories: list[RepositorySummary] = []


REPOSITORY_NOT_FOUND: Final = "urn:blizzard:problem:repository-not-found"


REPOSITORY_SLUG_TAKEN: Final = "urn:blizzard:problem:repository-slug-taken"


REPOSITORY_COORDINATE_TAKEN: Final = "urn:blizzard:problem:repository-coordinate-taken"


class RepositoryNotFoundProblem(ProblemDetails[Literal["urn:blizzard:problem:repository-not-found"]]):
    """A path names a repository the tenant does not hold."""


class RepositorySlugTakenProblem(ProblemDetails[Literal["urn:blizzard:problem:repository-slug-taken"]]):
    """Another repository of the tenant holds the slug."""


class RepositoryCoordinateTakenProblem(ProblemDetails[Literal["urn:blizzard:problem:repository-coordinate-taken"]]):
    """Another repository holds the forge, owner and repo."""


REPOSITORY_PROBLEM_TYPES: frozenset[str] = frozenset(
    {REPOSITORY_NOT_FOUND, REPOSITORY_SLUG_TAKEN, REPOSITORY_COORDINATE_TAKEN}
)

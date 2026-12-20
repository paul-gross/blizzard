"""Forge wire models — the ``/api/forges`` record verbs, and how a repository or work-source write records the
address fields the forge now carries."""

from __future__ import annotations

from typing import Annotated, Any, ClassVar, Final, Literal, Self, cast

from pydantic import BaseModel, ConfigDict, ModelWrapValidatorHandler, PrivateAttr, model_validator
from pydantic.config import JsonDict

from winter_fleet.foundation.landing_policy import LandingPolicy
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.problem import ProblemDetails
from winter_fleet.wire.record_referrer import RecordReferrer
from winter_fleet.wire.vocabulary import OPEN

#: The JSON Schema mark of a field kept on the wire only until a later release removes it.
DEPRECATED_FIELD: JsonDict = {"deprecated": True}


class OldFieldWarning(WireModel):
    """A warning entry of a record write's ``warnings`` — never answered now; kept only for the list's item shape."""

    field: str
    forge_id: str
    forge_slug: str
    message: str


class MovedFieldsRequest(BaseModel):
    """A request body that records which of ``moved_fields`` — the address fields the forge now carries — it was sent,
    with the values sent, as ``moved``, and which of ``credential_fields`` — the secret fields a credential now
    carries — as ``moved_to_credential``, so the domain can refuse each naming where it went. None of them is part of
    the body's schema, and every other undeclared field is refused as ever."""

    model_config = ConfigDict(extra="forbid")

    moved_fields: ClassVar[tuple[str, ...]] = ()
    credential_fields: ClassVar[tuple[str, ...]] = ()
    _moved: tuple[tuple[str, object], ...] = PrivateAttr(default=())
    _moved_to_credential: tuple[str, ...] = PrivateAttr(default=())

    @model_validator(mode="wrap")
    @classmethod
    def _record_moved(cls, data: Any, handler: ModelWrapValidatorHandler[Self]) -> Self:
        moved: tuple[tuple[str, object], ...] = ()
        to_credential: tuple[str, ...] = ()
        if isinstance(data, dict):
            body = cast(dict[str, object], data)
            moved = tuple((name, body[name]) for name in cls.moved_fields if name in body)
            to_credential = tuple(name for name in cls.credential_fields if name in body)
            recorded = {*cls.moved_fields, *cls.credential_fields}
            data = {key: value for key, value in body.items() if key not in recorded}
        model = handler(data)
        model._moved = moved
        model._moved_to_credential = to_credential
        return model

    @property
    def moved(self) -> tuple[tuple[str, object], ...]:
        """Each moved field the body carried, in the order ``moved_fields`` lists them, with the value sent."""
        return self._moved

    @property
    def moved_to_credential(self) -> tuple[str, ...]:
        """Each of ``credential_fields`` the body carried, in the order it lists them."""
        return self._moved_to_credential


class ForgeCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str
    name: str | None = None
    kind: str
    api_base: str
    web_base: str | None = None
    rate_reserve_watching_pct: int | None = None
    rate_reserve_sweeping_pct: int | None = None
    attempt_timeout_seconds: float | None = None
    retry_delays_seconds: list[float] | None = None


class ForgePatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str | None = None
    name: str | None = None
    api_base: str | None = None
    web_base: str | None = None
    rate_reserve_watching_pct: int | None = None
    rate_reserve_sweeping_pct: int | None = None
    attempt_timeout_seconds: float | None = None
    retry_delays_seconds: list[float] | None = None


class ForgeReferenceView(WireModel):
    kind: str
    key: str
    label: str | None = None


class ForgeSummary(WireModel):
    forge_id: str
    slug: str
    name: str
    kind: str
    api_base: str
    web_base: str | None
    web_origin: str
    #: Percent of the rate limit held back from watching callers; ``None`` reads the default.
    rate_reserve_watching_pct: int | None = None
    #: Percent of the rate limit held back from sweeping callers; ``None`` reads the default.
    rate_reserve_sweeping_pct: int | None = None
    attempt_timeout_seconds: float | None
    retry_delays_seconds: list[float] | None
    revision: int
    created_at: str
    created_by: str
    created_by_name: str | None = None
    retired: bool


class ForgeBudgetView(WireModel):
    """One rate budget's last reading of one bucket: the authority its calls go out as and, for a token's, the secret
    it reads (each ``None`` for the anonymous budget), and the limit, remaining and reset the forge last answered
    with."""

    secret_name: str | None
    bucket: str
    limit: int
    remaining: int
    reset: str
    authority: str | None = None


class PolicyHonour(WireModel):
    """Whether the forge can honour one landing policy: ``missing`` names each required capability it does not offer."""

    policy: Annotated[LandingPolicy | Unrecognized, OPEN]
    honoured: bool
    missing: list[str]


class ForgeDetail(ForgeSummary):
    repositories: list[ForgeReferenceView]
    work_sources: list[ForgeReferenceView]
    #: The capabilities the forge offers, by name — what a repository's landing policy is checked against.
    offered: list[str] = []
    #: Whether the forge can honour each landing policy — the same check a repository write is refused by.
    landing_policies: list[PolicyHonour] = []
    #: Each budget's last reading, held in memory since the hub started; empty until the forge has been heard from.
    budgets: list[ForgeBudgetView]


class ForgesListView(WireModel):
    forges: list[ForgeSummary]


FORGE_NOT_FOUND: Final = "urn:blizzard:problem:forge-not-found"


FORGE_IN_USE: Final = "urn:blizzard:problem:forge-in-use"


FORGE_REVISION_CONFLICT: Final = "urn:blizzard:problem:forge-revision-conflict"


FORGE_ORIGIN_TAKEN: Final = "urn:blizzard:problem:forge-origin-taken"


FORGE_SLUG_TAKEN: Final = "urn:blizzard:problem:forge-slug-taken"


class ForgeNotFoundProblem(ProblemDetails[Literal["urn:blizzard:problem:forge-not-found"]]):
    """A path names a forge the tenant does not hold."""


class ForgeInUseDetail(WireModel):
    code: Literal["forge_in_use"] = "forge_in_use"
    message: str
    referrers: list[RecordReferrer]


class ForgeRevisionConflictDetail(WireModel):
    code: Literal["revision_conflict"] = "revision_conflict"
    message: str
    current: int


class ForgeOriginTakenDetail(WireModel):
    code: Literal["forge_origin_taken"] = "forge_origin_taken"
    message: str
    holder: str
    api_base: str


class ForgeSlugTakenDetail(WireModel):
    code: Literal["forge_slug_taken"] = "forge_slug_taken"
    message: str
    slug: str


class ForgeInUseProblem(ProblemDetails[Literal["urn:blizzard:problem:forge-in-use"]]):
    """Enabled records still name the forge."""

    referrers: list[RecordReferrer]


class ForgeRevisionConflictProblem(ProblemDetails[Literal["urn:blizzard:problem:forge-revision-conflict"]]):
    """A forge write read a revision the store no longer holds."""

    current: int


class ForgeOriginTakenProblem(ProblemDetails[Literal["urn:blizzard:problem:forge-origin-taken"]]):
    """Another forge holds the API origin."""

    holder: str
    api_base: str


class ForgeSlugTakenProblem(ProblemDetails[Literal["urn:blizzard:problem:forge-slug-taken"]]):
    """Another forge holds the slug."""

    slug: str


FORGE_PROBLEM_TYPES: frozenset[str] = frozenset(
    {FORGE_NOT_FOUND, FORGE_IN_USE, FORGE_REVISION_CONFLICT, FORGE_ORIGIN_TAKEN, FORGE_SLUG_TAKEN}
)

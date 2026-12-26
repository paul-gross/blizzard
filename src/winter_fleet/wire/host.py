"""Host wire bodies: the host report, add, runner-add and enrollment requests and responses, and the host record,
registry and subscription-usage views."""

from __future__ import annotations

from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from winter_fleet.foundation.runner_connection import RunnerConnection
from winter_fleet.foundation.subscription_miss import SampleMissReason
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.mark import TOLERATED_MARK, MarkReport, MarkView, UnreadableMark
from winter_fleet.wire.problem import ProblemDetails
from winter_fleet.wire.runner import (
    ExternalSubscriptionUsageWindowView,
    RunnerSubscriptionDeclaration,
    SubscriptionUsageView,
)
from winter_fleet.wire.vocabulary import OPEN


class HostRetiredProblem(ProblemDetails[Literal["urn:blizzard:problem:host-retired"]]):
    """A retired host cannot perform this operation."""


class HostNameTakenProblem(ProblemDetails[Literal["urn:blizzard:problem:host-name-taken"]]):
    """A live host already holds the requested name."""


class HostWorkspace(BaseModel):
    """One workspace a host reports: its id and how many environments it holds, ``None`` when it reports none."""

    workspace_id: str
    env_capacity: int | None = None
    claim_limit: int = 1


class HostReportRequest(BaseModel):
    """What the calling host reports about itself — the host its bearer token was issued to. The
    ``workspaces`` and ``subscriptions`` replace what the hub holds, whole. A report is never refused over its
    content: a ``name`` that is blank, or that another live host holds, leaves the held name, and a ``mark`` that is
    absent, ``null`` or invalid leaves the held mark."""

    name: str | None = None
    url: str | None = None
    redirect_uris: list[str] = []
    #: Every origin the host answers on, in declaration order; ``None`` from a host that predates the list.
    urls: list[str] | None = None
    workspaces: list[HostWorkspace] = []
    subscriptions: list[RunnerSubscriptionDeclaration] = []
    #: The Winter Fleet version the host runs; ``None`` from a host that predates the handshake.
    version: str | None = None
    #: The host's own mark now; both members ``null`` clear the held one.
    mark: Annotated[MarkReport | UnreadableMark | None, TOLERATED_MARK] = None


class HostRunnerView(WireModel):
    """One runner standing under a host."""

    runner_id: str
    runner_name: str


class HostRecordResponse(WireModel):
    """A host's own record: its id, tenant, held name, and the runners the hub holds under it that are not retired."""

    host_id: str
    tenant_id: str
    host_name: str
    registered_at: str | None = None
    last_seen_at: str | None = None
    runners: list[HostRunnerView] = []
    #: The digest of the reported icon when the hub lacks it and asks for its upload; ``None`` otherwise.
    mark_icon_wanted: str | None = None


class HostRunnerAddRequest(BaseModel):
    """Add a runner under the calling host, under an initial display name — as ``RunnerAddRequest`` adds one, with the
    host fixed to the caller. ``projects`` is what the runner serves until a registration declares otherwise."""

    #: A blank name is refused (422).
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    projects: list[str] | None = None


class HostAddRequest(BaseModel):
    """Add a host under a name unique among the tenant's live hosts. The hub mints the host's id and bearer token
    together; ``adopt`` places existing runners under it in the same write."""

    #: A blank name is refused (422).
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    adopt: list[str] = []


class HostAddResponse(WireModel):
    """The added host — its hub-minted id, its name, and its plaintext bearer token.

    ``token`` is visible only here, once — only its sha256 hash is kept. The host is added but never connected until
    it first reports with this token."""

    host_id: str
    host_name: str
    token: str
    adopted: list[str] = []


class HostSubscriptionUsageView(SubscriptionUsageView):
    """One of a host's subscriptions with its newest reported usage and the runners spending it."""

    #: The ids of the live runners under the host whose registered subscription is this slug.
    runners: list[str] = Field(default_factory=list)


class SubscriptionMemberView(WireModel):
    """One owner's view of a consolidated subscription — a host's, naming it with ``host_id`` and ``host_name``, or a
    host-less runner's, naming it with ``runner_id``; the fields that do not apply are null."""

    host_id: str | None = None
    host_name: str | None = None
    runner_id: str | None = None
    slug: str
    name: str
    sampled_at: str | None = None
    #: ``"credential_lapsed"`` when this member's newest reported miss outranks its newest sample; ``None`` otherwise.
    condition: Annotated[SampleMissReason | Unrecognized, OPEN] | None = None
    #: This member's newest reported miss's own reason; ``None`` when there is none.
    miss_reason: Annotated[SampleMissReason | Unrecognized, OPEN] | None = None
    #: This member's newest reported miss's own instant; ``None`` alongside ``miss_reason``.
    missed_at: str | None = None
    #: The ids of the live runners spending this member's slug.
    runners: list[str] = Field(default_factory=list)


class ConsolidatedSubscriptionView(WireModel):
    """One plan the tenant spends — the members reporting one account fingerprint, or a lone member with none.
    ``windows`` and ``sampled_at`` are the newest sample among the members not lapsed, else the newest of any."""

    fingerprint: str | None = None
    provider: str | None = None
    sampled_at: str | None = None
    windows: list[ExternalSubscriptionUsageWindowView] = []
    members: list[SubscriptionMemberView] = []


class ConsolidatedSubscriptionListResponse(WireModel):
    """The tenant's subscriptions consolidated by fingerprint, each entry placed by its first member: the hosts'
    members come first, oldest added host first, then host-less runners', by slug within an owner."""

    subscriptions: list[ConsolidatedSubscriptionView] = []


class HostRegistryView(WireModel):
    """One host as an operator sees the registry — including one that has never connected."""

    host_id: str
    host_name: str
    connection: Annotated[RunnerConnection | Unrecognized, OPEN]
    online: bool
    added_at: str
    added_by: str | None = None
    registered_at: str | None = None
    last_seen_at: str | None = None
    url: str | None = None
    redirect_uris: list[str] = []
    #: Every origin the host answers on, in declaration order; the first is `url`.
    urls: list[str]
    workspaces: list[HostWorkspace] = []
    subscriptions: list[RunnerSubscriptionDeclaration] = []
    #: Whether the host holds a bearer token.
    enrolled: bool
    retired: bool = False
    retired_at: str | None = None
    retired_by: str | None = None
    #: The runners standing under the host, retired ones included, oldest added first.
    runner_ids: list[str] = []
    #: Each subscription the host reports, once, with its newest usage and the runners spending it, by slug.
    subscription_usage: list[HostSubscriptionUsageView] = []
    #: The host's own mark; ``None`` when it has none.
    mark: MarkView | None = None


class HostRegistryListResponse(WireModel):
    """The host registry as operators list it — hosts in tenant display order."""

    hosts: list[HostRegistryView] = []


class HostMoveRequest(BaseModel):
    """Choose exactly one placement in the tenant's display order. Anchors are live host ids."""

    model_config = ConfigDict(extra="forbid", strict=True)
    front: bool = False
    before: str | None = Field(default=None, min_length=1)
    after: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def one_placement(self) -> HostMoveRequest:
        if sum((self.front, self.before is not None, self.after is not None)) != 1:
            raise ValueError("choose exactly one of front, before or after")
        return self


class HostRunnersRequest(BaseModel):
    """Place runners under a host, or return them to standing alone — records who did it."""

    runner_ids: Annotated[list[str], Field(min_length=1)]


class HostLifecycleRequest(BaseModel):
    """Revoke a host's token — records who did it."""


class HostRetireRequest(BaseModel):
    """Retire a host and every runner under it — ``force`` releases every chunk they still hold."""

    force: bool = False


class HostEnrollmentResponse(BaseModel):
    """A rotated bearer token for an existing host id.

    ``token`` is the plaintext, visible only here — only its sha256 hash is kept. The old token stops resolving the
    moment this response lands."""

    host_id: str
    token: str


class HostTokenRevocationResponse(BaseModel):
    """The host after its token was revoked — still added, now unenrolled."""

    host: HostRegistryView


class HostRetireResponse(WireModel):
    """The retired host, plus every chunk the retire released from the runners under it."""

    host: HostRegistryView
    released_chunk_ids: list[str] = []


HOST_RETIRED: Final = "urn:blizzard:problem:host-retired"


HOST_NAME_TAKEN: Final = "urn:blizzard:problem:host-name-taken"


HOST_NOT_FOUND: Final = "urn:blizzard:problem:host-not-found"


HOST_LIFECYCLE_CONFLICT: Final = "urn:blizzard:problem:host-lifecycle-conflict"


HOST_RETIREMENT_UNFINISHED: Final = "urn:blizzard:problem:host-retirement-unfinished"


HOST_NOT_ENROLLED: Final = "urn:blizzard:problem:host-not-enrolled"


HOST_HOLDS_ROUTES: Final = "urn:blizzard:problem:host-holds-routes"


HOST_RETIREMENT_INTERRUPTED: Final = "urn:blizzard:problem:host-retirement-interrupted"


class HostNotFoundProblem(ProblemDetails[Literal["urn:blizzard:problem:host-not-found"]]):
    """The named host is not available to the caller."""


class HostLifecycleConflictProblem(ProblemDetails[Literal["urn:blizzard:problem:host-lifecycle-conflict"]]):
    """The host's lifecycle changed during the operation."""


class HostRetirementUnfinishedProblem(ProblemDetails[Literal["urn:blizzard:problem:host-retirement-unfinished"]]):
    """The host's retirement has not finished, so its runners cannot be released."""


class HostNotEnrolledProblem(ProblemDetails[Literal["urn:blizzard:problem:host-not-enrolled"]]):
    """The host holds no token to revoke."""


class HostHoldsRoutesProblem(ProblemDetails[Literal["urn:blizzard:problem:host-holds-routes"]]):
    """A non-forced retirement cannot proceed while a runner under the host holds routes."""


class HostRetirementInterruptedProblem(ProblemDetails[Literal["urn:blizzard:problem:host-retirement-interrupted"]]):
    """A host retirement was interrupted after committing part of its work."""


HOST_PROBLEM_TYPES: frozenset[str] = frozenset(
    {
        HOST_RETIRED,
        HOST_NAME_TAKEN,
        HOST_NOT_FOUND,
        HOST_LIFECYCLE_CONFLICT,
        HOST_RETIREMENT_UNFINISHED,
        HOST_NOT_ENROLLED,
        HOST_HOLDS_ROUTES,
        HOST_RETIREMENT_INTERRUPTED,
    }
)

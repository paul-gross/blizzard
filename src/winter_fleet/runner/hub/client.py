"""The hub-client seam — the runner's outbound-only edge to the hub HTTP API.

Every fleet call presents the runner's own bearer token, and the hub takes the runner's identity
from that token alone. The calls made under an operator's credential instead — adding a runner or a
host — have their own narrow port, :class:`IHubRunnerAdmin`, and the calls a host makes under its own
token have theirs, :class:`IHostHubClient`."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol

from winter_fleet.foundation.claim_denials import ClaimDenialReason
from winter_fleet.foundation.gate_enforceability import UnenforceableGateReason
from winter_fleet.foundation.marks import Icon
from winter_fleet.foundation.queue_policy import QueueMatchPolicy
from winter_fleet.foundation.roles import domain_model
from winter_fleet.foundation.runner_tokens import RunnerTokenRefusalReason
from winter_fleet.foundation.runner_version import VersionRefusalReason
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.runner.environments.provider import WorktreeTarget
from winter_fleet.runner.harness.capability_snapshot import HarnessCapability
from winter_fleet.runner.hub.check_plan import Plan, PlanRequest
from winter_fleet.runner.hub.served_projects import ServedProject
from winter_fleet.runner.marks.model import DeclaredMark
from winter_fleet.runner.node_steps.chunk_state import ChunkState
from winter_fleet.runner.node_steps.envelope import Envelope
from winter_fleet.runner.node_steps.submissions import ApplyReply, Completion, GateSubmission


class HubClientError(RuntimeError):
    """A hub call failed at the transport level (unreachable, 5xx, malformed body).

    A 409 route conflict and a 403 paused denial are **not** errors — they are expected
    claim outcomes returned as :class:`RouteClaimOutcome`."""


class CheckPlanDeferred(HubClientError):
    """The holder can resume selection on the same lease after registration recovers."""


class CheckPlanRefused(HubClientError):
    """The request's ownership fence no longer admits shell execution."""


class CompletionRefused(HubClientError):
    """The hub definitively refused the completion; reconcile the visit before disposing it."""


class ChunkNotFoundError(HubClientError):
    """The hub reports a chunk unknown (404) — terminal, not transient.

    Still a :class:`HubClientError`, so an unaware caller degrades to the retry behavior."""


class ChunkEndedError(HubClientError):
    """The hub refuses a chunk-scoped call because the chunk has ended (409) — terminal, not transient:
    an envelope read with no current runner node, or a rekey of a route on a ``done``/``stopped`` chunk —
    or because it has no live route (404 on a rekey).
    ``detail`` is the hub's refusal text. Still a :class:`HubClientError`, so an unaware caller retries."""

    def __init__(self, message: str, *, detail: str) -> None:
        super().__init__(message)
        self.detail = detail


class IdentityRouteMissing(HubClientError):
    """The hub answered the identity read 404: it predates ``GET /api/fleet/identity``, so the runner
    learns which runner its token belongs to from its registration's reply instead."""


@domain_model
@dataclass(frozen=True)
class VersionRefusal:
    """The hub's refusal of this runner's version; ``detail`` names what to upgrade."""

    reason: VersionRefusalReason | Unrecognized
    runner_version: str | None
    hub_version: str
    floor: str
    detail: str


class RunnerVersionRefused(HubClientError):
    """The hub's window refused a registration (409); a :class:`HubClientError`, read as an outage if unhandled."""

    def __init__(self, refusal: VersionRefusal) -> None:
        super().__init__(refusal.detail)
        self.refusal = refusal


class RunnerAddRefusalReason(StrEnum):
    """Why the hub refused to add a runner: ``UNSUPPORTED``, the hub predates adding runners under a
    host (404); ``NO_SUCH_PROJECT``, a named project is none the tenant holds (422)."""

    UNSUPPORTED = "unsupported"
    NO_SUCH_PROJECT = "no_such_project"


class RunnerAddRefused(HubClientError):
    """The hub answered an add with a refusal — terminal for the caller, never retried. ``reason``
    says which; ``detail`` is the hub's refusal text. Still a :class:`HubClientError`."""

    def __init__(self, message: str, *, reason: RunnerAddRefusalReason, detail: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.detail = detail


class HostAddRefusalReason(StrEnum):
    """Why the hub refused to add a host — no accepted operator session (401), no permission (403), a
    hub predating hosts (404/405), a live host holding the name (409), several enterable tenants and
    none named (409), a named tenant the operator may not enter (404), or an unknown adopted runner (404)."""

    SIGN_IN_REQUIRED = "sign_in_required"
    FORBIDDEN = "forbidden"
    UNSUPPORTED = "unsupported"
    NAME_TAKEN = "name_taken"
    TENANT_REQUIRED = "tenant_required"
    NO_SUCH_TENANT = "no_such_tenant"
    RUNNER_NOT_FOUND = "runner_not_found"


class HostAddRefused(HubClientError):
    """The hub answered a host add with a refusal — terminal for the caller, never retried.
    ``reason`` says which; ``detail`` is the hub's refusal text. Still a :class:`HubClientError`."""

    def __init__(self, message: str, *, reason: HostAddRefusalReason, detail: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.detail = detail


class HostRunnerRetireRefused(HubClientError):
    """The hub refused to retire a runner under the host (409): it still holds chunks, which a retire with
    ``force`` releases, or it was retired or reinstated at the hub while the retire was decided, which a retire
    run again decides on the current state. ``detail`` is the hub's refusal text, naming each held chunk or the
    runner that changed. Still a :class:`HubClientError`."""

    def __init__(self, message: str, *, detail: str) -> None:
        super().__init__(message)
        self.detail = detail


class HostRefusalReason(StrEnum):
    """Why the hub refused a call under the host's own token: ``CREDENTIAL_REFUSED``, the token is
    missing, unknown, or revoked (401); ``RETIRED``, its host is retired (403); ``NOT_FOUND``, the hub answered 404 —
    on every host route but retire, a hub that predates hosts; on retire, also a runner that does not
    stand under the host; ``VERSION_REFUSED``, the window refuses the host's version (409)."""

    CREDENTIAL_REFUSED = "credential_refused"
    RETIRED = "retired"
    NOT_FOUND = "not_found"
    VERSION_REFUSED = "version_refused"


@domain_model
@dataclass(frozen=True)
class HostRefused:
    """The hub's typed refusal of a host call: its ``reason``, the status it answered, and its
    refusal text."""

    reason: HostRefusalReason
    status: int
    detail: str


@domain_model
@dataclass(frozen=True)
class HostReportedWorkspace:
    """One workspace a host reports: its id, and how many environments it holds — ``None`` when it
    reports none."""

    workspace_id: str
    env_capacity: int | None = None
    claim_limit: int = 1


@domain_model
@dataclass(frozen=True)
class HostReport:
    """What a host reports about itself each tick: its public URL, the panel's sign-in callback
    URIs, its workspaces, and the subscriptions it declares. The hub replaces what it holds with
    ``workspaces`` and ``subscriptions`` whole."""

    url: str | None = None
    redirect_uris: tuple[str, ...] = ()
    #: Every public origin, in declaration order; ``url`` is the first.
    urls: tuple[str, ...] = ()
    workspaces: tuple[HostReportedWorkspace, ...] = ()
    subscriptions: tuple[SubscriptionDeclaration, ...] = ()
    #: The host's mark; ``None`` states nothing about it, so the hub keeps the one it holds.
    mark: DeclaredMark | None = None


class IHostReportSource(Protocol):
    """The host's report as it stands at each call."""

    def report(self) -> HostReport: ...


@domain_model
@dataclass(frozen=True)
class HostHeldRunner:
    """One runner the hub holds under a host: its id and the name the hub holds for it."""

    runner_id: str
    runner_name: str


@domain_model
@dataclass(frozen=True)
class HostRecord:
    """A host's own record as the hub answers it: the hub-minted ``hs_`` id, its tenant, the name
    the hub holds, and the runners it holds under the host that are not retired."""

    host_id: str
    tenant_id: str
    host_name: str
    runners: tuple[HostHeldRunner, ...] = ()
    #: The digest of the reported icon, when the hub does not hold it and asks for its upload.
    mark_icon_wanted: str | None = None

    def serves(self, tenant_id: str | None) -> bool:
        """Whether this host serves the named tenant, or no tenant was requested."""
        return tenant_id is None or self.tenant_id == tenant_id


@domain_model
@dataclass(frozen=True)
class HostFactPushAck:
    """The hub's acknowledgement of one host-lane push against the host's own high-water mark: the
    new mark, and the pushed seqs partitioned into applied, already applied, and rejected for a
    non-idempotency reason."""

    high_water: int
    applied: list[int]
    already_applied: list[int]
    rejected: list[int]


@domain_model
@dataclass(frozen=True)
class RetiredHostRunner:
    """A runner the hub just retired under the host, and the chunks the retire released from it."""

    runner_id: str
    released_chunk_ids: tuple[str, ...] = ()


@domain_model
@dataclass(frozen=True)
class IssuedHost:
    """A host the hub just added: its minted ``hs_`` id, its name, and the plaintext bearer token
    minted with the id — shown by the hub this once."""

    host_id: str
    host_name: str
    token: str


@domain_model
@dataclass(frozen=True)
class QueueWorkRef:
    """One work pointer a ready chunk carries: its source and the source-native ref."""

    source: str
    ref: str


@domain_model
@dataclass(frozen=True)
class QueueBlock:
    """A ready chunk's blocked marking: its earliest-declared unmet prerequisite, and how many
    prerequisites are unmet."""

    prerequisite_chunk_id: str
    unmet_count: int = 1


@domain_model
@dataclass(frozen=True)
class QueueEntry:
    """One ready chunk, in the hub's queue order."""

    chunk_id: str
    graph_id: str
    position: int
    environments_wanted: int = 1
    work_refs: list[QueueWorkRef] = field(default_factory=list[QueueWorkRef])
    blocked: QueueBlock | None = None
    #: The chunk's project, as the hub names it; ``None`` from a hub that does not say.
    project_id: str | None = None
    #: The chunk's repository targets, as the hub names them; ``None`` from a hub that does not say.
    repository_targets: tuple[WorktreeTarget, ...] | None = None
    shell_node: bool = False


@domain_model
@dataclass(frozen=True)
class SubscriptionDeclaration:
    """One provider subscription this runner declares at registration — the key every usage
    fact names it by."""

    slug: str
    name: str
    provider: str


@domain_model
@dataclass(frozen=True)
class BindingDeclaration:
    """One project this runner serves through a workspace of its host."""

    project: str
    workspace_id: str


@domain_model
@dataclass(frozen=True)
class DecliningDeclaration:
    """One throttle this runner reports as saying no to new work: its ``lever``, the ``detail`` reading, the
    ``subscription`` it concerns when it names one, and ``until`` — when its hold expects to lift."""

    lever: str
    detail: str
    subscription: str | None = None
    until: datetime | None = None


@domain_model
@dataclass(frozen=True)
class HubQuestion:
    """A worker's question as the hub holds it, with its derived answer and delivery state."""

    question_id: str
    chunk_id: str
    runner_id: str
    epoch: int
    question: str
    asked_at: str
    node_id: str | None = None
    session_id: str | None = None
    harness_id: str | None = None
    options: list[str] = field(default_factory=list[str])
    answered: bool = False
    answer: str | None = None
    answered_by: str | None = None
    answered_at: str | None = None
    delivered: bool = False
    delivered_at: str | None = None


@domain_model
@dataclass(frozen=True)
class ClaimRequest:
    """A complete route the claiming runner asks the hub for: the chunk, its workspace, the
    environments it already bound, and the repository targets it prepared them at. The hub knows the claimant from
    its token."""

    chunk_id: str
    workspace_id: str
    environment_ids: list[str]
    #: ``None`` when it prepared at none — the hub then admits the claim only while no target is a link's own branch.
    repository_targets: tuple[WorktreeTarget, ...] | None = None
    shell_checks: bool = False


@domain_model
@dataclass(frozen=True)
class ClaimedRoute:
    """A won claim — the route, the chunk's first node envelope, and the route's plaintext
    capability token, which the hub returns exactly once."""

    chunk_id: str
    runner_id: str
    workspace_id: str
    environment_ids: list[str]
    envelope: Envelope
    route_token: str


@domain_model
@dataclass(frozen=True)
class ClaimConflict:
    """A lost race: another runner holds the chunk's route."""

    chunk_id: str
    held_by_runner_id: str | None
    detail: str = "chunk already claimed"


@domain_model
@dataclass(frozen=True)
class TerminalDenial:
    """The chunk stands at a status no claim is legal from — ended for good (``done``,
    ``stopped``) or not ready yet."""

    chunk_id: str
    status: str
    detail: str = "chunk is terminal"


@domain_model
@dataclass(frozen=True)
class DependencyDenial:
    """The chunk stands on a prerequisite that has not reached ``done``."""

    chunk_id: str
    prerequisite_chunk_id: str | None
    detail: str = "chunk depends on an unmet prerequisite"


@domain_model
@dataclass(frozen=True)
class IncompatibleDenial:
    """The hub will not give this runner the chunk: ``reason`` says what it lacks — the capabilities
    to run every lineage the chunk can reach, or the chunk's project among those it serves, which
    ``detail`` then names. Either way the runner moves on; the reason is for its log."""

    chunk_id: str
    incompatible_runner_id: str | None
    detail: str = "runner capabilities no longer satisfy the chunk's reachable lineage"
    reason: ClaimDenialReason | Unrecognized = ClaimDenialReason.CAPABILITY


@domain_model
@dataclass(frozen=True)
class PausedDenial:
    """The hub refuses this runner itself — paused, retired, or unregistered — and ``detail``
    names which."""

    chunk_id: str
    runner_id: str | None
    detail: str = "runner is paused at the hub"


@domain_model
@dataclass(frozen=True)
class RouteClaimOutcome:
    """The result of a route claim: exactly one of ``claimed`` / ``conflict`` /
    ``denied_paused`` / ``denied_terminal`` / ``denied_dependency`` / ``denied_incompatible``
    set — construction refuses any other count. A conflict is a race this claim lost; every
    denial means the hub refused it before any race."""

    claimed: ClaimedRoute | None = None
    conflict: ClaimConflict | None = None
    denied_paused: PausedDenial | None = None
    denied_terminal: TerminalDenial | None = None
    denied_dependency: DependencyDenial | None = None
    denied_incompatible: IncompatibleDenial | None = None

    def __post_init__(self) -> None:
        arms = (
            self.claimed,
            self.conflict,
            self.denied_paused,
            self.denied_terminal,
            self.denied_dependency,
            self.denied_incompatible,
        )
        set_count = sum(arm is not None for arm in arms)
        if set_count != 1:
            raise ValueError(f"a route claim outcome sets exactly one arm, not {set_count}")

    @property
    def won(self) -> bool:  # ast-grep-ignore: bzh:property-delegates
        return self.claimed is not None


@domain_model
@dataclass(frozen=True)
class PushedFact:
    """One buffered runner fact as it is pushed: its per-runner ``seq``, its ``noun.verb`` kind,
    and its kind-specific payload as the stored JSON object text, sent undecoded."""

    seq: int
    kind: str
    payload_text: str


@domain_model
@dataclass(frozen=True)
class FactPushAck:
    """The hub's acknowledgement of one push against its high-water mark: the new mark, and the
    pushed seqs partitioned into applied, already applied, and rejected for a non-idempotency
    reason. ``route_ended`` is the subset of ``rejected`` the hub refused because the fact's chunk
    has no live route."""

    high_water: int
    applied: list[int]
    already_applied: list[int]
    rejected: list[int]
    route_ended: list[int]


@domain_model
@dataclass(frozen=True)
class TranscriptPush:
    """One buffered transcript record as it is pushed: its lane ``seq`` and its body — the
    record's every field but ``seq``, in the canonical turn format."""

    seq: int
    body: dict[str, Any]


@domain_model
@dataclass(frozen=True)
class TranscriptPushAck:
    """The hub's acknowledgement of one transcript push against the lane's high-water mark.
    ``capped`` records are acknowledged with their content dropped; ``refused`` ones, whose
    lease epoch another holder owns, are acknowledged and never stored."""

    high_water: int
    applied: list[int] = field(default_factory=list[int])
    already_applied: list[int] = field(default_factory=list[int])
    capped: list[int] = field(default_factory=list[int])
    refused: list[int] = field(default_factory=list[int])


@domain_model
@dataclass(frozen=True)
class HubVersionWindow:
    """The hub's compatibility window: the oldest major.minor line it admits, and the newest, which is its own."""

    floor: str
    ceiling: str


@domain_model
@dataclass(frozen=True)
class UnenforceableGate:
    """A gate the hub reports as not enforceable, with its reason as the hub named it."""

    node: str
    reason: UnenforceableGateReason | Unrecognized


@domain_model
@dataclass(frozen=True)
class RegistrationReply:
    """The hub's reply to a successful registration. ``tenant_*``, ``projects`` (one per declared entry as the hub
    resolved it), ``hub_version``, ``window`` and ``unenforceable_gates`` are ``None`` from a hub that predates them."""

    runner_id: str
    runner_name: str
    first_registration: bool
    tenant_id: str | None = None
    tenant_name: str | None = None
    projects: tuple[ServedProject, ...] | None = None
    hub_version: str | None = None
    window: HubVersionWindow | None = None
    #: The registered gates the hub reports as not enforceable; ``None`` from a hub that predates the report.
    unenforceable_gates: tuple[UnenforceableGate, ...] | None = None
    #: The digest of the reported icon, when the hub does not hold it and asks for its upload.
    mark_icon_wanted: str | None = None


@domain_model
@dataclass(frozen=True)
class TokenIdentity:
    """The runner the hub says a presented bearer token belongs to — its id and current name, and
    its tenant's id and name (``None`` from a hub that predates tenants), and the hub's ``fleet`` flags (empty from
    a hub that predates them)."""

    runner_id: str
    runner_name: str
    tenant_id: str | None = None
    tenant_name: str | None = None
    fleet_flags: Mapping[str, bool] = field(default_factory=dict[str, bool])

    def serves(self, tenant_id: str | None) -> bool:
        """Whether this runner serves ``tenant_id``; naming no tenant, or a hub that names none, settles none."""
        return tenant_id is None or self.tenant_id is None or self.tenant_id == tenant_id


@domain_model
@dataclass(frozen=True)
class TokenRefusal:
    """The hub's refusal of a presented bearer token. ``runner_id`` names the runner a ``revoked``
    or ``retired`` token was issued to; ``None`` for a ``missing`` or ``unknown`` one."""

    reason: RunnerTokenRefusalReason | Unrecognized
    runner_id: str | None = None


@domain_model
@dataclass(frozen=True)
class OperatorTenant:
    """A tenant the operator may add a runner in — its id, the only way to name it, and its name."""

    tenant_id: str
    name: str


@domain_model
@dataclass(frozen=True)
class IssuedIdentity:
    """A runner the hub just added: its minted id, its initial name, and the plaintext bearer token
    minted with the id — shown by the hub this once."""

    runner_id: str
    runner_name: str
    token: str


class IChunkStatusReader(Protocol):
    """The chunk-status read alone, narrowed from :class:`IHubClient` (``bzh:seam-size-ceiling``)."""

    def chunk_statuses(self, chunk_ids: Iterable[str]) -> dict[str, ChunkState]:
        """``GET /api/fleet/chunk-statuses`` (repeatable ``chunk_id``) — every requested id
        present in the store, keyed by ``chunk_id``; an id the hub doesn't know is simply
        absent, never an error. A transport/5xx failure raises ``HubClientError`` for the
        whole call."""
        ...


class ITranscriptPusher(Protocol):
    """The transcript push alone, narrowed from :class:`IHubClient` (``bzh:seam-size-ceiling``)."""

    def push_transcripts(self, records: Sequence[TranscriptPush]) -> TranscriptPushAck:
        """``POST /api/fleet/transcripts`` — the transcript lane's own store-and-forward
        push, seq-idempotent against its own high-water mark. Structurally independent
        of :meth:`push_facts`: a wedged or slow
        transcript flush never blocks it."""
        ...


class IArtifactChecker(Protocol):
    """The advisory artifact-format check alone, narrowed from :class:`IHubClient` (``bzh:seam-size-ceiling``)."""

    def check_artifact(self, chunk_id: str, name: str, content: str) -> str | None:
        """``POST /api/fleet/chunks/{id}/artifact-check`` — the hub's refusal of ``content`` for the format its
        graph owes ``name``, or ``None`` when it passes. Every failure to get a usable verdict (transport error,
        timeout, an old hub's 404, an upstream auth refusal, a malformed reply) raises ``HubClientError``."""
        ...


class IBindingRecoveryHub(Protocol):
    """The route-fenced operations for incomplete-binding recovery."""

    def chunk_definitively_missing(self, chunk_id: str) -> bool:
        """A scoped, typed chunk-not-found response, never an outage or generic 404."""
        ...

    def release_throttled(self, chunk_id: str, *, epoch: int, route_id: str, route_token: str) -> bool: ...

    def rekey_route_token_for_recovery(self, chunk_id: str, *, route_id: str) -> str: ...

    def release_incomplete_binding(
        self,
        chunk_id: str,
        *,
        epoch: int,
        route_token: str,
        route_id: str,
        workspace_id: str,
        environment_ids: list[str],
        local_environment_ids: list[str],
        local_workspace_ids: list[str | None],
    ) -> bool: ...

    def release_active_dormant(
        self, chunk_id: str, *, epoch: int, route_id: str, workspace_id: str, environment_ids: list[str]
    ) -> bool: ...


class ICheckPlanner(Protocol):
    """The only hub operation a shell worker needs."""

    def check_plan(self, chunk_id: str, request: PlanRequest) -> Plan:
        """Resolve effective commands for the admitted attempt."""
        ...


class IMarkIconUploader(Protocol):
    """The runner's icon upload alone, narrowed from :class:`IHubClient` (``bzh:seam-size-ceiling``)."""

    def upload_mark_icon(self, runner_id: str, icon: Icon) -> None:
        """``PUT /api/fleet/runners/{id}/mark/icon`` — send the icon a registration's reply asked for, which becomes the
        runner's mark. Raises :class:`HubClientError` when the hub refuses it."""
        ...


class IHubClient(
    IChunkStatusReader,
    ITranscriptPusher,
    IArtifactChecker,
    IBindingRecoveryHub,
    ICheckPlanner,
    IMarkIconUploader,
    Protocol,
):
    """The runner's client of the hub API. Outbound-only."""

    def peek_queue(
        self,
        capabilities: Sequence[HarnessCapability],
        *,
        policy: QueueMatchPolicy,
        projects: Sequence[str] | None = None,
        repository_targets: bool = False,
        shell_checks: bool = False,
        shell_only: bool = False,
    ) -> list[QueueEntry]:
        """``POST /api/fleet/queue/peek`` — at most one queue entry matching ``capabilities``
        under ``policy``, narrowed to the ``projects`` it names, whose per-project hold
        they also scope, when any are named; a refusal raises ``HubClientError``. ``repository_targets`` says this
        runner prepares at the targets an entry names — without it the hub offers no chunk a project link's own
        branch targets."""
        ...

    def claim_route(self, claim: ClaimRequest) -> RouteClaimOutcome:
        """``POST /api/fleet/routes`` — claim work; 409 loses the race (or, distinctly,
        the chunk is already terminal or stands on an unmet prerequisite), 403 means
        the hub registry already has this runner paused."""
        ...

    def submit_completion(self, chunk_id: str, completion: Completion) -> ApplyReply:
        """``POST /api/fleet/chunks/{id}/completions`` — the atomic, epoch-fenced write."""
        ...

    def submit_decision(self, chunk_id: str, gate: GateSubmission) -> ApplyReply:
        """``POST /api/fleet/chunks/{id}/decisions`` — a runner-config gate parks the chunk."""
        ...

    def push_facts(self, facts: Sequence[PushedFact]) -> FactPushAck:
        """``POST /api/fleet/events`` — store-and-forward fact push, seq-idempotent."""
        ...

    def get_envelope(self, chunk_id: str) -> Envelope:
        """``GET /api/fleet/chunks/{id}/envelope`` — the idempotent envelope re-read. Raises
        :class:`ChunkNotFoundError` for an unknown chunk and :class:`ChunkEndedError` for one
        that has ended."""
        ...

    def hub_advance(self, chunk_id: str) -> None:
        """``POST /api/fleet/chunks/{id}/hub-advance`` — drive a chunk parked at a generic
        hub command node one step.

        ``ran=False`` means the hub declined to run a step this call; a later call may run it."""
        ...

    def get_question(self, question_id: str) -> HubQuestion:
        """``GET /api/fleet/questions/{id}`` — the runner's answer poll, by question id."""
        ...

    def register_runner(
        self,
        name: str,
        workspace_id: str,
        *,
        env_capacity: int | None = None,
        url: str | None = None,
        redirect_uris: tuple[str, ...] = (),
        capabilities: tuple[HarnessCapability, ...] = (),
        shell_checks: bool = False,
        subscriptions: tuple[SubscriptionDeclaration, ...] | None = (),
        gates: tuple[str, ...] = (),
        projects: tuple[str, ...] | None = None,
        bindings: tuple[BindingDeclaration, ...] | None = None,
        agents: int | None = None,
        subscription: str | None = None,
        declining: tuple[DecliningDeclaration, ...] | None = None,
        mark: DeclaredMark | None = None,
    ) -> RegistrationReply:
        """``POST /api/fleet/runners`` — register the runner this client's token names under its
        declared ``name``, and learn its hub-minted id from the reply. Idempotent, and refreshes the
        runner's liveness at the hub. Every optional field is unconditionally overwritten each call
        but ``subscriptions``, which ``None`` omits — a runner of a registered host, whose host reports the
        roster, sends none.
        ``gates`` is the runner's own configured human-gate node names — reported for display, never
        read back to enforce. ``projects`` is the projects the runner serves, by id or slug: sent as
        given, ``None`` as null — never ``[]`` — so the hub keeps the declaration it holds, where
        ``()`` declares that the runner serves none. ``bindings`` is the same declaration by workspace and agent count,
        which a hub that reads it takes over ``projects`` for; ``agents`` is the runner's one shared count,
        ``None`` declaring none; ``subscription`` is the slug of the declared
        subscription the runner spends, ``None`` naming none. ``declining`` is the throttles saying no right now, one
        reason each: ``()`` for none, ``None`` omitted as null, which the hub reads as none. ``mark`` is the runner's
        mark, ``None`` omitted, so the hub keeps the one it holds. A refused version raises
        :class:`RunnerVersionRefused`, a refused token :class:`HubClientError`."""
        ...

    def fetch_runner_paused(self, runner_id: str) -> bool:
        """``GET /api/fleet/runners/{id}`` — the runner's declarative pause brake, read outbound."""
        ...

    def rekey_route_token(self, chunk_id: str) -> str:
        """``POST /api/fleet/chunks/{id}/route-token`` — rotate the chunk's route
        capability token. Why it exists: `src/winter_fleet/hub/domain/execution/claim.py`'s
        ``ClaimService.rekey``. Raises :class:`ChunkEndedError` when the live route sits on an
        ended chunk (409) or the chunk has no live route (404)."""
        ...

    def release(self, chunk_id: str, *, epoch: int, route_token: str | None, reason: str) -> bool:
        """``POST /api/fleet/chunks/{id}/release`` — give the route this runner holds back, so the chunk re-derives
        ``ready`` at its current node. True only when the hub accepted it; a refusal — stale or not running (409), not
        the holder (403), or an unknown chunk or route (404, which a hub predating the route also answers) — is
        False, and leaves the route this runner's. A transport error raises :class:`HubClientError`."""
        ...


class ITokenIdentityReader(Protocol):
    """Ask the hub who this client's runner bearer token belongs to (``bzh:seam-size-ceiling``)."""

    def identity(self) -> TokenIdentity | TokenRefusal:
        """``GET /api/fleet/identity`` — the token's runner, or the hub's typed ``401`` refusal
        telling a missing, unknown, revoked, and retired token apart. Side-effect free at the hub:
        it registers nothing and records no liveness. Any other answer — unreachable, a 5xx, or a
        hub without the route (404) — raises :class:`HubClientError`."""
        ...


class IRunnerAdder(Protocol):
    """Add a runner under the credential that stands behind the caller (``bzh:seam-size-ceiling``)."""

    def add_runner(self, name: str, *, projects: tuple[str, ...] | None = None) -> IssuedIdentity:
        """Add a runner under the initial ``name``, serving the projects ``projects`` names — or, with
        ``None``, the tenant's only project; the hub mints its id and bearer token together. A refusal
        raises :class:`RunnerAddRefused`; an unreachable hub or a 5xx raises :class:`HubClientError`,
        and the hub has added nothing the caller can use."""
        ...


class IHubRunnerAdmin(Protocol):
    """The runner-side calls made under an operator's credential rather than a runner token: adding
    a host, and listing the tenants the operator may add one in. Its credential is the operator's
    signed-in session for the hub when one is held, and none otherwise — never a runner token. A hub
    without sign-in admits no credential; any other answers 401."""

    def tenants(self) -> list[OperatorTenant]:
        """``GET /api/me`` — every tenant the operator may enter, ordered by id; empty from a hub
        that predates tenants. Any failure raises :class:`HubClientError`."""
        ...

    def add_host(self, name: str, *, tenant_id: str | None = None, adopt: tuple[str, ...] = ()) -> IssuedHost:
        """``POST /api/hosts`` — add a host under ``name`` in the tenant ``tenant_id`` names, or, with
        none named, the one the hub resolves for the operator, placing the runners ``adopt`` names under
        it in the same write; the hub mints its id and bearer token together. A refusal raises
        :class:`HostAddRefused`; an unreachable hub or a 5xx raises :class:`HubClientError`, and the hub
        has added nothing the caller can use."""
        ...


class IHostReporter(Protocol):
    """The host's report and the icon its answer asks for, narrowed from :class:`IHostHubClient`
    (``bzh:seam-size-ceiling``)."""

    def report(self, report: HostReport) -> HostRecord | HostRefused:
        """``POST /api/fleet/host`` — report the host and its version, and read its record back. Never refused
        over its content — it doubles as the heartbeat — but a refused version answers ``VERSION_REFUSED``."""
        ...

    def upload_mark_icon(self, icon: Icon) -> None:
        """``PUT /api/fleet/host/mark/icon`` — send the icon a report's answer asked for, which becomes the host's
        mark. Raises :class:`HubClientError` when the hub refuses it, for the token's refusals too."""
        ...


class IHostRecordReader(Protocol):
    """The host's record read alone, narrowed from :class:`IHostHubClient` (``bzh:seam-size-ceiling``)."""

    def record(self) -> HostRecord | HostRefused:
        """``GET /api/fleet/host`` — the host's own record, reporting nothing."""
        ...


class IHostFactPusher(Protocol):
    """The host's fact push alone, narrowed from :class:`IHostHubClient` (``bzh:seam-size-ceiling``)."""

    def push_facts(self, facts: Sequence[PushedFact]) -> HostFactPushAck | HostRefused:
        """``POST /api/fleet/host/events`` — push the host's own buffered facts, ordered by seq,
        de-duplicated at the hub against the host's own mark."""
        ...


class IHostRunnerAdder(Protocol):
    """The runner add under the host's token alone, narrowed from :class:`IHostHubClient`
    (``bzh:seam-size-ceiling``)."""

    def add_runner(self, name: str, *, projects: tuple[str, ...] | None = None) -> IssuedIdentity | HostRefused:
        """``POST /api/fleet/host/runners`` — add a runner under the host, in its tenant, under the
        initial ``name``, serving the projects ``projects`` names — or, with ``None``, the tenant's only
        project; the hub mints its id and bearer token together. A named project the tenant does not hold
        raises :class:`RunnerAddRefused`."""
        ...


class IHostRunnerRetirer(Protocol):
    """The runner retire under the host's token alone, narrowed from :class:`IHostHubClient`
    (``bzh:seam-size-ceiling``)."""

    def retire_runner(self, runner_id: str, *, force: bool = False) -> RetiredHostRunner | HostRefused:
        """``POST /api/fleet/host/runners/{runner_id}/retire`` — retire a runner under the host. The hub
        refuses one that still holds chunks unless ``force`` releases them, and one retired or reinstated
        while the retire was decided, raising :class:`HostRunnerRetireRefused` with its refusal."""
        ...


class IHostHubClient(IHostReporter, IHostRecordReader, IHostFactPusher, IHostRunnerAdder, IHostRunnerRetirer, Protocol):
    """The calls a host makes under its own bearer token, every one under ``/api/fleet/host``. The hub
    takes the host from the token alone. Each answers its result, or :class:`HostRefused` when the hub
    refuses the token (401, 403) or answers 404 — but the icon upload, which has no result and raises; an
    unreachable hub, a 5xx, or any other refusal raises :class:`HubClientError`."""

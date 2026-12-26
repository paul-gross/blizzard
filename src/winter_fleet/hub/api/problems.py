"""Factories for hub-authored problem models.

Callers supply the already-sanitized instance and detail.
"""

from __future__ import annotations

from collections.abc import Sequence

from winter_fleet.auth_core import Permission
from winter_fleet.foundation.chunk_status import ChunkStatus
from winter_fleet.foundation.claim_denials import ClaimDenialReason
from winter_fleet.foundation.release_refusals import ReleaseRefusalReason
from winter_fleet.foundation.tenants import DEPRECATED_TENANT_HEADER, TENANT_HEADER
from winter_fleet.hub.domain.chunk.errors import ChunkNotFound
from winter_fleet.hub.domain.execution.claim import (
    ClaimConflict,
    ClaimDeniedDependency,
    ClaimDeniedIncompatible,
    ClaimDeniedNotReady,
    ClaimDeniedPaused,
    ClaimDeniedTerminal,
    ClaimDeniedUnregistered,
    ClaimDeniedVersionRefused,
    RekeyDeniedNotHolder,
    RekeyDeniedTerminal,
)
from winter_fleet.hub.domain.execution.envelope import NoCurrentNode
from winter_fleet.hub.domain.execution.fleet import RetireInterrupted
from winter_fleet.hub.domain.execution.release import ReleaseRefusalKind, ReleaseRefused
from winter_fleet.hub.domain.kernel.pagination import MalformedCursor
from winter_fleet.hub.domain.observability.transcripts import LeaseSegmentsNotOwned
from winter_fleet.hub.domain.operations.pause import ChunkNotPausable
from winter_fleet.hub.domain.projects.model import ProjectRequired
from winter_fleet.hub.domain.runners.federation import SignInEnded
from winter_fleet.hub.domain.runners.host import HostNameTaken, HostRetired, RunnerAlreadyHosted
from winter_fleet.hub.domain.runners.registration import (
    DuplicateCapabilityHarness,
    RunnerHoldsRoutes,
    RunnerLifecycleConflict,
    RunnerNeverConnected,
    RunnerRetired,
    RunnerTokenRefused,
)
from winter_fleet.hub.domain.runners.served import UnknownServedProject
from winter_fleet.hub.domain.runners.version import RunnerVersionRefused
from winter_fleet.wire import auth as auth_wire
from winter_fleet.wire import cadence as cadence_wire
from winter_fleet.wire import chunk as chunk_wire
from winter_fleet.wire import config as config_wire
from winter_fleet.wire import decision as decision_wire
from winter_fleet.wire import egress as egress_wire
from winter_fleet.wire import graph as graph_wire
from winter_fleet.wire import host as host_wire
from winter_fleet.wire import problem as problem_types
from winter_fleet.wire import project as project_wire
from winter_fleet.wire import question as question_wire
from winter_fleet.wire import route as route_wire
from winter_fleet.wire import runner as runner_wire
from winter_fleet.wire import secret as secret_wire
from winter_fleet.wire import system_artifact as system_artifact_wire
from winter_fleet.wire import tenant as tenant_wire
from winter_fleet.wire import traces as traces_wire
from winter_fleet.wire import transcript_segment as transcript_segment_wire
from winter_fleet.wire.auth import (
    AuthenticationRequiredProblem,
    AuthenticationRevokedProblem,
    AuthenticationUnresolvedProblem,
    CliPkceRequiredProblem,
    CliRedirectRefusedProblem,
    CliTokenRefusedProblem,
    FederationClientRefusedProblem,
    FederationNoProviderProblem,
    FederationResponseModeProblem,
    IdpDisabledProblem,
    LoginDisabledProblem,
    LoginFailedProblem,
    LoginProviderUnknownProblem,
    LoginThrottledProblem,
    MachineCredentialForbiddenProblem,
    PermissionRequiredProblem,
    RunnerCredentialForbiddenProblem,
    SsoRefusedProblem,
)
from winter_fleet.wire.cadence import RevisionConflictProblem
from winter_fleet.wire.chunk import (
    ChunkIngestConflict,
    ChunkNotFoundProblem,
    ChunkNotPausableProblem,
    DependencyWouldCloseCycleView,
    DependentNotEditableView,
    FindingNotInChunkProblem,
    NoAnsweredProposalProblem,
    NoCurrentNodeProblem,
    NoRunContextProblem,
    NoStandingDependencyView,
    PrerequisiteIsEphemeralView,
)
from winter_fleet.wire.config import (
    ApplyVerbNeeded,
    ApplyVerbsNeededProblem,
    ConfigApplyConflictProblem,
    ConfigDocumentError,
    ConfigDocumentInvalidProblem,
    ConfigMediaTypeUnsupportedProblem,
)
from winter_fleet.wire.decision import DecisionResolutionConflict
from winter_fleet.wire.egress import EgressBackfillCount, EgressBackfillFailure
from winter_fleet.wire.graph import GraphValidationReport
from winter_fleet.wire.host import HostNameTakenProblem, HostRetiredProblem
from winter_fleet.wire.invariants import INVARIANTS_IN_PROGRESS, InvariantsInProgressProblem
from winter_fleet.wire.problem import HubStoreUnavailableProblem
from winter_fleet.wire.project import (
    ProjectRef,
    ProjectRequiredBody,
    ProjectRequiredProblem,
    UnknownProjectDetail,
    UnknownProjectProblem,
)
from winter_fleet.wire.question import QuestionAlreadyAnsweredProblem, QuestionNotFoundProblem
from winter_fleet.wire.release import RELEASE_REFUSAL, ReleaseProblem
from winter_fleet.wire.route import (
    CLAIM_CONFLICT,
    CLAIM_DEPENDENCY,
    CLAIM_INCOMPATIBLE,
    CLAIM_NOT_READY,
    CLAIM_PAUSED,
    CLAIM_RUNNER_RETIRED,
    CLAIM_RUNNER_UNREGISTERED,
    CLAIM_RUNNER_VERSION_REFUSED,
    CLAIM_TERMINAL,
    MALFORMED_CURSOR,
    ROUTE_NOT_FOUND,
    ROUTE_NOT_HELD,
    ROUTE_TERMINAL,
    ClaimRunnerRetiredProblem,
    ClaimRunnerUnregisteredProblem,
    ClaimRunnerVersionRefusedProblem,
    MalformedCursorProblem,
    PinnedGraphMissingProblem,
    RouteClaimConflictProblem,
    RouteClaimDependencyProblem,
    RouteClaimIncompatibleProblem,
    RouteClaimNotReadyProblem,
    RouteClaimPausedProblem,
    RouteClaimTerminalProblem,
    RouteNotFoundProblem,
    RouteNotHeldProblem,
    RouteTerminalProblem,
)
from winter_fleet.wire.runner import (
    DUPLICATE_CAPABILITY_HARNESS,
    RUNNER_IDENTITY,
    RUNNER_VERSION,
    DuplicateCapabilityHarnessProblem,
    RunnerAlreadyHostedProblem,
    RunnerHoldsRoutesProblem,
    RunnerIdentityProblem,
    RunnerLifecycleConflictProblem,
    RunnerNotFoundProblem,
    RunnerNotRegisteredProblem,
    RunnerOwnershipProblem,
    RunnerRetiredProblem,
    RunnerRetireInterruptedProblem,
    RunnerVersionProblem,
    UnknownServedProjectProblem,
)
from winter_fleet.wire.secret import SecretAlreadyExistsProblem, SecretNotFoundProblem
from winter_fleet.wire.sign_in import SIGN_IN_ENDED, SignInEndedProblem
from winter_fleet.wire.system_artifact import SystemArtifactNotFoundProblem
from winter_fleet.wire.tenant import (
    NO_SUCH_TENANT,
    TenantCredentialMismatchProblem,
    TenantNotFoundProblem,
    TenantRequiredProblem,
)
from winter_fleet.wire.traces import TraceReplayFailure
from winter_fleet.wire.transcript_segment import LeaseOwnershipProblem


def unknown_query_project_problem(value: str, *, instance: str) -> UnknownProjectProblem:
    return UnknownProjectProblem(
        type=project_wire.UNKNOWN_PROJECT,
        title="Unknown project",
        detail=f"unknown project {value!r}",
        errors=[
            UnknownProjectDetail(loc=["query", "project"], msg=f"unknown project {value!r}", type="unknown_project")
        ],
        instance=instance,
        status=422,
    )


def hub_store_unavailable_problem(*, instance: str) -> HubStoreUnavailableProblem:
    return HubStoreUnavailableProblem(
        type=problem_types.HUB_STORE_UNAVAILABLE,
        title="Hub store unavailable",
        detail="hub store not wired — start via `winter-fleet hub host`",
        instance=instance,
        status=503,
    )


def runner_credential_forbidden_problem(runner_id: str, *, instance: str) -> RunnerCredentialForbiddenProblem:
    return RunnerCredentialForbiddenProblem(
        type=auth_wire.RUNNER_CREDENTIAL_FORBIDDEN,
        title="Runner credential forbidden",
        detail=f"runner token for {runner_id!r} is not valid on an operator verb",
        instance=instance,
        status=403,
    )


def idp_disabled_problem(*, instance: str) -> IdpDisabledProblem:
    return IdpDisabledProblem(
        type=auth_wire.IDP_DISABLED,
        title="IdP disabled",
        detail="the IdP surface is not enabled",
        instance=instance,
        status=404,
    )


def federation_response_mode_problem(response_mode: str, *, instance: str) -> FederationResponseModeProblem:
    return FederationResponseModeProblem(
        type=auth_wire.FEDERATION_RESPONSE_MODE,
        title="Unsupported response mode",
        detail=f"unknown response_mode {response_mode!r}",
        instance=instance,
        status=400,
    )


def federation_client_refused_problem(*, instance: str) -> FederationClientRefusedProblem:
    return FederationClientRefusedProblem(
        type=auth_wire.FEDERATION_CLIENT_REFUSED,
        title="Federation client refused",
        detail="unknown client or unregistered redirect_uri",
        instance=instance,
        status=400,
    )


def federation_no_provider_problem(*, instance: str) -> FederationNoProviderProblem:
    return FederationNoProviderProblem(
        type=auth_wire.FEDERATION_NO_PROVIDER,
        title="No authentication provider",
        detail="no hub session, and no configured providers to authenticate against",
        instance=instance,
        status=501,
    )


def cli_redirect_refused_problem(*, instance: str) -> CliRedirectRefusedProblem:
    return CliRedirectRefusedProblem(
        type=auth_wire.CLI_REDIRECT_REFUSED,
        title="CLI redirect refused",
        detail="client=cli's redirect_uri must be the registered ephemeral loopback form",
        instance=instance,
        status=400,
    )


def cli_pkce_required_problem(*, instance: str) -> CliPkceRequiredProblem:
    return CliPkceRequiredProblem(
        type=auth_wire.CLI_PKCE_REQUIRED,
        title="CLI PKCE required",
        detail="client=cli requires a PKCE code_challenge (S256) — PKCE is mandatory for this public client",
        instance=instance,
        status=400,
    )


def cli_token_refused_problem(*, instance: str) -> CliTokenRefusedProblem:
    return CliTokenRefusedProblem(
        type=auth_wire.CLI_TOKEN_REFUSED,
        title="CLI token refused",
        detail="invalid or expired code, PKCE verifier, or redirect_uri",
        instance=instance,
        status=400,
    )


def login_disabled_problem(*, instance: str) -> LoginDisabledProblem:
    return LoginDisabledProblem(
        type=auth_wire.LOGIN_DISABLED,
        title="Login disabled",
        detail="login is not enabled",
        instance=instance,
        status=404,
    )


def login_provider_unknown_problem(name: str, *, instance: str) -> LoginProviderUnknownProblem:
    return LoginProviderUnknownProblem(
        type=auth_wire.LOGIN_PROVIDER_UNKNOWN,
        title="Unknown login provider",
        detail=f"unknown provider {name!r}",
        instance=instance,
        status=404,
    )


def login_throttled_problem(*, instance: str) -> LoginThrottledProblem:
    return LoginThrottledProblem(
        type=auth_wire.LOGIN_THROTTLED,
        title="Login throttled",
        detail="too many login attempts — try again shortly",
        instance=instance,
        status=429,
    )


def login_failed_problem(*, instance: str) -> LoginFailedProblem:
    return LoginFailedProblem(
        type=auth_wire.LOGIN_FAILED,
        title="Login failed",
        detail="login_failed",
        instance=instance,
        status=400,
    )


def sso_refused_problem(*, instance: str) -> SsoRefusedProblem:
    return SsoRefusedProblem(
        type=auth_wire.SSO_REFUSED,
        title="SSO refused",
        detail="sso_refused",
        instance=instance,
        status=400,
    )


def tenant_required_problem(*, instance: str) -> TenantRequiredProblem:
    return TenantRequiredProblem(
        type=tenant_wire.TENANT_REQUIRED,
        title="Tenant required",
        instance=instance,
        status=409,
        detail=f"name the tenant to act in with {TENANT_HEADER}",
    )


def tenant_headers_disagree_problem(*, instance: str) -> TenantRequiredProblem:
    return TenantRequiredProblem(
        type=tenant_wire.TENANT_REQUIRED,
        title="Tenant required",
        instance=instance,
        status=409,
        detail=f"{TENANT_HEADER} and {DEPRECATED_TENANT_HEADER} name different tenants; send one of them",
    )


def tenant_not_found_problem(*, instance: str) -> TenantNotFoundProblem:
    return TenantNotFoundProblem(
        type=tenant_wire.TENANT_NOT_FOUND,
        title="Tenant not found",
        detail=NO_SUCH_TENANT,
        instance=instance,
        status=404,
    )


def tenant_credential_mismatch_problem(*, instance: str) -> TenantCredentialMismatchProblem:
    return TenantCredentialMismatchProblem(
        type=tenant_wire.TENANT_CREDENTIAL_MISMATCH,
        title="Tenant credential mismatch",
        detail=f"{TENANT_HEADER} names a tenant other than the presented credential's",
        instance=instance,
        status=400,
    )


def authentication_required_problem(*, instance: str, detail: str) -> AuthenticationRequiredProblem:
    """The caller supplies the applicable existing missing-session or missing-header detail."""
    return AuthenticationRequiredProblem(
        type=auth_wire.AUTHENTICATION_REQUIRED,
        title="Authentication required",
        detail=detail,
        instance=instance,
        status=401,
    )


def authentication_revoked_problem(*, instance: str) -> AuthenticationRevokedProblem:
    return AuthenticationRevokedProblem(
        type=auth_wire.AUTHENTICATION_REVOKED,
        title="Authentication revoked",
        detail="bearer token has been revoked",
        instance=instance,
        status=401,
    )


def authentication_unresolved_problem(*, instance: str, detail: str) -> AuthenticationUnresolvedProblem:
    """Detail is chosen by the edge for a runner or host, never from a credential."""
    return AuthenticationUnresolvedProblem(
        type=auth_wire.AUTHENTICATION_UNRESOLVED,
        title="Authentication unresolved",
        detail=detail,
        instance=instance,
        status=401,
    )


#: The area a hub-level permission's refusal names.
HUB_AREA = "hub"


def permission_required_problem(permission: Permission, area: str, *, instance: str) -> PermissionRequiredProblem:
    """The refusal of a caller lacking ``permission`` in ``area`` — ``tenant``, ``project``, a project's slug, or
    ``hub``."""
    return PermissionRequiredProblem(
        type=auth_wire.PERMISSION_REQUIRED,
        title="Permission required",
        detail=f"needs {permission} in {area}",
        verb=str(permission),
        area=area,
        instance=instance,
        status=403,
    )


def machine_credential_forbidden_problem(*, instance: str) -> MachineCredentialForbiddenProblem:
    return MachineCredentialForbiddenProblem(
        type=auth_wire.MACHINE_CREDENTIAL_FORBIDDEN,
        title="Machine credential forbidden",
        detail="a machine credential is not valid here",
        instance=instance,
        status=403,
    )


def runner_ownership_problem(*, caller_id: str, runner_id: str, instance: str) -> RunnerOwnershipProblem:
    return RunnerOwnershipProblem(
        type=runner_wire.RUNNER_OWNERSHIP,
        title="Runner ownership refused",
        detail=f"token belongs to runner {caller_id!r}, not {runner_id!r}",
        instance=instance,
        status=403,
    )


def pinned_graph_missing_problem(*, instance: str) -> PinnedGraphMissingProblem:
    return PinnedGraphMissingProblem(
        type=route_wire.PINNED_GRAPH_MISSING,
        title="Pinned graph missing",
        detail="chunk's pinned graph is missing",
        instance=instance,
        status=500,
    )


def chunk_not_found_problem(chunk_id: str, *, instance: str) -> ChunkNotFoundProblem:
    return ChunkNotFoundProblem(
        type=chunk_wire.CHUNK_NOT_FOUND,
        title="Chunk not found",
        detail=f"unknown chunk {chunk_id}",
        instance=instance,
        status=404,
    )


def chunk_disappeared_problem(exc: ChunkNotFound, *, instance: str) -> ChunkNotFoundProblem:
    """The pause delegate's under-lock miss has the same detail as its initial lookup."""
    return chunk_not_found_problem(exc.chunk_id, instance=instance)


def chunk_not_pausable_problem(exc: ChunkNotPausable, *, instance: str) -> ChunkNotPausableProblem:
    return ChunkNotPausableProblem(
        type=chunk_wire.CHUNK_NOT_PAUSABLE,
        title="Chunk not pausable",
        detail=str(exc),
        instance=instance,
        status=409,
    )


def no_run_context_problem(chunk_id: str, *, instance: str) -> NoRunContextProblem:
    return NoRunContextProblem(
        type=chunk_wire.NO_RUN_CONTEXT,
        title="No run context",
        detail=f"chunk {chunk_id} carries no run context — not a routine run",
        instance=instance,
        status=404,
    )


def no_answered_proposal_problem(chunk_id: str, *, instance: str) -> NoAnsweredProposalProblem:
    return NoAnsweredProposalProblem(
        type=chunk_wire.NO_ANSWERED_PROPOSAL,
        title="No answered proposal",
        detail=f"chunk {chunk_id} answers no accepted, minted garden proposal",
        instance=instance,
        status=404,
    )


def finding_not_in_chunk_problem(chunk_id: str, finding_id: str, *, instance: str) -> FindingNotInChunkProblem:
    return FindingNotInChunkProblem(
        type=chunk_wire.FINDING_NOT_IN_CHUNK,
        title="Finding not in chunk",
        detail=f"finding {finding_id} is not among the findings chunk {chunk_id} answers",
        instance=instance,
        status=404,
    )


def question_not_found_problem(question_id: str, *, instance: str) -> QuestionNotFoundProblem:
    return QuestionNotFoundProblem(
        type=question_wire.QUESTION_NOT_FOUND,
        title="Question not found",
        detail=f"unknown question {question_id}",
        instance=instance,
        status=404,
    )


def runner_not_found_problem(runner_id: str, *, instance: str) -> RunnerNotFoundProblem:
    return RunnerNotFoundProblem(
        type=runner_wire.RUNNER_NOT_FOUND,
        title="Runner not found",
        detail=f"unknown runner {runner_id}",
        instance=instance,
        status=404,
    )


def runner_not_registered_problem(exc: RunnerNeverConnected, *, instance: str) -> RunnerNotRegisteredProblem:
    return RunnerNotRegisteredProblem(
        type=runner_wire.RUNNER_NOT_REGISTERED,
        title="Runner not registered",
        detail=str(exc),
        instance=instance,
        status=409,
    )


def system_artifact_not_found_problem(name: str, *, instance: str) -> SystemArtifactNotFoundProblem:
    return SystemArtifactNotFoundProblem(
        type=system_artifact_wire.SYSTEM_ARTIFACT_NOT_FOUND,
        title="System artifact not found",
        detail=f"no system artifact {name!r}",
        instance=instance,
        status=404,
    )


def check_plan_not_held_problem(*, instance: str) -> RouteNotHeldProblem:
    return RouteNotHeldProblem(
        type=ROUTE_NOT_HELD,
        title="Route not held",
        detail="A live route token is required.",
        instance=instance,
        status=403,
    )


def stale_check_attempt_problem(*, instance: str) -> chunk_wire.StaleCheckAttemptProblem:
    return chunk_wire.StaleCheckAttemptProblem(
        type=chunk_wire.STALE_CHECK_ATTEMPT,
        title="Stale check attempt",
        detail="This shell attempt is not current.",
        instance=instance,
        status=409,
    )


def unreadable_check_config_problem(*, instance: str) -> chunk_wire.UnreadableCheckConfigProblem:
    return chunk_wire.UnreadableCheckConfigProblem(
        type=chunk_wire.UNREADABLE_CHECK_CONFIG,
        title="Check configuration unavailable",
        detail="Could not resolve all required check definitions and targets.",
        instance=instance,
        status=500,
    )


def no_current_node_problem(exc: NoCurrentNode, *, instance: str) -> NoCurrentNodeProblem:
    return NoCurrentNodeProblem(
        type=chunk_wire.NO_CURRENT_NODE, title="No current node", detail=str(exc), instance=instance, status=409
    )


def lease_ownership_problem(exc: LeaseSegmentsNotOwned, *, instance: str) -> LeaseOwnershipProblem:
    return LeaseOwnershipProblem(
        type=transcript_segment_wire.LEASE_OWNERSHIP,
        title="Lease ownership refused",
        detail=str(exc),
        instance=instance,
        status=403,
    )


def project_required_problem(exc: ProjectRequired, *, instance: str) -> ProjectRequiredProblem:
    return project_choice_problem(
        ProjectRequiredBody(
            message=str(exc),
            projects=[ProjectRef(project_id=p.project_id, slug=p.slug, name=p.name) for p in exc.projects],
        ),
        instance=instance,
    )


def project_choice_problem(detail: ProjectRequiredBody, *, instance: str) -> ProjectRequiredProblem:
    """The ``project_required`` refusal carrying ``detail``, the projects a caller chooses among."""
    return ProjectRequiredProblem(
        type=project_wire.PROJECT_REQUIRED,
        title="Project required",
        instance=instance,
        status=422,
        detail=detail.message,
        projects=detail.projects,
    )


def unknown_served_project_problem(exc: UnknownServedProject, *, instance: str) -> UnknownServedProjectProblem:
    return UnknownServedProjectProblem(
        type=runner_wire.UNKNOWN_SERVED_PROJECT,
        title="Unknown served project",
        detail=str(exc),
        instance=instance,
        status=422,
    )


def runner_retired_problem(exc: RunnerRetired, *, instance: str, status_code: int = 403) -> RunnerRetiredProblem:
    return RunnerRetiredProblem(
        type=runner_wire.RUNNER_RETIRED,
        title="Runner retired",
        detail=str(exc),
        instance=instance,
        status=status_code,
    )


def host_retired_problem(exc: HostRetired, *, instance: str, status_code: int = 403) -> HostRetiredProblem:
    return HostRetiredProblem(
        type=host_wire.HOST_RETIRED, title="Host retired", detail=str(exc), instance=instance, status=status_code
    )


def sign_in_ended_problem(exc: SignInEnded, *, instance: str) -> SignInEndedProblem:
    return SignInEndedProblem(type=SIGN_IN_ENDED, title="Sign-in ended", detail=str(exc), instance=instance, status=403)


def host_name_taken_problem(exc: HostNameTaken, *, instance: str) -> HostNameTakenProblem:
    return HostNameTakenProblem(
        type=host_wire.HOST_NAME_TAKEN, title="Host name taken", detail=str(exc), instance=instance, status=409
    )


def runner_already_hosted_problem(exc: RunnerAlreadyHosted, *, instance: str) -> RunnerAlreadyHostedProblem:
    return RunnerAlreadyHostedProblem(
        type=runner_wire.RUNNER_ALREADY_HOSTED,
        title="Runner already hosted",
        detail=str(exc),
        instance=instance,
        status=409,
    )


def runner_lifecycle_conflict_problem(exc: RunnerLifecycleConflict, *, instance: str) -> RunnerLifecycleConflictProblem:
    return RunnerLifecycleConflictProblem(
        type=runner_wire.RUNNER_LIFECYCLE_CONFLICT,
        title="Runner lifecycle conflict",
        detail=str(exc),
        instance=instance,
        status=409,
    )


def runner_holds_routes_problem(exc: RunnerHoldsRoutes, *, instance: str) -> RunnerHoldsRoutesProblem:
    return RunnerHoldsRoutesProblem(
        type=runner_wire.RUNNER_HOLDS_ROUTES,
        title="Runner holds routes",
        detail=str(exc),
        instance=instance,
        status=409,
    )


def runner_retire_interrupted_problem(exc: RetireInterrupted, *, instance: str) -> RunnerRetireInterruptedProblem:
    return RunnerRetireInterruptedProblem(
        type=runner_wire.RUNNER_RETIRE_INTERRUPTED,
        title="Runner retirement interrupted",
        detail=str(exc),
        instance=instance,
        status=409,
    )


def claim_conflict_problem(exc: ClaimConflict, *, chunk_id: str, instance: str) -> RouteClaimConflictProblem:
    """Map a lost claim race without exposing the exception message."""
    return RouteClaimConflictProblem(
        type=CLAIM_CONFLICT,
        title="Claim conflict",
        detail="chunk already claimed",
        instance=instance,
        status=409,
    )


def claim_terminal_problem(exc: ClaimDeniedTerminal, *, instance: str) -> RouteClaimTerminalProblem:
    """Name the chunk status separately from the HTTP status."""
    return RouteClaimTerminalProblem(
        type=CLAIM_TERMINAL,
        title="Claim denied: terminal chunk",
        detail="chunk is terminal",
        instance=instance,
        chunk_status=exc.status,
        status=409,
    )


def claim_not_ready_problem(exc: ClaimDeniedNotReady, *, instance: str) -> RouteClaimNotReadyProblem:
    return RouteClaimNotReadyProblem(
        type=CLAIM_NOT_READY,
        title="Claim denied: chunk not ready",
        detail=str(exc),
        instance=instance,
        chunk_status=exc.status,
        status=409,
    )


def claim_dependency_problem(exc: ClaimDeniedDependency, *, instance: str) -> RouteClaimDependencyProblem:
    """Map an unmet prerequisite."""
    return RouteClaimDependencyProblem(
        type=CLAIM_DEPENDENCY,
        title="Claim denied: unmet prerequisite",
        detail="chunk depends on an unmet prerequisite",
        instance=instance,
        status=409,
    )


def claim_incompatible_problem(
    exc: ClaimDeniedIncompatible, *, instance: str, project_name: str | None = None
) -> RouteClaimIncompatibleProblem:
    """The edge resolves the project slug; its absence retains the route's id fallback."""
    if exc.reason is ClaimDenialReason.PROJECT and exc.project_id is not None:
        reason = ClaimDenialReason.PROJECT
        detail = (
            f"runner does not serve the chunk's project {project_name if project_name is not None else exc.project_id}"
        )
    elif exc.reason is ClaimDenialReason.BINDING and exc.project_id is not None:
        reason = ClaimDenialReason.BINDING
        shown = project_name if project_name is not None else exc.project_id
        detail = f"runner is not admitted to the chunk's project {shown} through the claimed workspace"
    elif exc.reason is ClaimDenialReason.TARGETS:
        reason = ClaimDenialReason.TARGETS
        detail = "runner prepared its environments at repository targets that are not the chunk's"
    elif exc.reason is ClaimDenialReason.ENVIRONMENT:
        reason = ClaimDenialReason.ENVIRONMENT
        detail = "runner cannot satisfy the chunk's environment demand"
    else:
        reason = ClaimDenialReason.CAPABILITY
        detail = "runner capabilities no longer satisfy the chunk's reachable lineage"
    return RouteClaimIncompatibleProblem(
        type=CLAIM_INCOMPATIBLE,
        title="Claim denied: incompatible runner",
        detail=detail,
        instance=instance,
        status=409,
        reason=reason,
    )


def claim_paused_problem(exc: ClaimDeniedPaused, *, chunk_id: str, instance: str) -> RouteClaimPausedProblem:
    return RouteClaimPausedProblem(
        type=CLAIM_PAUSED,
        title="Claim denied: paused runner",
        detail="runner is paused at the hub",
        instance=instance,
        status=403,
    )


def claim_runner_retired_problem(exc: RunnerRetired, *, chunk_id: str, instance: str) -> ClaimRunnerRetiredProblem:
    return ClaimRunnerRetiredProblem(
        type=CLAIM_RUNNER_RETIRED,
        title="Claim denied: retired runner",
        detail=str(exc),
        instance=instance,
        status=403,
    )


def claim_runner_unregistered_problem(
    exc: ClaimDeniedUnregistered, *, chunk_id: str, instance: str
) -> ClaimRunnerUnregisteredProblem:
    return ClaimRunnerUnregisteredProblem(
        type=CLAIM_RUNNER_UNREGISTERED,
        title="Claim denied: unregistered runner",
        detail=str(exc),
        instance=instance,
        status=403,
    )


def claim_runner_version_problem(
    exc: ClaimDeniedVersionRefused, *, chunk_id: str, instance: str
) -> ClaimRunnerVersionRefusedProblem:
    return ClaimRunnerVersionRefusedProblem(
        type=CLAIM_RUNNER_VERSION_REFUSED,
        title="Claim denied: runner version refused",
        detail=str(exc),
        instance=instance,
        status=403,
    )


def rekey_not_holder_problem(
    exc: RekeyDeniedNotHolder, *, caller_id: str, instance: str
) -> RouteNotFoundProblem | RouteNotHeldProblem:
    """Preserve the route's pre-check response, including its ownership mismatch detail."""
    if exc.holder is None:
        return RouteNotFoundProblem(
            type=ROUTE_NOT_FOUND, title="Route not found", detail=str(exc), instance=instance, status=404
        )
    detail = str(exc) if exc.holder == caller_id else f"token belongs to runner {caller_id!r}, not {exc.holder!r}"
    return RouteNotHeldProblem(
        type=ROUTE_NOT_HELD, title="Route not held", detail=detail, instance=instance, status=403
    )


def rekey_terminal_problem(exc: RekeyDeniedTerminal, *, instance: str) -> RouteTerminalProblem:
    return RouteTerminalProblem(
        type=ROUTE_TERMINAL, title="Route terminal", detail=str(exc), instance=instance, status=409
    )


def release_not_holder_problem(exc: ReleaseRefused, *, instance: str) -> RouteNotHeldProblem:
    """Use only for the release service's NOT_HOLDER path."""
    return RouteNotHeldProblem(
        type=ROUTE_NOT_HELD, title="Route not held", detail=str(exc), instance=instance, status=403
    )


def release_problem(exc: ReleaseRefused, *, instance: str) -> ReleaseProblem | None:
    """Map only 409 release refusals; not-holder remains the distinct 403 path."""
    reason = {
        ReleaseRefusalKind.STALE_EPOCH: ReleaseRefusalReason.STALE,
        ReleaseRefusalKind.MOVED_ROUTE: ReleaseRefusalReason.STALE,
        ReleaseRefusalKind.CHANGED_BINDING: ReleaseRefusalReason.STALE,
        ReleaseRefusalKind.COMPLETE_BINDING: ReleaseRefusalReason.STALE,
        ReleaseRefusalKind.NOT_RUNNING: ReleaseRefusalReason.NOT_RUNNING,
    }.get(exc.kind)
    if reason is None:
        return None
    return ReleaseProblem(
        type=RELEASE_REFUSAL,
        title="Release refused",
        detail=str(exc),
        instance=instance,
        status=409,
        reason=reason,
    )


def runner_identity_problem(exc: RunnerTokenRefused, *, instance: str) -> RunnerIdentityProblem:
    return RunnerIdentityProblem(
        type=RUNNER_IDENTITY,
        title="Runner identity refused",
        detail="runner identity refused",
        instance=instance,
        status=401,
        reason=exc.reason,
        runner_id=exc.runner_id,
    )


def runner_version_problem(exc: RunnerVersionRefused, *, instance: str) -> RunnerVersionProblem:
    return RunnerVersionProblem(
        type=RUNNER_VERSION,
        title="Runner version refused",
        detail=exc.refusal.detail,
        instance=instance,
        status=409,
        reason=exc.refusal.reason,
        runner_version=exc.judgement.reported_version,
        hub_version=exc.judgement.hub_version,
        floor=exc.judgement.floor,
    )


def duplicate_capability_harness_problem(
    exc: DuplicateCapabilityHarness, *, instance: str
) -> DuplicateCapabilityHarnessProblem:
    return DuplicateCapabilityHarnessProblem(
        type=DUPLICATE_CAPABILITY_HARNESS,
        title="Duplicate capability harness",
        detail=str(exc),
        instance=instance,
        status=422,
        field=exc.field,
        harness_id=exc.harness_id,
    )


def malformed_cursor_problem(exc: MalformedCursor, *, instance: str) -> MalformedCursorProblem:
    """Never echo the untrusted cursor in the response."""
    return MalformedCursorProblem(
        type=MALFORMED_CURSOR, title="Malformed cursor", detail="malformed cursor", instance=instance, status=422
    )


def invariants_in_progress_problem(*, instance: str) -> InvariantsInProgressProblem:
    return InvariantsInProgressProblem(
        type=INVARIANTS_IN_PROGRESS,
        title="Invariant check in progress",
        detail="another invariant check is running — try again when it finishes",
        instance=instance,
        status=409,
    )


def secret_already_exists_problem(detail: str, *, instance: str) -> SecretAlreadyExistsProblem:
    return SecretAlreadyExistsProblem(
        type=secret_wire.SECRET_ALREADY_EXISTS,
        title="Secret already exists",
        detail=detail,
        instance=instance,
        status=409,
    )


def secret_not_found_problem(name: str, *, instance: str) -> SecretNotFoundProblem:
    return SecretNotFoundProblem(
        type=secret_wire.SECRET_NOT_FOUND,
        title="Secret not found",
        detail=f"unknown secret {name}",
        instance=instance,
        status=404,
    )


def decision_already_resolved_problem(
    decision_id: str, already_resolved_by: str, resolved_choice: str, resolved_at: str, *, instance: str
) -> DecisionResolutionConflict:
    return DecisionResolutionConflict(
        type=decision_wire.DECISION_ALREADY_RESOLVED,
        title="Decision already resolved",
        instance=instance,
        status=409,
        decision_id=decision_id,
        already_resolved_by=already_resolved_by,
        resolved_choice=resolved_choice,
        resolved_at=resolved_at,
    )


def question_already_answered_problem(
    question_id: str, answer: str, answered_by: str, answered_at: str, *, instance: str
) -> QuestionAlreadyAnsweredProblem:
    """The winning answer, for the loser of a first-write-wins race."""
    return QuestionAlreadyAnsweredProblem(
        type=question_wire.QUESTION_ALREADY_ANSWERED,
        title="Question already answered",
        detail="question already answered",
        instance=instance,
        status=409,
        won=False,
        question_id=question_id,
        answer=answer,
        answered_by=answered_by,
        answered_at=answered_at,
    )


def egress_backfill_failed_problem(
    cause: str, datasets: list[EgressBackfillCount], *, instance: str
) -> EgressBackfillFailure:
    """Fixed text, never the writer's own error; ``datasets`` counts what was committed before it stopped."""
    return EgressBackfillFailure(
        type=egress_wire.EGRESS_BACKFILL_FAILED,
        title="Egress backfill failed",
        detail="the egress writer did not accept a batch; the backfill stopped",
        instance=instance,
        status=502,
        cause=cause,
        datasets=datasets,
    )


def trace_replay_failed_problem(
    steps: int, spans: int, batches: int, chunks: int, *, instance: str
) -> TraceReplayFailure:
    """Fixed text, never the exporter's own error; the counts are what it accepted before it stopped."""
    return TraceReplayFailure(
        type=traces_wire.TRACE_REPLAY_FAILED,
        title="Trace replay failed",
        detail="the trace exporter did not accept a batch; the replay stopped",
        instance=instance,
        status=502,
        steps=steps,
        spans=spans,
        batches=batches,
        chunks=chunks,
    )


def revision_conflict_problem(detail: str, *, instance: str) -> RevisionConflictProblem:
    return RevisionConflictProblem(
        type=cadence_wire.REVISION_CONFLICT, title="Revision conflict", detail=detail, instance=instance, status=409
    )


def pointer_already_held_problem(
    existing_chunk_id: str, source: str, ref: str, slug: str | None, label: str | None, *, instance: str
) -> ChunkIngestConflict:
    return ChunkIngestConflict(
        type=chunk_wire.POINTER_ALREADY_HELD,
        title="Pointer already held",
        detail="pointer already held by a live chunk",
        instance=instance,
        status=409,
        existing_chunk_id=existing_chunk_id,
        source=source,
        ref=ref,
        slug=slug,
        label=label,
    )


def dependent_not_editable_problem(
    chunk_id: str, chunk_status: ChunkStatus, *, instance: str
) -> DependentNotEditableView:
    """Name the chunk's status separately from the HTTP status."""
    return DependentNotEditableView(
        type=chunk_wire.DEPENDENT_NOT_EDITABLE,
        title="Dependent not editable",
        detail="dependent chunk is not editable at this status",
        instance=instance,
        chunk_id=chunk_id,
        status=409,
        chunk_status=chunk_status,
    )


def dependency_would_close_cycle_problem(
    dependent_chunk_id: str, prerequisite_chunk_id: str, *, instance: str
) -> DependencyWouldCloseCycleView:
    return DependencyWouldCloseCycleView(
        type=chunk_wire.DEPENDENCY_WOULD_CLOSE_CYCLE,
        title="Dependency would close a cycle",
        detail="declaring this edge would close a cycle in the standing dependency graph",
        instance=instance,
        status=409,
        dependent_chunk_id=dependent_chunk_id,
        prerequisite_chunk_id=prerequisite_chunk_id,
    )


def prerequisite_ephemeral_problem(chunk_id: str, *, instance: str) -> PrerequisiteIsEphemeralView:
    return PrerequisiteIsEphemeralView(
        type=chunk_wire.PREREQUISITE_EPHEMERAL,
        title="Prerequisite is ephemeral",
        detail="prerequisite chunk is ephemeral and cannot be named as a prerequisite",
        instance=instance,
        status=409,
        chunk_id=chunk_id,
    )


def no_standing_dependency_problem(
    dependent_chunk_id: str, prerequisite_chunk_id: str, *, instance: str
) -> NoStandingDependencyView:
    return NoStandingDependencyView(
        type=chunk_wire.NO_STANDING_DEPENDENCY,
        title="No standing dependency",
        detail="no standing dependency to release",
        instance=instance,
        status=409,
        dependent_chunk_id=dependent_chunk_id,
        prerequisite_chunk_id=prerequisite_chunk_id,
    )


def config_apply_conflict_problem(detail: str, *, instance: str) -> ConfigApplyConflictProblem:
    return ConfigApplyConflictProblem(
        type=config_wire.CONFIG_APPLY_CONFLICT,
        title="Configuration conflict",
        detail=detail,
        instance=instance,
        status=409,
    )


def apply_verbs_needed_problem(needed: Sequence[ApplyVerbNeeded], *, instance: str) -> ApplyVerbsNeededProblem:
    """The refusal of a document some of whose changes need a verb the applier lacks."""
    asked = dict.fromkeys(f"{one.verb} in {one.area}" for one in needed)
    return ApplyVerbsNeededProblem(
        type=config_wire.APPLY_VERBS_NEEDED,
        title="Verbs needed",
        detail=f"needs {', '.join(asked)}",
        needed=list(needed),
        instance=instance,
        status=403,
    )


def config_media_type_unsupported_problem(detail: str, *, instance: str) -> ConfigMediaTypeUnsupportedProblem:
    return ConfigMediaTypeUnsupportedProblem(
        type=config_wire.CONFIG_MEDIA_TYPE_UNSUPPORTED,
        title="Unsupported configuration media type",
        detail=detail,
        instance=instance,
        status=415,
    )


def config_document_invalid_problem(errors: list[dict[str, object]], *, instance: str) -> ConfigDocumentInvalidProblem:
    """Each error as located, every member it carries kept."""
    return ConfigDocumentInvalidProblem(
        type=config_wire.CONFIG_DOCUMENT_INVALID,
        title="Configuration document invalid",
        detail="configuration document invalid",
        errors=[ConfigDocumentError.model_validate(error) for error in errors],
        instance=instance,
        status=422,
    )


def graph_definition_invalid_problem(errors: list[str], warnings: list[str], *, instance: str) -> GraphValidationReport:
    return GraphValidationReport(
        type=graph_wire.GRAPH_DEFINITION_INVALID,
        title="Graph definition invalid",
        detail="graph definition invalid",
        instance=instance,
        status=422,
        ok=False,
        errors=errors,
        warnings=warnings,
    )

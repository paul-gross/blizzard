"""Problem serialization and typed hub refusal contracts."""

import ast
import importlib
import inspect
import json
import pkgutil
from collections.abc import Iterator
from types import ModuleType
from typing import Final, Literal, get_args, get_origin

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError

import winter_fleet.wire as wire
import winter_fleet.wire.problem_registry as registry
from winter_fleet.wire.auth import (
    CLI_PKCE_REQUIRED,
    CLI_REDIRECT_REFUSED,
    CLI_TOKEN_REFUSED,
    FEDERATION_CLIENT_REFUSED,
    FEDERATION_NO_PROVIDER,
    FEDERATION_RESPONSE_MODE,
    IDP_DISABLED,
    LOGIN_DISABLED,
    LOGIN_FAILED,
    LOGIN_PROVIDER_UNKNOWN,
    LOGIN_THROTTLED,
    RUNNER_CREDENTIAL_FORBIDDEN,
    SSO_REFUSED,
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
    RunnerCredentialForbiddenProblem,
    SsoRefusedProblem,
)
from winter_fleet.wire.chunk import CHUNK_NOT_FOUND, ChunkNotFoundProblem
from winter_fleet.wire.config import CONFIG_DOCUMENT_INVALID, CONFIG_FIELD_INVALID
from winter_fleet.wire.flags import FLAG_OFF
from winter_fleet.wire.floor import RUNNER_SPENDS_SUBSCRIPTION
from winter_fleet.wire.forge import FORGE_IN_USE, FORGE_ORIGIN_TAKEN, FORGE_REVISION_CONFLICT, FORGE_SLUG_TAKEN
from winter_fleet.wire.problem import (
    ProblemDetails,
)
from winter_fleet.wire.problem_registry import ALL_PROBLEM_TYPES
from winter_fleet.wire.project import (
    LANDING_ORDER_CONFLICT,
    PROJECT_REQUIRED,
    UNKNOWN_PROJECT,
    ProjectRef,
    ProjectRequiredProblem,
)
from winter_fleet.wire.route import (
    CLAIM_CONFLICT,
    CLAIM_TERMINAL,
    RouteClaimConflictProblem,
    RouteClaimDependencyProblem,
    RouteClaimIncompatibleProblem,
    RouteClaimTerminalProblem,
)
from winter_fleet.wire.runner import (
    RUNNER_IDENTITY,
    RUNNER_RETIRE_INTERRUPTED,
    RunnerIdentityProblem,
    RunnerRetireInterruptedProblem,
    RunnerVersionProblem,
)
from winter_fleet.wire.secret import SECRET_IN_USE
from winter_fleet.wire.tenant import (
    LAST_TENANT,
    TENANT_REQUIRED,
    TenantRequiredProblem,
)
from winter_fleet.wire.work_source import UNKNOWN_WORK_SOURCE


def _wire_modules() -> Iterator[ModuleType]:
    """Census the package independently of the registry integrator's imports."""
    for info in pkgutil.walk_packages(wire.__path__, wire.__name__ + "."):
        yield importlib.import_module(info.name)


def _local_problem_constants(module: ModuleType) -> dict[str, str]:
    tree = ast.parse(inspect.getsource(module))
    return {
        node.target.id: node.value.value
        for node in tree.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and _is_final(node.annotation)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
        and node.value.value.startswith("urn:blizzard:problem:")
    }


def _is_final(annotation: ast.expr) -> bool:
    if isinstance(annotation, ast.Subscript):
        annotation = annotation.value
    return (isinstance(annotation, ast.Name) and annotation.id == "Final") or (
        isinstance(annotation, ast.Attribute)
        and isinstance(annotation.value, ast.Name)
        and annotation.value.id == "typing"
        and annotation.attr == "Final"
    )


def test_problem_registry_has_unique_stable_uris() -> None:
    # Captured from the five contributions at the pre-colocation base.
    expected = {
        "ABSORBER_NOT_LIVE": "urn:blizzard:problem:absorber-not-live",
        "AUTHENTICATION_REQUIRED": "urn:blizzard:problem:authentication-required",
        "AUTHENTICATION_REVOKED": "urn:blizzard:problem:authentication-revoked",
        "AUTHENTICATION_UNRESOLVED": "urn:blizzard:problem:authentication-unresolved",
        "BLANK_EDIT_VALUE": "urn:blizzard:problem:blank-edit-value",
        "CADENCE_ADMISSION_REFUSED": "urn:blizzard:problem:cadence-admission-refused",
        "CADENCE_NOT_FOUND": "urn:blizzard:problem:cadence-not-found",
        "CADENCE_SLUG_TAKEN": "urn:blizzard:problem:cadence-slug-taken",
        "CHUNKS_IN_DIFFERENT_PROJECTS": "urn:blizzard:problem:chunks-in-different-projects",
        "CHUNK_ALREADY_MOVED": "urn:blizzard:problem:chunk-already-moved",
        "CHUNK_HAS_DEPENDENTS": "urn:blizzard:problem:chunk-has-dependents",
        "CHUNK_NOT_DELETABLE": "urn:blizzard:problem:chunk-not-deletable",
        "CHUNK_NOT_DEMOTABLE": "urn:blizzard:problem:chunk-not-demotable",
        "CHUNK_NOT_EDITABLE": "urn:blizzard:problem:chunk-not-editable",
        "CHUNK_NOT_ESCALATED": "urn:blizzard:problem:chunk-not-escalated",
        "CHECK_EXISTS": "urn:blizzard:problem:check-exists",
        "CHECK_NOT_FOUND": "urn:blizzard:problem:check-not-found",
        "INVALID_CHECK": "urn:blizzard:problem:invalid-check",
        "STALE_CHECKS": "urn:blizzard:problem:stale-checks",
        "STALE_CHECK_ATTEMPT": "urn:blizzard:problem:stale-check-attempt",
        "UNREADABLE_CHECK_CONFIG": "urn:blizzard:problem:unreadable-check-config",
        "CHUNK_NOT_FOUND": "urn:blizzard:problem:chunk-not-found",
        "CHUNK_NOT_GROUPABLE": "urn:blizzard:problem:chunk-not-groupable",
        "CHUNK_NOT_PAUSABLE": "urn:blizzard:problem:chunk-not-pausable",
        "CHUNK_NOT_PROMOTABLE": "urn:blizzard:problem:chunk-not-promotable",
        "CHUNK_NOT_REQUEUEABLE": "urn:blizzard:problem:chunk-not-requeueable",
        "CHUNK_NOT_RESTARTABLE": "urn:blizzard:problem:chunk-not-restartable",
        "CHUNK_NOT_ROUTED": "urn:blizzard:problem:chunk-not-routed",
        "CHUNK_NOT_STOPPABLE": "urn:blizzard:problem:chunk-not-stoppable",
        "CHUNK_NOT_TAKEABLE": "urn:blizzard:problem:chunk-not-takeable",
        "CLAIM_CONFLICT": "urn:blizzard:problem:claim-conflict",
        "CLAIM_DEPENDENCY": "urn:blizzard:problem:claim-dependency",
        "CLAIM_INCOMPATIBLE": "urn:blizzard:problem:claim-incompatible",
        "CLAIM_NOT_READY": "urn:blizzard:problem:claim-not-ready",
        "CLAIM_PAUSED": "urn:blizzard:problem:claim-paused",
        "CLAIM_RUNNER_RETIRED": "urn:blizzard:problem:claim-runner-retired",
        "CLAIM_RUNNER_UNREGISTERED": "urn:blizzard:problem:claim-runner-unregistered",
        "CLAIM_RUNNER_VERSION_REFUSED": "urn:blizzard:problem:claim-runner-version-refused",
        "CLAIM_TERMINAL": "urn:blizzard:problem:claim-terminal",
        "APPLY_VERBS_NEEDED": "urn:blizzard:problem:apply-verbs-needed",
        "CLI_PKCE_REQUIRED": "urn:blizzard:problem:cli-pkce-required",
        "CLI_REDIRECT_REFUSED": "urn:blizzard:problem:cli-redirect-refused",
        "CLI_TOKEN_REFUSED": "urn:blizzard:problem:cli-token-refused",
        "CONFIG_APPLY_CONFLICT": "urn:blizzard:problem:config-apply-conflict",
        "CONFIG_DOCUMENT_INVALID": "urn:blizzard:problem:config-document-invalid",
        "CONFIG_FIELD_INVALID": "urn:blizzard:problem:config-field-invalid",
        "CONFIG_MEDIA_TYPE_UNSUPPORTED": "urn:blizzard:problem:config-media-type-unsupported",
        "CONFIG_SCHEMA_NOT_FOUND": "urn:blizzard:problem:config-schema-not-found",
        "CONTRADICTORY_PLACEMENT": "urn:blizzard:problem:contradictory-placement",
        "CREDENTIAL_AUTHORITY_TAKEN": "urn:blizzard:problem:credential-authority-taken",
        "CREDENTIAL_CAPABILITY_MISSING": "urn:blizzard:problem:credential-capability-missing",
        "CREDENTIAL_IN_USE": "urn:blizzard:problem:credential-in-use",
        "CREDENTIAL_NOT_USED_BY": "urn:blizzard:problem:credential-not-used-by",
        "CREDENTIAL_NOT_FOUND": "urn:blizzard:problem:credential-not-found",
        "CREDENTIAL_SLUG_TAKEN": "urn:blizzard:problem:credential-slug-taken",
        "CURRENT_NODE_NOT_ON_GRAPH": "urn:blizzard:problem:current-node-not-on-graph",
        "DECISION_ALREADY_RESOLVED": "urn:blizzard:problem:decision-already-resolved",
        "DECISION_CLOSED": "urn:blizzard:problem:decision-closed",
        "DECISION_NOT_FOUND": "urn:blizzard:problem:decision-not-found",
        "DEFAULT_GRAPH_RETIRED": "urn:blizzard:problem:default-graph-retired",
        "DEPENDENCY_WOULD_CLOSE_CYCLE": "urn:blizzard:problem:dependency-would-close-cycle",
        "DEPENDENT_NOT_EDITABLE": "urn:blizzard:problem:dependent-not-editable",
        "DUPLICATE_CAPABILITY_HARNESS": "urn:blizzard:problem:duplicate-capability-harness",
        "DUPLICATE_FINDING": "urn:blizzard:problem:duplicate-finding",
        "DUPLICATE_REORDER_IDS": "urn:blizzard:problem:duplicate-reorder-ids",
        "EGRESS_BACKFILL_FAILED": "urn:blizzard:problem:egress-backfill-failed",
        "EGRESS_BACKFILL_UNAVAILABLE": "urn:blizzard:problem:egress-backfill-unavailable",
        "EGRESS_BACKFILL_WINDOW_REFUSED": "urn:blizzard:problem:egress-backfill-window-refused",
        "EGRESS_RESET_REFUSED": "urn:blizzard:problem:egress-reset-refused",
        "EGRESS_RESET_UNAVAILABLE": "urn:blizzard:problem:egress-reset-unavailable",
        "EQUAL_PLACEMENT_BOUNDS": "urn:blizzard:problem:equal-placement-bounds",
        "FEDERATION_CLIENT_REFUSED": "urn:blizzard:problem:federation-client-refused",
        "FEDERATION_NO_PROVIDER": "urn:blizzard:problem:federation-no-provider",
        "FEDERATION_RESPONSE_MODE": "urn:blizzard:problem:federation-response-mode",
        "FINDING_NOTE_REQUIRED": "urn:blizzard:problem:finding-note-required",
        "FINDING_NOT_FOUND": "urn:blizzard:problem:finding-not-found",
        "FINDING_NOT_IN_CHUNK": "urn:blizzard:problem:finding-not-in-chunk",
        "FINDING_SUPERSEDES_ITSELF": "urn:blizzard:problem:finding-supersedes-itself",
        "FINDING_TRANSITION_REFUSED": "urn:blizzard:problem:finding-transition-refused",
        "FINDING_WRITE_CONTENDED": "urn:blizzard:problem:finding-write-contended",
        "FLAG_OFF": "urn:blizzard:problem:flag-off",
        "FLOW_NOT_FOUND": "urn:blizzard:problem:flow-not-found",
        "FOLD_WOULD_CLOSE_CYCLE": "urn:blizzard:problem:fold-would-close-cycle",
        "FORGE_IN_USE": "urn:blizzard:problem:forge-in-use",
        "FORGE_NOT_FOUND": "urn:blizzard:problem:forge-not-found",
        "FORGE_ORIGIN_TAKEN": "urn:blizzard:problem:forge-origin-taken",
        "FORGE_REVISION_CONFLICT": "urn:blizzard:problem:forge-revision-conflict",
        "FORGE_SLUG_TAKEN": "urn:blizzard:problem:forge-slug-taken",
        "GARDEN_PROPOSAL_ALREADY_CLOSED": "urn:blizzard:problem:garden-proposal-already-closed",
        "GARDEN_PROPOSAL_INVALID": "urn:blizzard:problem:garden-proposal-invalid",
        "GARDEN_PROPOSAL_NOT_FOUND": "urn:blizzard:problem:garden-proposal-not-found",
        "GARDEN_WINDOW_INVALID": "urn:blizzard:problem:garden-window-invalid",
        "GRAPH_DEFINITION_INVALID": "urn:blizzard:problem:graph-definition-invalid",
        "GRAPH_NOT_FOUND": "urn:blizzard:problem:graph-not-found",
        "HOST_HOLDS_ROUTES": "urn:blizzard:problem:host-holds-routes",
        "HOST_LIFECYCLE_CONFLICT": "urn:blizzard:problem:host-lifecycle-conflict",
        "HOST_NAME_TAKEN": "urn:blizzard:problem:host-name-taken",
        "HOST_NOT_ENROLLED": "urn:blizzard:problem:host-not-enrolled",
        "HOST_NOT_FOUND": "urn:blizzard:problem:host-not-found",
        "HOST_RETIRED": "urn:blizzard:problem:host-retired",
        "HOST_RETIREMENT_INTERRUPTED": "urn:blizzard:problem:host-retirement-interrupted",
        "HOST_RETIREMENT_UNFINISHED": "urn:blizzard:problem:host-retirement-unfinished",
        "HUB_STORE_UNAVAILABLE": "urn:blizzard:problem:hub-store-unavailable",
        "IDP_DISABLED": "urn:blizzard:problem:idp-disabled",
        "INGEST_EMPTY": "urn:blizzard:problem:ingest-empty",
        "INGEST_ITEM_PROJECT_MISMATCH": "urn:blizzard:problem:ingest-item-project-mismatch",
        "INGEST_TOKEN_UNCLAIMED": "urn:blizzard:problem:ingest-token-unclaimed",
        "INVALID_HARNESSES": "urn:blizzard:problem:invalid-harnesses",
        "INVARIANTS_IN_PROGRESS": "urn:blizzard:problem:invariants-in-progress",
        "INVITATION_ALREADY_RESOLVED": "urn:blizzard:problem:invitation-already-resolved",
        "INVITATION_NOT_FOUND": "urn:blizzard:problem:invitation-not-found",
        "LANDING_ORDER_CONFLICT": "urn:blizzard:problem:landing-order-conflict",
        "LAST_ADMIN_KEPT": "urn:blizzard:problem:last-admin-kept",
        "LAST_HUB_ADMIN": "urn:blizzard:problem:last-hub-admin",
        "LAST_TENANT": "urn:blizzard:problem:last-tenant",
        "LEASE_OWNERSHIP": "urn:blizzard:problem:lease-ownership",
        "LIVE_WORKER_CONFLICT": "urn:blizzard:problem:live-worker-conflict",
        "LOGIN_DISABLED": "urn:blizzard:problem:login-disabled",
        "LOGIN_FAILED": "urn:blizzard:problem:login-failed",
        "LOGIN_PROVIDER_UNKNOWN": "urn:blizzard:problem:login-provider-unknown",
        "LOGIN_THROTTLED": "urn:blizzard:problem:login-throttled",
        "MACHINE_CREDENTIAL_FORBIDDEN": "urn:blizzard:problem:machine-credential-forbidden",
        "MALFORMED_CURSOR": "urn:blizzard:problem:malformed-cursor",
        "MARK_ICON_NOT_FOUND": "urn:blizzard:problem:mark-icon-not-found",
        "MEMBERSHIP_CHANGE_REFUSED": "urn:blizzard:problem:membership-change-refused",
        "MEMBER_NOT_FOUND": "urn:blizzard:problem:member-not-found",
        "MIGRATION_TARGET_IS_CURRENT_PIN": "urn:blizzard:problem:migration-target-is-current-pin",
        "NODE_STEP_NOT_FOUND": "urn:blizzard:problem:node-step-not-found",
        "NODE_NOT_ON_GRAPH": "urn:blizzard:problem:node-not-on-graph",
        "NOT_A_DECISION_CHOICE": "urn:blizzard:problem:not-a-decision-choice",
        "NOT_IN_LIST": "urn:blizzard:problem:not-in-list",
        "NO_ANSWERED_PROPOSAL": "urn:blizzard:problem:no-answered-proposal",
        "NO_CURRENT_NODE": "urn:blizzard:problem:no-current-node",
        "NO_RUN_CONTEXT": "urn:blizzard:problem:no-run-context",
        "NO_STANDING_DEPENDENCY": "urn:blizzard:problem:no-standing-dependency",
        "PERMISSION_REQUIRED": "urn:blizzard:problem:permission-required",
        "PINNED_GRAPH_MISSING": "urn:blizzard:problem:pinned-graph-missing",
        "PLACEMENT_BOUNDS_REVERSED": "urn:blizzard:problem:placement-bounds-reversed",
        "PLACEMENT_GAP_NOT_ADJACENT": "urn:blizzard:problem:placement-gap-not-adjacent",
        "POINTER_ALREADY_HELD": "urn:blizzard:problem:pointer-already-held",
        "PREREQUISITE_EPHEMERAL": "urn:blizzard:problem:prerequisite-ephemeral",
        "PROJECT_LINK_NOT_FOUND": "urn:blizzard:problem:project-link-not-found",
        "PROJECT_NOT_FOUND": "urn:blizzard:problem:project-not-found",
        "PROJECT_REQUIRED": "urn:blizzard:problem:project-required",
        "PROJECT_SLUG_TAKEN": "urn:blizzard:problem:project-slug-taken",
        "QUESTION_ALREADY_ANSWERED": "urn:blizzard:problem:question-already-answered",
        "QUESTION_CLOSED": "urn:blizzard:problem:question-closed",
        "QUESTION_NOT_FOUND": "urn:blizzard:problem:question-not-found",
        "QUESTION_WRITE_FENCED": "urn:blizzard:problem:question-write-fenced",
        "RELEASE_REFUSAL": "urn:blizzard:problem:release-refusal",
        "REPOSITORY_COORDINATE_TAKEN": "urn:blizzard:problem:repository-coordinate-taken",
        "REPOSITORY_NOT_FOUND": "urn:blizzard:problem:repository-not-found",
        "REPOSITORY_SLUG_TAKEN": "urn:blizzard:problem:repository-slug-taken",
        "REQUEUE_BLOCKED_BY_TAKEOVER": "urn:blizzard:problem:requeue-blocked-by-takeover",
        "RESTART_GRAPH_PIN_CHANGED": "urn:blizzard:problem:restart-graph-pin-changed",
        "REVISION_CONFLICT": "urn:blizzard:problem:revision-conflict",
        "RE_DERIVE_SCOPE_REFUSED": "urn:blizzard:problem:re-derive-scope-refused",
        "ROLE_NOT_ASSIGNABLE": "urn:blizzard:problem:role-not-assignable",
        "ROUTE_NOT_FOUND": "urn:blizzard:problem:route-not-found",
        "ROUTE_NOT_HELD": "urn:blizzard:problem:route-not-held",
        "ROUTE_TERMINAL": "urn:blizzard:problem:route-terminal",
        "ROUTINE_DEFINITION_INVALID": "urn:blizzard:problem:routine-definition-invalid",
        "ROUTINE_NOT_FOUND": "urn:blizzard:problem:routine-not-found",
        "ROUTINE_NOT_RUNNABLE": "urn:blizzard:problem:routine-not-runnable",
        "ROUTINE_SCOPE_NOT_RELATED": "urn:blizzard:problem:routine-scope-not-related",
        "RUNNER_ALREADY_HOSTED": "urn:blizzard:problem:runner-already-hosted",
        "RUNNER_CREDENTIAL_FORBIDDEN": "urn:blizzard:problem:runner-credential-forbidden",
        "RUNNER_HOLDS_ROUTES": "urn:blizzard:problem:runner-holds-routes",
        "RUNNER_IDENTITY": "urn:blizzard:problem:runner-identity",
        "RUNNER_LIFECYCLE_CONFLICT": "urn:blizzard:problem:runner-lifecycle-conflict",
        "RUNNER_NOT_ENROLLED": "urn:blizzard:problem:runner-not-enrolled",
        "RUNNER_NOT_FOUND": "urn:blizzard:problem:runner-not-found",
        "RUNNER_NOT_REGISTERED": "urn:blizzard:problem:runner-not-registered",
        "RUNNER_NOT_RETIRED": "urn:blizzard:problem:runner-not-retired",
        "RUNNER_OWNERSHIP": "urn:blizzard:problem:runner-ownership",
        "RUNNER_REINSTATE_INTERRUPTED": "urn:blizzard:problem:runner-reinstate-interrupted",
        "RUNNER_RETIRED": "urn:blizzard:problem:runner-retired",
        "RUNNER_RETIRE_INTERRUPTED": "urn:blizzard:problem:runner-retire-interrupted",
        "RUNNER_SPENDS_SUBSCRIPTION": "urn:blizzard:problem:runner-spends-subscription",
        "RUNNER_VERSION": "urn:blizzard:problem:runner-version",
        "RUN_NOT_FOUND": "urn:blizzard:problem:run-not-found",
        "SCOPE_NOT_FOUND": "urn:blizzard:problem:scope-not-found",
        "SCOPE_SLUG_INVALID": "urn:blizzard:problem:scope-slug-invalid",
        "SECRET_ALREADY_EXISTS": "urn:blizzard:problem:secret-already-exists",
        "SECRET_IN_USE": "urn:blizzard:problem:secret-in-use",
        "SECRET_NAME_INVALID": "urn:blizzard:problem:secret-name-invalid",
        "SECRET_NOT_FOUND": "urn:blizzard:problem:secret-not-found",
        "SECRET_RETIRED": "urn:blizzard:problem:secret-retired",
        "SECRET_VALUE_BLANK": "urn:blizzard:problem:secret-value-blank",
        "SETTING_NOT_LIVE": "urn:blizzard:problem:setting-not-live",
        "SETTING_UNKNOWN": "urn:blizzard:problem:setting-unknown",
        "SETTINGS_INVALID": "urn:blizzard:problem:settings-invalid",
        "SIGN_IN_ENDED": "urn:blizzard:problem:sign-in-ended",
        "SELF_ANCHORED_MOVE": "urn:blizzard:problem:self-anchored-move",
        "SPEND_INSTANT_INVALID": "urn:blizzard:problem:spend-instant-invalid",
        "SSO_REFUSED": "urn:blizzard:problem:sso-refused",
        "SUBMISSION_NOT_FOUND": "urn:blizzard:problem:submission-not-found",
        "SUBMISSION_PENDING": "urn:blizzard:problem:submission-pending",
        "SUBSCRIPTION_UNKNOWN": "urn:blizzard:problem:subscription-unknown",
        "SWEEP_NOT_FOUND": "urn:blizzard:problem:sweep-not-found",
        "SWEEP_SERVES_NO_TENANT": "urn:blizzard:problem:sweep-serves-no-tenant",
        "SYSTEM_ARTIFACT_NOT_FOUND": "urn:blizzard:problem:system-artifact-not-found",
        "TAKEOVER_ENDED": "urn:blizzard:problem:takeover-ended",
        "TAKEOVER_NOT_FOUND": "urn:blizzard:problem:takeover-not-found",
        "TAKEOVER_OWNER_UNAVAILABLE": "urn:blizzard:problem:takeover-owner-unavailable",
        "TARGET_GRAPH_RETIRED": "urn:blizzard:problem:target-graph-retired",
        "TENANT_CREDENTIAL_MISMATCH": "urn:blizzard:problem:tenant-credential-mismatch",
        "TENANT_DELETED": "urn:blizzard:problem:tenant-deleted",
        "TENANT_NAME_REFUSED": "urn:blizzard:problem:tenant-name-refused",
        "TENANT_NOT_FOUND": "urn:blizzard:problem:tenant-not-found",
        "TENANT_REQUIRED": "urn:blizzard:problem:tenant-required",
        "TICK_IN_PROGRESS": "urn:blizzard:problem:tick-in-progress",
        "TRACE_REPLAY_FAILED": "urn:blizzard:problem:trace-replay-failed",
        "TRACE_REPLAY_UNAVAILABLE": "urn:blizzard:problem:trace-replay-unavailable",
        "TRACE_REPLAY_WINDOW_REFUSED": "urn:blizzard:problem:trace-replay-window-refused",
        "TRANSCRIPT_OWNER_UNAVAILABLE": "urn:blizzard:problem:transcript-owner-unavailable",
        "TRANSCRIPT_SEGMENT_NOT_FOUND": "urn:blizzard:problem:transcript-segment-not-found",
        "UNKNOWN_HARNESS": "urn:blizzard:problem:unknown-harness",
        "UNKNOWN_PROJECT": "urn:blizzard:problem:unknown-project",
        "UNKNOWN_ROLE": "urn:blizzard:problem:unknown-role",
        "UNKNOWN_SERVED_PROJECT": "urn:blizzard:problem:unknown-served-project",
        "UNKNOWN_WORK_SOURCE": "urn:blizzard:problem:unknown-work-source",
        "URGENCY_NOT_FOUND": "urn:blizzard:problem:urgency-not-found",
        "URGENCY_ICON_NOT_FOUND": "urn:blizzard:problem:urgency-icon-not-found",
        "URGENCY_IS_DEFAULT": "urn:blizzard:problem:urgency-is-default",
        "URGENCY_IN_USE": "urn:blizzard:problem:urgency-in-use",
        "USER_NOT_FOUND": "urn:blizzard:problem:user-not-found",
        "WORK_ITEMS_CHUNK_IDS_REQUIRED": "urn:blizzard:problem:work-items-chunk-ids-required",
        "WORK_ITEM_FIELD_BLANK": "urn:blizzard:problem:work-item-field-blank",
        "WORK_ITEM_HELD_BY_DEPENDENTS": "urn:blizzard:problem:work-item-held-by-dependents",
        "WORK_ITEM_HELD_BY_LIVE_CHUNK": "urn:blizzard:problem:work-item-held-by-live-chunk",
        "WORK_ITEM_NOT_EDITABLE": "urn:blizzard:problem:work-item-not-editable",
        "WORK_ITEM_NOT_FOUND": "urn:blizzard:problem:work-item-not-found",
        "WORK_SOURCE_LOCATOR_TAKEN": "urn:blizzard:problem:work-source-locator-taken",
        "WORK_SOURCE_NOT_FOUND": "urn:blizzard:problem:work-source-not-found",
        "WORK_SOURCE_NO_EDITOR": "urn:blizzard:problem:work-source-no-editor",
        "WORK_SOURCE_SLUG_TAKEN": "urn:blizzard:problem:work-source-slug-taken",
    }
    declarations = [
        (name, value) for module in _wire_modules() for name, value in _local_problem_constants(module).items()
    ]
    assert len(declarations) == len(dict(declarations)), "problem constant names must be unique"
    assert dict(declarations) == expected
    assert len(declarations) == len({value for _, value in declarations})
    assert set(expected.values()) == ALL_PROBLEM_TYPES


@pytest.mark.parametrize(
    ("model", "uri"),
    [
        (RunnerCredentialForbiddenProblem, RUNNER_CREDENTIAL_FORBIDDEN),
        (IdpDisabledProblem, IDP_DISABLED),
        (FederationResponseModeProblem, FEDERATION_RESPONSE_MODE),
        (FederationClientRefusedProblem, FEDERATION_CLIENT_REFUSED),
        (FederationNoProviderProblem, FEDERATION_NO_PROVIDER),
        (CliRedirectRefusedProblem, CLI_REDIRECT_REFUSED),
        (CliPkceRequiredProblem, CLI_PKCE_REQUIRED),
        (CliTokenRefusedProblem, CLI_TOKEN_REFUSED),
        (LoginDisabledProblem, LOGIN_DISABLED),
        (LoginProviderUnknownProblem, LOGIN_PROVIDER_UNKNOWN),
        (LoginThrottledProblem, LOGIN_THROTTLED),
    ],
)
def test_auth_problem_discriminators(model: type[ProblemDetails[str]], uri: str) -> None:
    body = {"type": uri, "title": "Refused", "detail": "refused", "instance": "/api/auth/authorize", "status": 400}
    assert model.model_validate(body).problem_dump() == body
    assert model.model_json_schema()["properties"]["type"]["const"] == uri
    with pytest.raises(ValidationError):
        model.model_validate({**body, "type": CLAIM_CONFLICT})


@pytest.mark.parametrize(("model", "uri"), [(LoginFailedProblem, LOGIN_FAILED), (SsoRefusedProblem, SSO_REFUSED)])
def test_provider_callback_has_no_legacy_error(model: type[ProblemDetails[str]], uri: str) -> None:
    body = {"type": uri, "title": "Refused", "detail": "refused", "instance": "/callback", "status": 400}
    assert model.model_validate(body).problem_dump() == body
    assert "error" not in model.model_json_schema()["properties"]


def test_partial_runner_retirement_has_distinct_problem_type() -> None:
    body = RunnerRetireInterruptedProblem(
        type=RUNNER_RETIRE_INTERRUPTED,
        title="Retirement interrupted",
        detail="retirement interrupted",
        instance="/api/fleet/host/runners/r/retire",
        status=409,
    )
    assert body.problem_dump()["type"] == RUNNER_RETIRE_INTERRUPTED
    assert body.model_json_schema()["properties"]["type"]["const"] == RUNNER_RETIRE_INTERRUPTED


def test_pause_missing_chunk_precheck_and_race_share_semantics() -> None:
    # Both the precheck and ChunkNotFound under the pause lock emit this exact detail.
    body = ChunkNotFoundProblem(
        type=CHUNK_NOT_FOUND,
        title="Chunk not found",
        detail="unknown chunk c",
        instance="/api/fleet/chunks/c/pause",
        status=404,
    )
    assert body.problem_dump()["detail"] == "unknown chunk c"


@pytest.mark.parametrize(
    "model", [RouteClaimConflictProblem, RouteClaimDependencyProblem, RouteClaimIncompatibleProblem]
)
def test_claims_require_numeric_status_and_keep_typed_extensions(model: type[ProblemDetails[str]]) -> None:
    uri = model.model_json_schema()["properties"]["type"]["const"]
    body = {"type": uri, "title": "Denied", "detail": "denied", "instance": "/", "status": 409}
    if model is RouteClaimIncompatibleProblem:
        body["reason"] = "project"
    problem = model.model_validate(body)
    assert problem.problem_dump() == body
    assert "status" in model.model_json_schema()["required"]
    for bad in (None, "done"):
        with pytest.raises(ValidationError):
            model.model_validate({**body, "status": bad})
    with pytest.raises(ValidationError):
        model.model_validate({key: value for key, value in body.items() if key != "status"})
    assert {"chunk_id", "held_by_runner_id", "prerequisite_chunk_id", "incompatible_runner_id"}.isdisjoint(
        model.model_json_schema()["properties"]
    )


def test_terminal_claim_has_numeric_status_and_chunk_status() -> None:
    body = {
        "type": CLAIM_TERMINAL,
        "title": "Denied",
        "detail": "chunk is terminal",
        "instance": "/routes",
        "status": 409,
        "chunk_status": "done",
    }
    assert RouteClaimTerminalProblem.model_validate(body).problem_dump() == body
    schema = RouteClaimTerminalProblem.model_json_schema()
    assert {"status", "chunk_status"} <= set(schema["required"])
    assert "chunk_id" not in schema["properties"]


def test_identity_serializers_preserve_nullable_runner_id() -> None:
    body = {
        "type": RUNNER_IDENTITY,
        "title": "Denied",
        "detail": "denied",
        "instance": "/",
        "status": 401,
        "reason": "missing",
        "runner_id": None,
    }
    problem = RunnerIdentityProblem.model_validate(body)
    assert problem.problem_dump() == body
    assert json.loads(problem.model_dump_json()) == body
    assert TypeAdapter(RunnerIdentityProblem).dump_python(problem, mode="json") == body
    schema = RunnerIdentityProblem.model_json_schema(mode="serialization")
    assert {"status", "reason", "runner_id"} <= set(schema["required"])
    with pytest.raises(ValidationError):
        RunnerIdentityProblem.model_validate({key: value for key, value in body.items() if key != "status"})


def test_project_and_tenant_refusals_use_string_detail() -> None:
    tenant = TenantRequiredProblem(
        type=TENANT_REQUIRED, title="Tenant required", detail="choose a tenant", instance="/", status=409
    )
    project = ProjectRequiredProblem(
        type=PROJECT_REQUIRED,
        title="Project required",
        detail="choose a project",
        instance="/",
        status=422,
        projects=[ProjectRef(project_id="p", slug="s", name="n")],
    )
    assert tenant.problem_dump()["detail"] == "choose a tenant"
    assert project.problem_dump()["projects"] == [{"project_id": "p", "slug": "s", "name": "n"}]
    for problem in (tenant, project):
        with pytest.raises(ValidationError):
            type(problem).model_validate({**problem.problem_dump(), "detail": {"message": "choose"}})


def test_runner_version_has_typed_diagnostics() -> None:
    body = {
        "type": "urn:blizzard:problem:runner-version",
        "title": "Refused",
        "detail": "upgrade",
        "instance": "/",
        "status": 409,
        "reason": "too_old",
        "hub_version": "0.4.0",
        "floor": "0.2",
    }
    problem = RunnerVersionProblem.model_validate(body)
    assert problem.problem_dump()["runner_version"] is None
    assert {"status", "reason", "hub_version", "floor", "runner_version"} <= set(
        problem.model_json_schema(mode="serialization")["required"]
    )


def test_every_declared_type_constant_is_in_the_registry() -> None:
    declared = {value for module in _wire_modules() for value in _local_problem_constants(module).values()}
    assert declared == set(ALL_PROBLEM_TYPES)


def _local_models(module: ModuleType) -> Iterator[type[BaseModel]]:
    return (
        model
        for name, model in inspect.getmembers(module, inspect.isclass)
        if name.isidentifier()
        and model.__module__ == module.__name__
        and issubclass(model, BaseModel)
        and model.__pydantic_generic_metadata__["origin"] is None
    )


def _problem_literal_values(model: type[BaseModel]) -> set[str]:
    field = model.model_fields.get("type")
    if field is None:
        return set()
    return {
        value
        for value in get_args(field.annotation)
        if isinstance(value, str) and value.startswith("urn:blizzard:problem:")
    }


def test_every_problem_model_literal_is_registered() -> None:
    declared = {
        value
        for module in _wire_modules()
        for model in _local_models(module)
        for value in _problem_literal_values(model)
    }
    assert declared <= ALL_PROBLEM_TYPES


def test_problem_model_census_ignores_generated_generic_specializations(monkeypatch: pytest.MonkeyPatch) -> None:
    uri = "urn:blizzard:problem:external-census-control"
    generated = ProblemDetails[Literal["urn:blizzard:problem:external-census-control"]]
    monkeypatch.setattr(registry, "external_generated_control", generated, raising=False)
    assert uri not in {v for model in _local_models(registry) for v in _problem_literal_values(model)}

    class NamedProblem(generated):
        pass

    monkeypatch.setattr(registry, "external_named_control", NamedProblem, raising=False)
    assert uri not in {v for model in _local_models(registry) for v in _problem_literal_values(model)}
    monkeypatch.setattr(NamedProblem, "__module__", registry.__name__)
    assert uri in {v for model in _local_models(registry) for v in _problem_literal_values(model)}


def test_every_problem_model_literal_has_a_local_final() -> None:
    for module in _wire_modules():
        local_values = set(_local_problem_constants(module).values())
        for model in _local_models(module):
            missing = _problem_literal_values(model) - local_values
            assert not missing, (
                f"{module.__name__}.{model.__name__} has problem Literal(s) without a local Final: {sorted(missing)}"
            )


def test_no_problem_model_types_its_type_as_a_plain_string() -> None:
    for module in _wire_modules():
        for model in _local_models(module):
            field = model.model_fields.get("type")
            if field is None or not issubclass(model, ProblemDetails):
                continue
            assert field.annotation is not str, (
                f"{module.__name__}.{model.__name__} types `type` as a plain str; declare a Literal URN and a Final"
            )


def test_every_concept_type_is_registered_exactly_once() -> None:
    contributions: list[str] = []
    for module in _wire_modules():
        tree = ast.parse(inspect.getsource(module))
        names = [
            node.target.id
            for node in tree.body
            if isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and (node.target.id == "PROBLEM_TYPES" or node.target.id.endswith("_PROBLEM_TYPES"))
            and node.target.id != "ALL_PROBLEM_TYPES"
        ]
        local = set(_local_problem_constants(module).values())
        assert len(names) == (1 if local else 0), (
            f"{module.__name__}: expected one local contribution for its constants"
        )
        for name in names:
            contribution: object = getattr(module, name)
            assert isinstance(contribution, frozenset)
            assert contribution == local, f"{module.__name__}.{name} differs from its local constants"
            contributions.extend(local)
    assert len(contributions) == len(set(contributions)), "problem type contributed more than once"
    assert set(contributions) == ALL_PROBLEM_TYPES


#: The refusals docs/versioning.md lets keep a non-string `detail`; a new problem type sends a string.
_STRUCTURED_DETAIL_TYPES: Final = frozenset(
    {
        TENANT_REQUIRED,
        PROJECT_REQUIRED,
        FLAG_OFF,
        UNKNOWN_PROJECT,
        CONFIG_DOCUMENT_INVALID,
        UNKNOWN_WORK_SOURCE,
        CONFIG_FIELD_INVALID,
        LANDING_ORDER_CONFLICT,
        LAST_TENANT,
        SECRET_IN_USE,
        FORGE_IN_USE,
        FORGE_REVISION_CONFLICT,
        FORGE_ORIGIN_TAKEN,
        FORGE_SLUG_TAKEN,
        RUNNER_SPENDS_SUBSCRIPTION,
    }
)


def _is_string_detail(annotation: object) -> bool:
    """`str`, or a `Literal` of strings only (as `tenant-not-found`'s `Literal['no such tenant']` is)."""
    if annotation is str:
        return True
    return get_origin(annotation) is Literal and all(isinstance(arg, str) for arg in get_args(annotation))


def test_only_released_refusals_carry_a_structured_detail() -> None:
    structured = {
        value
        for module in _wire_modules()
        for model in _local_models(module)
        if (values := _problem_literal_values(model)) and not _is_string_detail(model.model_fields["detail"].annotation)
        for value in values
    }
    assert structured <= _STRUCTURED_DETAIL_TYPES

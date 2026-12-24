"""httpx2 adapter for the hub-client seam (package-private).

The reference :class:`~winter_fleet.runner.hub.client.IHubClient` and
:class:`~winter_fleet.runner.hub.client.ITokenIdentityReader` binding, the
:class:`~winter_fleet.runner.hub.client.IHubRunnerAdmin` one, the
:class:`~winter_fleet.runner.hub.client.IHostHubClient` one, and the auth presenting the runner's held
token. All httpx2 usage is confined here; a
transport failure or unexpected status is wrapped once into
:class:`~winter_fleet.runner.hub.client.HubClientError` (``bzh:structlog-logging``).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Generator, Iterable, Sequence
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any
from urllib.parse import urlencode

import httpx2
from pydantic import BaseModel, TypeAdapter, ValidationError

from winter_fleet import __version__
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.marks import Icon
from winter_fleet.foundation.queue_policy import QueueMatchPolicy
from winter_fleet.foundation.repository_history import RepositoryHistory
from winter_fleet.foundation.roles import adapter_model
from winter_fleet.foundation.tenants import TENANT_HEADER
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.foundation.untyped import as_table
from winter_fleet.runner.environments.provider import WorktreeTarget
from winter_fleet.runner.harness.capability_snapshot import HarnessCapability
from winter_fleet.runner.hub.check_plan import Candidate, Plan, PlanRequest
from winter_fleet.runner.hub.client import (
    BindingDeclaration,
    CheckPlanDeferred,
    CheckPlanRefused,
    ChunkEndedError,
    ChunkNotFoundError,
    ClaimConflict,
    ClaimedRoute,
    ClaimRequest,
    CompletionRefused,
    DecliningDeclaration,
    DependencyDenial,
    FactPushAck,
    HostAddRefusalReason,
    HostAddRefused,
    HostFactPushAck,
    HostHeldRunner,
    HostRecord,
    HostRefusalReason,
    HostRefused,
    HostReport,
    HostRunnerRetireRefused,
    HubClientError,
    HubQuestion,
    HubVersionWindow,
    IdentityRouteMissing,
    IHostFactPusher,
    IHostHubClient,
    IHostRecordReader,
    IHostReporter,
    IHostRunnerAdder,
    IHubClient,
    IHubRunnerAdmin,
    IncompatibleDenial,
    IssuedHost,
    IssuedIdentity,
    ITokenIdentityReader,
    OperatorTenant,
    PausedDenial,
    PushedFact,
    QueueBlock,
    QueueEntry,
    QueueWorkRef,
    RegistrationReply,
    RetiredHostRunner,
    RouteClaimOutcome,
    RunnerAddRefusalReason,
    RunnerAddRefused,
    RunnerVersionRefused,
    SubscriptionDeclaration,
    TerminalDenial,
    TokenIdentity,
    TokenRefusal,
    TranscriptPush,
    TranscriptPushAck,
    UnenforceableGate,
    VersionRefusal,
)
from winter_fleet.runner.hub.held_token import ICurrentHubToken
from winter_fleet.runner.hub.node_steps import (
    apply_reply_of,
    completion_submission,
    decision_submission,
    envelope_of,
)
from winter_fleet.runner.hub.served_projects import ServedProject
from winter_fleet.runner.marks.model import DeclaredMark
from winter_fleet.runner.node_steps.chunk_state import ChunkGate, ChunkPause, ChunkSpend, ChunkState
from winter_fleet.runner.node_steps.envelope import Envelope
from winter_fleet.runner.node_steps.submissions import ApplyReply, Completion, GateSubmission
from winter_fleet.wire import auth as auth_wire
from winter_fleet.wire import check_plan as plan_wire
from winter_fleet.wire import chunk as chunk_wire
from winter_fleet.wire import host as host_wire
from winter_fleet.wire import problem
from winter_fleet.wire import release as release_wire
from winter_fleet.wire import route as route_wire
from winter_fleet.wire import runner as runner_wire
from winter_fleet.wire import tenant as tenant_wire
from winter_fleet.wire.attachments import ArtifactCheckRequest, ArtifactCheckResponse
from winter_fleet.wire.chunk import ChunkStatusView
from winter_fleet.wire.envelope import ApplyResponse, NodeEnvelope
from winter_fleet.wire.facts import HostFactAck, RunnerFactAck
from winter_fleet.wire.host import (
    HostAddRequest,
    HostAddResponse,
    HostRecordResponse,
    HostReportRequest,
    HostRunnerAddRequest,
    HostWorkspace,
)
from winter_fleet.wire.mark import MarkIconUpload, MarkReport
from winter_fleet.wire.question import QuestionView
from winter_fleet.wire.queue import QueuePeekRequest, QueuePeekResponse, RepositoryTarget
from winter_fleet.wire.release import (
    ActiveDormantReleaseRequest,
    IncompleteBindingReleaseRequest,
    ReleaseRequest,
    ThrottleReleaseRequest,
)
from winter_fleet.wire.route import (
    ClaimedRepositoryTarget,
    RouteClaim,
    RouteClaimResponse,
    RouteTokenRekeyResponse,
)
from winter_fleet.wire.runner import (
    RunnerAddResponse,
    RunnerBinding,
    RunnerCapability,
    RunnerDeclining,
    RunnerIdentityRefusal,
    RunnerIdentityView,
    RunnerRegistrationRequest,
    RunnerRegistrationResponse,
    RunnerRetireRequest,
    RunnerRetireResponse,
    RunnerSubscriptionDeclaration,
    RunnerVersionRefusal,
    RunnerView,
    ServedProjectView,
)
from winter_fleet.wire.transcript_segment import TranscriptSegmentAck, TranscriptSegmentBatch, TranscriptSegmentRecord
from winter_fleet.wire.user import CallerTenantsView

_log = get_logger("winter_fleet.runner.hub")

#: The prefix every runner->hub call in this client goes under.
_FLEET_API = "/api/fleet"

#: Overrides the shared client's own default timeout for this one call.
_TRANSCRIPT_PUSH_TIMEOUT_SECONDS = 5.0

#: The configured bound on the advisory stage-time format check — below the CLI's ``WRITE_TIMEOUT``, so a
#: slow hub is meant to cost the worker a skipped check rather than a failed submission. It bounds the check,
#: not the whole request, and promises nothing about the CLI never timing out. Pinned at
#: tests/unit/runner/cli/test_artifact.py::test_the_stage_check_budget_fits_inside_the_cli_write_timeout.
STAGE_CHECK_TIMEOUT_SECONDS = 3.0

#: Caps a single ``chunk-statuses`` GET's ``chunk_id`` query-param count, bounding its URL length.
_CHUNK_STATUSES_BATCH_LIMIT = 500

#: The hub-level route naming the tenants the operator may enter.
_ME_API = "/api/me"

#: The operator route adding a host.
_HOSTS_API = "/api/hosts"

#: The prefix every call under a host's own token goes under.
_HOST_API = f"{_FLEET_API}/host"

type _Refusal = Callable[[str, httpx2.Response], HubClientError | None]


def _claim_refusal(body: dict[str, Any], chunk_id: str) -> RouteClaimOutcome | None:
    """Decode only a recognized, canonical problem, never infer a refusal from its fields."""
    claim_models = {
        route_wire.CLAIM_TERMINAL: route_wire.RouteClaimTerminalProblem,
        route_wire.CLAIM_NOT_READY: route_wire.RouteClaimNotReadyProblem,
        route_wire.CLAIM_DEPENDENCY: route_wire.RouteClaimDependencyProblem,
        route_wire.CLAIM_INCOMPATIBLE: route_wire.RouteClaimIncompatibleProblem,
        route_wire.CLAIM_CONFLICT: route_wire.RouteClaimConflictProblem,
        route_wire.CLAIM_PAUSED: route_wire.RouteClaimPausedProblem,
        route_wire.CLAIM_RUNNER_RETIRED: route_wire.ClaimRunnerRetiredProblem,
        route_wire.CLAIM_RUNNER_UNREGISTERED: route_wire.ClaimRunnerUnregisteredProblem,
        route_wire.CLAIM_RUNNER_VERSION_REFUSED: route_wire.ClaimRunnerVersionRefusedProblem,
    }
    _, kind = problem.type_of(body)
    model = claim_models.get(kind) if isinstance(kind, str) else None
    if model is None:
        return None
    wire = model.model_validate(body)
    if isinstance(wire, (route_wire.RouteClaimTerminalProblem, route_wire.RouteClaimNotReadyProblem)):
        return RouteClaimOutcome(
            denied_terminal=TerminalDenial(chunk_id=chunk_id, status=str(wire.chunk_status), detail=wire.detail)
        )
    if isinstance(wire, route_wire.RouteClaimDependencyProblem):
        return RouteClaimOutcome(
            denied_dependency=DependencyDenial(chunk_id=chunk_id, prerequisite_chunk_id=None, detail=wire.detail)
        )
    if isinstance(wire, route_wire.RouteClaimIncompatibleProblem):
        return RouteClaimOutcome(
            denied_incompatible=IncompatibleDenial(
                chunk_id=chunk_id, incompatible_runner_id=None, detail=wire.detail, reason=wire.reason
            )
        )
    if isinstance(wire, route_wire.RouteClaimConflictProblem):
        return RouteClaimOutcome(conflict=ClaimConflict(chunk_id=chunk_id, held_by_runner_id=None, detail=wire.detail))
    return RouteClaimOutcome(denied_paused=PausedDenial(chunk_id=chunk_id, runner_id=None, detail=wire.detail))


def _completion_refusal(response: httpx2.Response) -> HubClientError:
    # Only a recognized attempt refusal can retire buffered shell evidence.
    # A proxy, credential outage or newer hub may also return a 4xx.
    _, kind = _problem_type(response)
    if (response.status_code, kind) not in (
        (HTTPStatus.FORBIDDEN, route_wire.ROUTE_NOT_HELD),
        (HTTPStatus.NOT_FOUND, chunk_wire.CHUNK_NOT_FOUND),
        (HTTPStatus.CONFLICT, chunk_wire.STALE_CHECK_ATTEMPT),
    ):
        return HubClientError(f"Completion unavailable (HTTP {response.status_code})")
    return CompletionRefused(f"Completion refused (HTTP {response.status_code})")


def _retire_held(operation: str, resp: httpx2.Response) -> HubClientError | None:
    """A retire under the host refused with a runner retirement conflict (409)."""
    present, kind = _problem_type(resp)
    if not present or kind not in (
        runner_wire.RUNNER_HOLDS_ROUTES,
        runner_wire.RUNNER_LIFECYCLE_CONFLICT,
        runner_wire.RUNNER_RETIRE_INTERRUPTED,
    ):
        return None
    return HostRunnerRetireRefused(f"{operation} -> {resp.status_code}", detail=_detail(resp))


def _no_such_project(operation: str, resp: httpx2.Response) -> HubClientError | None:
    """An add under the host refused for a project the tenant does not hold."""
    if not _type_matches(resp, runner_wire.UNKNOWN_SERVED_PROJECT):
        return None
    return RunnerAddRefused(
        f"{operation} -> {resp.status_code}", reason=RunnerAddRefusalReason.NO_SUCH_PROJECT, detail=_detail(resp)
    )


class HeldTokenAuth(httpx2.Auth):
    """Authorizes each request with the token ``token`` holds when it is sent, so a client built once
    presents a token the runner takes up later."""

    def __init__(self, token: ICurrentHubToken) -> None:
        self._token = token

    def auth_flow(self, request: httpx2.Request) -> Generator[httpx2.Request, httpx2.Response, None]:
        request.headers.update(self._token.auth_headers())
        yield request


@dataclass(frozen=True)
class RunnerIdentityTransport:
    """The one client a runner's identity reads go through, under the runner's held token."""

    client: httpx2.Client


class HttpHubClient:
    def __init__(self, client: httpx2.Client, *, version: str = __version__) -> None:
        self._client = client
        self._version = version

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
        request = QueuePeekRequest(
            capabilities=[_capability(c) for c in capabilities],
            policy=policy,
            projects=None if projects is None else list(projects),
            repository_targets=repository_targets,
            shell_checks=shell_checks,
            shell_only=shell_only,
        )
        resp = self._post(f"{_FLEET_API}/queue/peek", request.model_dump(mode="json"))
        return _queue(QueuePeekResponse.model_validate(resp.json()))

    def claim_route(self, claim: ClaimRequest) -> RouteClaimOutcome:
        body = RouteClaim(
            chunk_id=claim.chunk_id,
            workspace_id=claim.workspace_id,
            environment_ids=claim.environment_ids,
            shell_checks=claim.shell_checks,
            repository_targets=[
                ClaimedRepositoryTarget(
                    repository_id=target.repository_id,
                    base_branch=target.base_branch,
                    history=RepositoryHistory(target.history),
                )
                for target in claim.repository_targets
            ]
            if claim.repository_targets is not None
            else None,
        ).model_dump(mode="json")
        try:
            resp = self._client.post(f"{_FLEET_API}/routes", json=body)
        except httpx2.HTTPError as exc:
            raise self._wrap(exc, "POST /fleet/routes") from exc
        if resp.is_server_error:
            self._raise_for_status(resp, "POST /fleet/routes")
        if not resp.is_success:
            refusal = as_table(_payload(resp))
            if refusal is not None:
                try:
                    outcome = _claim_refusal(refusal, claim.chunk_id)
                except ValidationError as exc:
                    _log.error(
                        "hub call failed", operation="POST /fleet/routes", status=resp.status_code, body=resp.text[:500]
                    )
                    raise HubClientError(f"POST /fleet/routes -> {resp.status_code}: malformed refusal") from exc
                if outcome is not None:
                    return outcome
        self._raise_for_status(resp, "POST /fleet/routes")
        return RouteClaimOutcome(claimed=_claimed(RouteClaimResponse.model_validate(resp.json())))

    def submit_completion(self, chunk_id: str, completion: Completion) -> ApplyReply:
        body = completion_submission(completion).model_dump(mode="json")
        resp = self._post(f"{_FLEET_API}/chunks/{chunk_id}/completions", body, refused=_completion_refusal)
        return apply_reply_of(ApplyResponse.model_validate(resp.json()))

    def submit_decision(self, chunk_id: str, gate: GateSubmission) -> ApplyReply:
        resp = self._post(
            f"{_FLEET_API}/chunks/{chunk_id}/decisions", decision_submission(gate).model_dump(mode="json")
        )
        return apply_reply_of(ApplyResponse.model_validate(resp.json()))

    def push_facts(self, facts: Sequence[PushedFact]) -> FactPushAck:
        resp = self._post(f"{_FLEET_API}/events", _FactBatchBody.of(facts))
        ack = RunnerFactAck.model_validate(resp.json())
        return FactPushAck(
            high_water=ack.high_water,
            applied=ack.applied,
            already_applied=ack.already_applied,
            rejected=ack.rejected,
            route_ended=ack.route_ended,
        )

    def push_transcripts(self, records: Sequence[TranscriptPush]) -> TranscriptPushAck:
        batch = TranscriptSegmentBatch(
            records=[TranscriptSegmentRecord.model_validate({"seq": r.seq, **r.body}) for r in records],
        )
        resp = self._post(
            f"{_FLEET_API}/transcripts", batch.model_dump(mode="json"), timeout=_TRANSCRIPT_PUSH_TIMEOUT_SECONDS
        )
        ack = TranscriptSegmentAck.model_validate(resp.json())
        return TranscriptPushAck(
            high_water=ack.high_water,
            applied=ack.applied,
            already_applied=ack.already_applied,
            capped=ack.capped,
            refused=ack.refused,
        )

    def check_plan(self, chunk_id: str, request: PlanRequest) -> Plan:
        path = f"{_FLEET_API}/chunks/{chunk_id}/check-plan"
        body = plan_wire.PlanRequest.model_validate(request, from_attributes=True)
        resp = self._post(path, body.model_dump(), refused=_plan_refusal)
        try:
            plan = plan_wire.Plan.model_validate_json(resp.content)
        except ValueError:
            raise HubClientError("Malformed check plan") from None
        return Plan(plan.project_id, tuple(_candidate(item) for item in plan.candidates), plan.timeout_seconds)

    def check_artifact(self, chunk_id: str, name: str, content: str) -> str | None:
        operation = f"POST {_FLEET_API}/chunks/{chunk_id}/artifact-check"
        body = ArtifactCheckRequest(name=name, content=content).model_dump()
        # The check is advisory and its callers continue past a failure, so this raises without logging at error;
        # the caller logs the tolerated failure at warning.
        try:
            resp = self._client.post(
                f"{_FLEET_API}/chunks/{chunk_id}/artifact-check", json=body, timeout=STAGE_CHECK_TIMEOUT_SECONDS
            )
        except httpx2.HTTPError as exc:
            raise HubClientError(f"{operation} failed: {exc}") from exc
        if not resp.is_success:
            raise HubClientError(f"{operation} -> {resp.status_code}: {resp.text[:200]}")
        try:
            return ArtifactCheckResponse.model_validate(resp.json()).refusal
        except ValueError as exc:
            raise HubClientError(f"{operation}: malformed reply: {exc}") from exc

    def get_envelope(self, chunk_id: str) -> Envelope:
        resp = self._get(
            f"{_FLEET_API}/chunks/{chunk_id}/envelope",
            not_found_as=ChunkNotFoundError,
            ended_conflict=chunk_wire.NO_CURRENT_NODE,
        )
        return envelope_of(NodeEnvelope.model_validate(resp.json()))

    def chunk_statuses(self, chunk_ids: Iterable[str]) -> dict[str, ChunkState]:
        ids = list(dict.fromkeys(chunk_ids))
        result: dict[str, ChunkState] = {}
        for start in range(0, len(ids), _CHUNK_STATUSES_BATCH_LIMIT):
            batch = ids[start : start + _CHUNK_STATUSES_BATCH_LIMIT]
            resp = self._get(f"{_FLEET_API}/chunk-statuses", params={"chunk_id": batch})
            for view in TypeAdapter(list[ChunkStatusView]).validate_python(resp.json()):
                result[view.chunk_id] = chunk_state(view)
        return result

    def hub_advance(self, chunk_id: str) -> None:
        path = f"{_FLEET_API}/chunks/{chunk_id}/hub-advance"
        try:
            resp = self._client.post(path)
        except httpx2.HTTPError as exc:
            raise self._wrap(exc, f"POST {path}") from exc
        self._raise_for_status(resp, f"POST {path}")

    def get_question(self, question_id: str) -> HubQuestion:
        resp = self._get(f"{_FLEET_API}/questions/{question_id}")
        return _question(QuestionView.model_validate(resp.json()))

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
        resp = self._post(
            f"{_FLEET_API}/runners",
            RunnerRegistrationRequest(
                name=name,
                workspace_id=workspace_id,
                env_capacity=env_capacity,
                url=url,
                redirect_uris=list(redirect_uris),
                capabilities=[_capability(c) for c in capabilities],
                shell_checks=shell_checks,
                subscriptions=(
                    [
                        RunnerSubscriptionDeclaration(slug=d.slug, name=d.name, provider=d.provider)
                        for d in subscriptions
                    ]
                    if subscriptions is not None
                    else None
                ),
                gates=list(gates),
                projects=list(projects) if projects is not None else None,
                bindings=(
                    [RunnerBinding(project=b.project, workspace_id=b.workspace_id) for b in bindings]
                    if bindings is not None
                    else None
                ),
                agents=agents,
                subscription=subscription,
                version=self._version,
                declining=(
                    [
                        RunnerDeclining(lever=d.lever, detail=d.detail, subscription=d.subscription, until=d.until)
                        for d in declining
                    ]
                    if declining is not None
                    else None
                ),
                mark=_mark_report(mark),
            ).model_dump(mode="json", exclude=_unstated_mark(mark)),
            refused=_version_refused,
        )
        reply = RunnerRegistrationResponse.model_validate(resp.json())
        return RegistrationReply(
            runner_id=reply.runner_id,
            # A hub reply carrying no name leaves the one this registration declared.
            runner_name=reply.runner_name if reply.runner_name is not None else name,
            first_registration=reply.first_registration,
            tenant_id=reply.tenant_id,
            tenant_name=reply.tenant_name,
            projects=tuple(_served(p) for p in reply.projects) if reply.projects is not None else None,
            hub_version=reply.hub_version,
            window=(
                HubVersionWindow(floor=reply.window.floor, ceiling=reply.window.ceiling)
                if reply.window is not None
                else None
            ),
            unenforceable_gates=(
                tuple(UnenforceableGate(node=g.node, reason=g.reason) for g in reply.unenforceable_gates)
                if reply.unenforceable_gates is not None
                else None
            ),
            mark_icon_wanted=reply.mark_icon_wanted,
        )

    def upload_mark_icon(self, runner_id: str, icon: Icon) -> None:
        path = f"{_FLEET_API}/runners/{runner_id}/mark/icon"
        try:
            resp = self._client.put(path, json=_icon_upload(icon))
        except httpx2.HTTPError as exc:
            raise self._wrap(exc, f"PUT {path}") from exc
        self._raise_for_status(resp, f"PUT {path}")

    def fetch_runner_paused(self, runner_id: str) -> bool:
        resp = self._get(f"{_FLEET_API}/runners/{runner_id}")
        return bool(RunnerView.model_validate(resp.json()).hub_paused)

    def identity(self) -> TokenIdentity | TokenRefusal:
        operation = f"GET {_FLEET_API}/identity"
        try:
            resp = self._client.get(f"{_FLEET_API}/identity")
        except httpx2.HTTPError as exc:
            raise self._wrap(exc, operation) from exc
        if not resp.is_success:
            refusal = _identity_refusal(resp)
            if refusal is not None:
                _log.info("hub call refused", operation=operation, status=resp.status_code, reason=str(refusal.reason))
                return refusal
        self._raise_for_status(resp, operation, not_found_as=IdentityRouteMissing)
        try:
            view = RunnerIdentityView.model_validate(resp.json())
        except ValueError as exc:
            raise _malformed(operation, exc) from exc
        return TokenIdentity(
            runner_id=view.runner_id,
            runner_name=view.runner_name,
            tenant_id=view.tenant_id,
            tenant_name=view.tenant_name,
            fleet_flags=view.fleet_flags,
        )

    def rekey_route_token(self, chunk_id: str) -> str:
        resp = self._post(
            f"{_FLEET_API}/chunks/{chunk_id}/route-token",
            None,
            ended_conflict=route_wire.ROUTE_TERMINAL,
            ended_not_found=route_wire.ROUTE_NOT_FOUND,
        )
        return RouteTokenRekeyResponse.model_validate(resp.json()).route_token

    def chunk_definitively_missing(self, chunk_id: str) -> bool:
        path = f"{_FLEET_API}/chunks/{chunk_id}"
        try:
            resp = self._client.get(path)
        except httpx2.HTTPError as exc:
            raise self._wrap(exc, f"GET {path}") from exc
        present, kind = _problem_type(resp)
        if not resp.is_success and present and kind == chunk_wire.CHUNK_NOT_FOUND:
            return True
        self._raise_for_status(resp, f"GET {path}")
        return False

    def rekey_route_token_for_recovery(self, chunk_id: str, *, route_id: str) -> str:
        query = urlencode({"route_id": route_id})
        resp = self._post(
            f"{_FLEET_API}/chunks/{chunk_id}/route-token/recovery?{query}",
            None,
            ended_conflict=route_wire.ROUTE_TERMINAL,
            ended_not_found=route_wire.ROUTE_NOT_FOUND,
        )
        return RouteTokenRekeyResponse.model_validate(resp.json()).route_token

    def release(self, chunk_id: str, *, epoch: int, route_token: str | None, reason: str) -> bool:
        path = f"{_FLEET_API}/chunks/{chunk_id}/release"
        body = ReleaseRequest(epoch=epoch, route_token=route_token, reason=reason).model_dump(mode="json")
        return self._release_request(chunk_id, path, body)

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
    ) -> bool:
        path = f"{_FLEET_API}/chunks/{chunk_id}/release-incomplete-binding"
        body = IncompleteBindingReleaseRequest(
            epoch=epoch,
            route_token=route_token,
            route_id=route_id,
            workspace_id=workspace_id,
            environment_ids=environment_ids,
            local_environment_ids=local_environment_ids,
            local_workspace_ids=local_workspace_ids,
        ).model_dump(mode="json")
        return self._release_request(chunk_id, path, body)

    def release_active_dormant(
        self, chunk_id: str, *, epoch: int, route_id: str, workspace_id: str, environment_ids: list[str]
    ) -> bool:
        path = f"{_FLEET_API}/chunks/{chunk_id}/release-incomplete-binding"
        body = ActiveDormantReleaseRequest(
            kind="active-dormant",
            epoch=epoch,
            route_id=route_id,
            workspace_id=workspace_id,
            environment_ids=environment_ids,
        ).model_dump(mode="json")
        return self._release_request(chunk_id, path, body)

    def release_throttled(self, chunk_id: str, *, epoch: int, route_id: str, route_token: str) -> bool:
        path = f"{_FLEET_API}/chunks/{chunk_id}/release-throttled"
        body = ThrottleReleaseRequest(epoch=epoch, route_id=route_id, route_token=route_token).model_dump(mode="json")
        return self._release_request(chunk_id, path, body)

    def _release_request(self, chunk_id: str, path: str, body: dict[str, Any]) -> bool:
        try:
            resp = self._client.post(path, json=body)
        except httpx2.HTTPError as exc:
            raise self._wrap(exc, f"POST {path}") from exc
        # Every refusal leaves the route held; which one it was is the hub's to log, not the runner's to act on.
        present, kind = _problem_type(resp)
        release_types = (
            release_wire.RELEASE_REFUSAL,
            route_wire.ROUTE_NOT_HELD,
            runner_wire.RUNNER_RETIRED,
            chunk_wire.CHUNK_NOT_FOUND,
            route_wire.ROUTE_NOT_FOUND,
        )
        if not resp.is_success and present and kind in release_types:
            _log.info("hub refused release", chunk_id=chunk_id, status=resp.status_code, detail=_detail(resp))
            return False
        self._raise_for_status(resp, f"POST {path}")
        return True

    # --- plumbing -----------------------------------------------------------

    def _get(
        self,
        path: str,
        *,
        params: dict[str, list[str]] | None = None,
        not_found_as: type[HubClientError] | None = None,
        ended_conflict: str | None = None,
    ) -> httpx2.Response:
        try:
            resp = self._client.get(path, params=params)
        except httpx2.HTTPError as exc:
            raise self._wrap(exc, f"GET {path}") from exc
        self._raise_for_status(resp, f"GET {path}", not_found_as=not_found_as, ended_conflict=ended_conflict)
        return resp

    def _post(
        self,
        path: str,
        body: object,
        *,
        timeout: float | None = None,
        ended_conflict: str | None = None,
        ended_not_found: str | None = None,
        refused: Callable[[httpx2.Response], HubClientError | None] | None = None,
    ) -> httpx2.Response:
        try:
            if timeout is not None:
                resp = self._client.post(path, **_body_kwargs(body), timeout=timeout)
            else:
                resp = self._client.post(path, **_body_kwargs(body))
        except httpx2.HTTPError as exc:
            raise self._wrap(exc, f"POST {path}") from exc
        if refused is not None and not resp.is_success and (error := refused(resp)) is not None:
            _log.info("hub call refused", operation=f"POST {path}", status=resp.status_code)
            raise error
        self._raise_for_status(resp, f"POST {path}", ended_conflict=ended_conflict, ended_not_found=ended_not_found)
        return resp

    def _raise_for_status(
        self,
        resp: httpx2.Response,
        operation: str,
        *,
        not_found_as: type[HubClientError] | None = None,
        ended_conflict: str | None = None,
        ended_not_found: str | None = None,
    ) -> None:
        if resp.is_success:
            return
        message = f"{operation} -> {resp.status_code}: {resp.text[:200]}"
        # A status decoded to a typed terminal outcome is expected: the caller owns its handling and
        # its log level. Only a status left unclassified is a hub-call failure worth an error.
        present, kind = _problem_type(resp)
        if (
            not_found_as is not None
            and present
            and not_found_as is ChunkNotFoundError
            and kind == chunk_wire.CHUNK_NOT_FOUND
        ):
            _log.info("hub call refused", operation=operation, status=resp.status_code)
            raise not_found_as(message)
        if present and kind in (ended_conflict, ended_not_found) and kind is not None:
            _log.info("hub call refused", operation=operation, status=resp.status_code)
            raise ChunkEndedError(message, detail=_detail(resp))
        _log.error("hub call failed", operation=operation, status=resp.status_code, body=resp.text[:500])
        raise HubClientError(message)

    @staticmethod
    def _wrap(exc: httpx2.HTTPError, operation: str) -> HubClientError:
        _log.error("hub unreachable", operation=operation, detail=str(exc))
        return HubClientError(f"{operation} failed: {exc}")


class HttpHubRunnerAdmin:
    """Host add and the operator's tenants over an injected ``httpx2.Client``, sending
    ``operator_token`` as a Bearer credential when set and no credential otherwise."""

    def __init__(self, client: httpx2.Client, *, operator_token: str | None) -> None:
        self._client = client
        self._operator_token = operator_token

    def tenants(self) -> list[OperatorTenant]:
        operation = f"GET {_ME_API}"
        try:
            resp = self._client.get(_ME_API, headers=self._headers())
        except httpx2.HTTPError as exc:
            _log.error("hub unreachable", operation=operation, detail=str(exc))
            raise HubClientError(f"{operation} failed: {exc}") from exc
        if not resp.is_success:
            _log.error("hub call failed", operation=operation, status=resp.status_code, body=resp.text[:500])
            raise HubClientError(f"{operation} -> {resp.status_code}: {resp.text[:200]}")
        try:
            me = CallerTenantsView.model_validate(resp.json())
        except ValueError as exc:
            raise _malformed(operation, exc) from exc
        return [OperatorTenant(tenant_id=t.tenant_id, name=t.name) for t in me.tenants]

    def add_host(self, name: str, *, tenant_id: str | None = None, adopt: tuple[str, ...] = ()) -> IssuedHost:
        operation = f"POST {_HOSTS_API}"
        headers = self._headers()
        if tenant_id is not None:
            headers[TENANT_HEADER] = tenant_id
        try:
            resp = self._client.post(
                _HOSTS_API,
                json=HostAddRequest(name=name, adopt=list(adopt)).model_dump(mode="json", exclude_defaults=True),
                headers=headers,
            )
        except httpx2.HTTPError as exc:
            _log.error("hub unreachable", operation=operation, detail=str(exc))
            raise HubClientError(f"{operation} failed: {exc}") from exc
        reason = _host_add_refusal(resp)
        if reason is not None:
            _log.info("hub call refused", operation=operation, status=resp.status_code, reason=reason)
            raise HostAddRefused(f"{operation} -> {resp.status_code}", reason=reason, detail=_detail(resp))
        if not resp.is_success:
            _log.error("hub call failed", operation=operation, status=resp.status_code, body=resp.text[:500])
            raise HubClientError(f"{operation} -> {resp.status_code}: {resp.text[:200]}")
        try:
            added = HostAddResponse.model_validate(resp.json())
        except ValueError as exc:
            raise _malformed(operation, exc) from exc
        return IssuedHost(host_id=added.host_id, host_name=added.host_name, token=added.token)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._operator_token}"} if self._operator_token else {}


def _host_add_refusal(resp: httpx2.Response) -> HostAddRefusalReason | None:
    """The reason named by a recognized host-add problem type."""
    _, kind = _problem_type(resp)
    reasons = {
        tenant_wire.TENANT_NOT_FOUND: HostAddRefusalReason.NO_SUCH_TENANT,
        tenant_wire.TENANT_REQUIRED: HostAddRefusalReason.TENANT_REQUIRED,
        host_wire.HOST_NAME_TAKEN: HostAddRefusalReason.NAME_TAKEN,
        runner_wire.RUNNER_ALREADY_HOSTED: HostAddRefusalReason.NAME_TAKEN,
        runner_wire.RUNNER_RETIRED: HostAddRefusalReason.NAME_TAKEN,
        runner_wire.RUNNER_LIFECYCLE_CONFLICT: HostAddRefusalReason.NAME_TAKEN,
        auth_wire.AUTHENTICATION_REQUIRED: HostAddRefusalReason.SIGN_IN_REQUIRED,
        auth_wire.PERMISSION_REQUIRED: HostAddRefusalReason.FORBIDDEN,
        auth_wire.MACHINE_CREDENTIAL_FORBIDDEN: HostAddRefusalReason.FORBIDDEN,
        auth_wire.RUNNER_CREDENTIAL_FORBIDDEN: HostAddRefusalReason.FORBIDDEN,
        runner_wire.RUNNER_NOT_FOUND: HostAddRefusalReason.RUNNER_NOT_FOUND,
    }
    return reasons.get(kind) if isinstance(kind, str) else None


class HttpHostHubClient:
    """The host's own hub calls over an injected ``httpx2.Client``, presenting ``token`` — the host's
    bearer token — on each, whatever credential the client itself carries."""

    def __init__(self, client: httpx2.Client, *, token: str, version: str = __version__) -> None:
        self._client = client
        self._headers = {"Authorization": f"Bearer {token}"}
        self._version = version

    def report(self, report: HostReport) -> HostRecord | HostRefused:
        body = HostReportRequest(
            url=report.url,
            redirect_uris=list(report.redirect_uris),
            urls=list(report.urls),
            workspaces=[
                HostWorkspace(workspace_id=w.workspace_id, env_capacity=w.env_capacity, claim_limit=w.claim_limit)
                for w in report.workspaces
            ],
            subscriptions=[
                RunnerSubscriptionDeclaration(slug=d.slug, name=d.name, provider=d.provider)
                for d in report.subscriptions
            ],
            version=self._version,
            mark=_mark_report(report.mark),
        )
        content = body.model_dump(mode="json", exclude={"name"} | _unstated_mark(report.mark))
        resp = self._send("POST", _HOST_API, content, version_checked=True)
        return resp if isinstance(resp, HostRefused) else _host_record(_validated(HostRecordResponse, resp, _HOST_API))

    def upload_mark_icon(self, icon: Icon) -> None:
        path = f"{_HOST_API}/mark/icon"
        resp = self._send("PUT", path, _icon_upload(icon))
        if isinstance(resp, HostRefused):
            raise HubClientError(f"PUT {path} -> {resp.status}: {resp.detail}")

    def record(self) -> HostRecord | HostRefused:
        resp = self._send("GET", _HOST_API)
        return resp if isinstance(resp, HostRefused) else _host_record(_validated(HostRecordResponse, resp, _HOST_API))

    def push_facts(self, facts: Sequence[PushedFact]) -> HostFactPushAck | HostRefused:
        path = f"{_HOST_API}/events"
        resp = self._send("POST", path, _FactBatchBody.of(facts))
        if isinstance(resp, HostRefused):
            return resp
        ack = _validated(HostFactAck, resp, path)
        return HostFactPushAck(
            high_water=ack.high_water, applied=ack.applied, already_applied=ack.already_applied, rejected=ack.rejected
        )

    def add_runner(self, name: str, *, projects: tuple[str, ...] | None = None) -> IssuedIdentity | HostRefused:
        path = f"{_HOST_API}/runners"
        request = HostRunnerAddRequest(name=name, projects=list(projects) if projects is not None else None)
        resp = self._send("POST", path, request.model_dump(mode="json"), refused=_no_such_project)
        if isinstance(resp, HostRefused):
            return resp
        added = _validated(RunnerAddResponse, resp, path)
        return IssuedIdentity(runner_id=added.runner_id, runner_name=added.runner_name, token=added.token)

    def retire_runner(self, runner_id: str, *, force: bool = False) -> RetiredHostRunner | HostRefused:
        path = f"{_HOST_API}/runners/{runner_id}/retire"
        resp = self._send(
            "POST", path, RunnerRetireRequest(force=force).model_dump(mode="json", exclude={"by"}), refused=_retire_held
        )
        if isinstance(resp, HostRefused):
            return resp
        retired = _validated(RunnerRetireResponse, resp, path)
        return RetiredHostRunner(
            runner_id=retired.runner.runner_id, released_chunk_ids=tuple(retired.released_chunk_ids)
        )

    def _send(
        self,
        method: str,
        path: str,
        body: object = None,
        *,
        refused: _Refusal | None = None,
        version_checked: bool = False,
    ) -> httpx2.Response | HostRefused:
        operation = f"{method} {path}"
        try:
            kwargs = _body_kwargs(body)
            headers = {**self._headers, **kwargs.pop("headers", {})}
            resp = self._client.request(method, path, **kwargs, headers=headers)
        except httpx2.HTTPError as exc:
            _log.error("hub unreachable", operation=operation, detail=str(exc))
            raise HubClientError(f"{operation} failed: {exc}") from exc
        if resp.is_success:
            return resp
        _, kind = _problem_type(resp)
        host_types = {
            **dict.fromkeys(auth_wire.AUTHENTICATION_TYPES, HostRefusalReason.CREDENTIAL_REFUSED),
            host_wire.HOST_RETIRED: HostRefusalReason.RETIRED,
            runner_wire.RUNNER_NOT_FOUND: HostRefusalReason.NOT_FOUND,
            tenant_wire.TENANT_NOT_FOUND: HostRefusalReason.NOT_FOUND,
        }
        reason = host_types.get(kind) if isinstance(kind, str) else None
        if reason is not None:
            _log.info("hub call refused", operation=operation, status=resp.status_code, reason=reason)
            return HostRefused(reason=reason, status=resp.status_code, detail=_detail(resp))
        if version_checked and (version := _version_refusal(resp)) is not None:
            _log.info("hub call refused", operation=operation, status=resp.status_code, reason=str(version.reason))
            return HostRefused(reason=HostRefusalReason.VERSION_REFUSED, status=resp.status_code, detail=version.detail)
        if refused is not None and (error := refused(operation, resp)) is not None:
            _log.info("hub call refused", operation=operation, status=resp.status_code)
            raise error
        _log.error("hub call failed", operation=operation, status=resp.status_code, body=resp.text[:500])
        raise HubClientError(f"{operation} -> {resp.status_code}: {resp.text[:200]}")


@adapter_model
@dataclass(frozen=True)
class _FactBatchBody:
    """A :class:`~winter_fleet.wire.facts.RunnerFactBatch` (or ``HostFactBatch``, the same item shape) built as
    text, each fact's stored payload JSON spliced in verbatim rather than decoded and re-dumped — JSON-equal
    to dumping the decoded batch, so the hub validates it against the same schema."""

    content: bytes

    @classmethod
    def of(cls, facts: Sequence[PushedFact]) -> _FactBatchBody:
        items = ",".join(f'{{"seq":{f.seq},"kind":{json.dumps(f.kind)},"payload":{f.payload_text}}}' for f in facts)
        return cls(f'{{"facts":[{items}]}}'.encode())


def _body_kwargs(body: object) -> dict[str, Any]:
    """The httpx2 request arguments sending ``body``: a pre-built fact batch as raw JSON content, anything else
    through httpx2's own JSON encoding."""
    if isinstance(body, _FactBatchBody):
        return {"content": body.content, "headers": {"Content-Type": "application/json"}}
    return {"json": body}


def _mark_report(mark: DeclaredMark | None) -> MarkReport | None:
    if mark is None:
        return None
    return MarkReport(emoji=mark.emoji, icon_digest=mark.icon.digest if mark.icon is not None else None)


def _unstated_mark(mark: DeclaredMark | None) -> set[str]:
    """The member a report without a mark leaves out."""
    return {"mark"} if mark is None else set()


def _icon_upload(icon: Icon) -> dict[str, Any]:
    return MarkIconUpload(media_type=icon.media_type, data=icon.encoded).model_dump(mode="json")


def _validated[T: BaseModel](model: type[T], resp: httpx2.Response, path: str) -> T:
    try:
        return model.model_validate(resp.json())
    except ValueError as exc:
        raise _malformed(f"{resp.request.method} {path}", exc) from exc


def _host_record(wire: HostRecordResponse) -> HostRecord:
    return HostRecord(
        host_id=wire.host_id,
        tenant_id=wire.tenant_id,
        host_name=wire.host_name,
        runners=tuple(HostHeldRunner(runner_id=r.runner_id, runner_name=r.runner_name) for r in wire.runners),
        mark_icon_wanted=wire.mark_icon_wanted,
    )


def _payload(resp: httpx2.Response) -> object:
    try:
        return resp.json()
    except ValueError:
        return None


def _problem_type(resp: httpx2.Response) -> tuple[bool, object]:
    return problem.type_of(_payload(resp))


def _type_matches(resp: httpx2.Response, kind: str) -> bool:
    return _problem_type(resp) == (True, kind)


_hub_client_conforms: type[IHubClient] = HttpHubClient


_token_identity_reader_conforms: type[ITokenIdentityReader] = HttpHubClient


_hub_runner_admin_conforms: type[IHubRunnerAdmin] = HttpHubRunnerAdmin


_host_hub_client_conforms: type[IHostHubClient] = HttpHostHubClient


_host_reporter_conforms: type[IHostReporter] = HttpHostHubClient


_host_record_reader_conforms: type[IHostRecordReader] = HttpHostHubClient


_host_fact_pusher_conforms: type[IHostFactPusher] = HttpHostHubClient


_host_runner_adder_conforms: type[IHostRunnerAdder] = HttpHostHubClient


def _identity_refusal(resp: httpx2.Response) -> TokenRefusal | None:
    """The identity route's typed ``401``, or ``None`` for a ``401`` that is not one — a proxy's,
    say — which the caller treats as any other failed call."""
    if not _type_matches(resp, runner_wire.RUNNER_IDENTITY):
        return None
    try:
        refusal = RunnerIdentityRefusal.model_validate(resp.json())
    except ValueError:
        return None
    return TokenRefusal(reason=refusal.reason, runner_id=refusal.runner_id)


def _malformed(operation: str, exc: ValueError) -> HubClientError:
    _log.error("hub call failed", operation=operation, detail=f"malformed reply: {exc}")
    return HubClientError(f"{operation}: malformed reply: {exc}")


def _version_refusal(resp: httpx2.Response) -> VersionRefusal | None:
    """The window's refusal a ``409`` carries, or ``None`` for any other answer."""
    if not _type_matches(resp, runner_wire.RUNNER_VERSION):
        return None
    try:
        body = RunnerVersionRefusal.model_validate(resp.json())
    except ValueError:
        return None
    return VersionRefusal(
        reason=body.reason,
        runner_version=body.runner_version,
        hub_version=body.hub_version,
        floor=body.floor,
        detail=body.detail,
    )


def _version_refused(resp: httpx2.Response) -> RunnerVersionRefused | None:
    refusal = _version_refusal(resp)
    return RunnerVersionRefused(refusal) if refusal is not None else None


def _detail(resp: httpx2.Response) -> str:
    """A FastAPI refusal's ``detail`` text, or the raw body when it carries none."""
    try:
        body = as_table(resp.json())
    except ValueError:
        return resp.text[:200]
    detail = body.get("detail") if body is not None else None
    return str(detail) if detail is not None else resp.text[:200]


def _claimed(wire: RouteClaimResponse) -> ClaimedRoute:
    return ClaimedRoute(
        chunk_id=wire.chunk_id,
        runner_id=wire.runner_id,
        workspace_id=wire.workspace_id,
        environment_ids=list(wire.environment_ids),
        envelope=envelope_of(wire.envelope),
        route_token=wire.route_token,
    )


def _served(wire: ServedProjectView) -> ServedProject:
    return ServedProject(entry=wire.entry, project_id=wire.project_id, slug=wire.slug, name=wire.name, color=wire.color)


def _capability(capability: HarnessCapability) -> RunnerCapability:
    return RunnerCapability(
        harness_id=capability.harness_id,
        version=capability.version,
        tiers=list(capability.tiers),
        supported_models=list(capability.supported_models),
        default=capability.default,
        available=capability.available,
    )


def _queue(wire: QueuePeekResponse) -> list[QueueEntry]:
    return [
        QueueEntry(
            shell_node=e.shell_node,
            chunk_id=e.chunk_id,
            graph_id=e.graph_id,
            position=e.position,
            environments_wanted=e.environments_wanted,
            work_refs=[QueueWorkRef(source=r.source, ref=r.ref) for r in e.work_refs],
            blocked=QueueBlock(prerequisite_chunk_id=e.blocked.prerequisite_chunk_id, unmet_count=e.blocked.unmet_count)
            if e.blocked is not None
            else None,
            project_id=e.project_id,
            repository_targets=tuple(_repository_target(t) for t in e.repository_targets)
            if e.repository_targets is not None
            else None,
        )
        for e in wire.entries
    ]


def _plan_refusal(response: httpx2.Response) -> HubClientError:
    _, kind = _problem_type(response)
    if response.status_code == 409 and kind == route_wire.CLAIM_INCOMPATIBLE:
        return CheckPlanDeferred("Shell holder temporarily incompatible")
    ownership = (response.status_code == 403 and kind == route_wire.ROUTE_NOT_HELD) or (
        response.status_code == 409 and kind == chunk_wire.STALE_CHECK_ATTEMPT
    )
    error = CheckPlanRefused if ownership else HubClientError
    return error(f"Check plan unavailable (HTTP {response.status_code})")


def _candidate(item: plan_wire.Candidate) -> Candidate:
    policy = item.policy
    if isinstance(policy, Unrecognized):
        raise HubClientError("Unsupported check selection policy")
    target = _repository_target(item.target) if item.target is not None else None
    if target is None:
        if item.origins or item.repository_name is not None or policy != "always":
            raise HubClientError("Inconsistent workspace check target")
    elif not item.origins or not item.repository_name:
        raise HubClientError("Incomplete repository check target")
    return Candidate(
        item.slug, item.command, policy, target, tuple(item.origins), item.repository_name, item.timeout_seconds
    )


def _repository_target(wire: RepositoryTarget) -> WorktreeTarget:
    return WorktreeTarget(
        repository_id=wire.repository_id,
        repository_slug=wire.repository_slug,
        owner=wire.owner,
        repo=wire.repo,
        base_branch=wire.base_branch,
        inherited=wire.inherited,
        history=str(wire.history),
    )


def chunk_state(wire: ChunkStatusView) -> ChunkState:
    cost, decision, pause = wire.cost, wire.decision, wire.pause
    return ChunkState(
        chunk_id=wire.chunk_id,
        status=wire.status,
        route_runner_id=wire.route_runner_id,
        route_id=wire.route_id,
        route_environment_ids=wire.route_environment_ids,
        route_workspace_id=wire.route_workspace_id,
        environments_wanted=wire.environments_wanted,
        pause=ChunkPause(by=pause.by, set_at=pause.set_at) if pause is not None else None,
        latest_epoch=wire.latest_epoch,
        restart_epochs=list(wire.restart_epochs),
        cost=ChunkSpend(
            input_tokens=cost.input_tokens,
            output_tokens=cost.output_tokens,
            cache_read_tokens=cost.cache_read_tokens,
            cache_create_tokens=cost.cache_create_tokens,
            cost_usd=cost.cost_usd,
            cost_partial=cost.cost_partial,
            estimated_cost_usd=cost.estimated_cost_usd,
        ),
        decision=ChunkGate(
            decision_id=decision.decision_id,
            node_id=decision.node_id,
            epoch=decision.epoch,
            resolved_choice=decision.resolved_choice,
            transitioned=decision.transitioned,
        )
        if decision is not None
        else None,
        project_id=wire.project_id,
    )


def _question(wire: QuestionView) -> HubQuestion:
    return HubQuestion(
        question_id=wire.question_id,
        chunk_id=wire.chunk_id,
        runner_id=wire.runner_id,
        epoch=wire.epoch,
        question=wire.question,
        asked_at=wire.asked_at,
        node_id=wire.node_id,
        session_id=wire.session_id,
        harness_id=wire.harness_id,
        options=list(wire.options),
        answered=wire.answered,
        answer=wire.answer,
        answered_by=wire.answered_by,
        answered_at=wire.answered_at,
        delivered=wire.delivered,
        delivered_at=wire.delivered_at,
    )

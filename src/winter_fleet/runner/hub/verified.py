"""The hub client a runner drives its leases through, gated on its identity verdict.

Until the runner has verified that its token resolves to the configured runner, every call
answers :class:`~winter_fleet.runner.hub.client.HubClientError`, so each step takes the path it already
takes while the hub is unreachable: an unverified runner does only what it does during an outage."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from winter_fleet.foundation.marks import Icon
from winter_fleet.foundation.queue_policy import QueueMatchPolicy
from winter_fleet.foundation.runner_identity_state import IdentityState
from winter_fleet.runner.harness.capability_snapshot import HarnessCapability
from winter_fleet.runner.hub.check_plan import Plan, PlanRequest
from winter_fleet.runner.hub.client import (
    BindingDeclaration,
    ClaimRequest,
    DecliningDeclaration,
    FactPushAck,
    HubClientError,
    HubQuestion,
    IHubClient,
    PushedFact,
    QueueEntry,
    RegistrationReply,
    RouteClaimOutcome,
    SubscriptionDeclaration,
    TranscriptPush,
    TranscriptPushAck,
)
from winter_fleet.runner.hub.identity import ICurrentIdentityVerdict
from winter_fleet.runner.marks.model import DeclaredMark
from winter_fleet.runner.node_steps.chunk_state import ChunkState
from winter_fleet.runner.node_steps.envelope import Envelope
from winter_fleet.runner.node_steps.submissions import ApplyReply, Completion, GateSubmission


class IdentityNotVerified(HubClientError):
    """A hub call refused locally: the runner has not verified its token names the configured runner."""


class VerifiedHubClient:
    """An :class:`IHubClient` that forwards to ``inner`` only while ``verdict`` is matched. The
    registration also forwards while the hub has no identity read, its reply then being the check, or refuses the
    runner's version."""

    def __init__(self, inner: IHubClient, verdict: ICurrentIdentityVerdict) -> None:
        self._inner = inner
        self._verdict = verdict

    def _verified(self) -> IHubClient:
        if not self._verdict.matched():
            raise IdentityNotVerified(f"identity {self._verdict.verdict().state}: hub calls wait for a match")
        return self._inner

    def chunk_statuses(self, chunk_ids: Iterable[str]) -> dict[str, ChunkState]:
        return self._verified().chunk_statuses(chunk_ids)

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
        return self._verified().peek_queue(
            capabilities,
            policy=policy,
            projects=projects,
            repository_targets=repository_targets,
            shell_checks=shell_checks,
            shell_only=shell_only,
        )

    def claim_route(self, claim: ClaimRequest) -> RouteClaimOutcome:
        return self._verified().claim_route(claim)

    def submit_completion(self, chunk_id: str, completion: Completion) -> ApplyReply:
        return self._verified().submit_completion(chunk_id, completion)

    def submit_decision(self, chunk_id: str, gate: GateSubmission) -> ApplyReply:
        return self._verified().submit_decision(chunk_id, gate)

    def push_facts(self, facts: Sequence[PushedFact]) -> FactPushAck:
        return self._verified().push_facts(facts)

    def push_transcripts(self, records: Sequence[TranscriptPush]) -> TranscriptPushAck:
        return self._verified().push_transcripts(records)

    def check_plan(self, chunk_id: str, request: PlanRequest) -> Plan:
        return self._verified().check_plan(chunk_id, request)

    def check_artifact(self, chunk_id: str, name: str, content: str) -> str | None:
        return self._verified().check_artifact(chunk_id, name, content)

    def get_envelope(self, chunk_id: str) -> Envelope:
        return self._verified().get_envelope(chunk_id)

    def hub_advance(self, chunk_id: str) -> None:
        self._verified().hub_advance(chunk_id)

    def get_question(self, question_id: str) -> HubQuestion:
        return self._verified().get_question(question_id)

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
        retries = self._verdict.registration_checks() or self._verdict.verdict().state is IdentityState.VERSION_REFUSED
        hub = self._inner if retries else self._verified()
        return hub.register_runner(
            name,
            workspace_id,
            env_capacity=env_capacity,
            url=url,
            redirect_uris=redirect_uris,
            capabilities=capabilities,
            shell_checks=shell_checks,
            subscriptions=subscriptions,
            gates=gates,
            projects=projects,
            bindings=bindings,
            agents=agents,
            subscription=subscription,
            declining=declining,
            mark=mark,
        )

    def upload_mark_icon(self, runner_id: str, icon: Icon) -> None:
        self._verified().upload_mark_icon(runner_id, icon)

    def fetch_runner_paused(self, runner_id: str) -> bool:
        return self._verified().fetch_runner_paused(runner_id)

    def rekey_route_token(self, chunk_id: str) -> str:
        return self._verified().rekey_route_token(chunk_id)

    def rekey_route_token_for_recovery(self, chunk_id: str, *, route_id: str) -> str:
        return self._verified().rekey_route_token_for_recovery(chunk_id, route_id=route_id)

    def chunk_definitively_missing(self, chunk_id: str) -> bool:
        return self._verified().chunk_definitively_missing(chunk_id)

    def release_throttled(self, chunk_id: str, *, epoch: int, route_id: str, route_token: str) -> bool:
        return self._verified().release_throttled(chunk_id, epoch=epoch, route_id=route_id, route_token=route_token)

    def release(self, chunk_id: str, *, epoch: int, route_token: str | None, reason: str) -> bool:
        return self._verified().release(chunk_id, epoch=epoch, route_token=route_token, reason=reason)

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
        return self._verified().release_incomplete_binding(
            chunk_id,
            epoch=epoch,
            route_token=route_token,
            route_id=route_id,
            workspace_id=workspace_id,
            environment_ids=environment_ids,
            local_environment_ids=local_environment_ids,
            local_workspace_ids=local_workspace_ids,
        )

    def release_active_dormant(
        self, chunk_id: str, *, epoch: int, route_id: str, workspace_id: str, environment_ids: list[str]
    ) -> bool:
        return self._verified().release_active_dormant(
            chunk_id, epoch=epoch, route_id=route_id, workspace_id=workspace_id, environment_ids=environment_ids
        )


_hub_client_conforms: type[IHubClient] = VerifiedHubClient

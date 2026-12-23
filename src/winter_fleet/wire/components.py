"""The schema components each daemon's OpenAPI spec carries beyond what its routes reach.

A shape a client parses off a non-route channel — an SSE frame, an artifact body — and a
vocabulary a client iterates are registered here, so the generated client types them from
the one Python definition. Models register in serialization mode; enums and named
``Literal`` vocabularies register by component name."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel

from winter_fleet.foundation.escalation_causes import EscalationCause
from winter_fleet.foundation.findings import FindingExit, FindingFactKind, FindingSeverity, FindingSource, FindingState
from winter_fleet.foundation.hub_event_types import (
    ActivityChunkChangeCause,
    ActivityHubEventType,
    ActivityRunnerChangeKind,
    ChunkChangeCause,
    HubEventType,
    RunnerChangeKind,
)
from winter_fleet.foundation.ids import IdPrefix
from winter_fleet.foundation.leases import LeaseClosureReason
from winter_fleet.foundation.roles import dto
from winter_fleet.foundation.runner_event_types import (
    AskChangeCause,
    EnvironmentChangeCause,
    EscalationChangeCause,
    LeaseChangeCause,
    RunnerEventType,
    TakeoverChangeCause,
)
from winter_fleet.foundation.sign_in_refusal import SignInRefusal
from winter_fleet.wire.bounce import BounceAction, BounceEnvelope, BouncePullRequest, BounceUnlandedRepo
from winter_fleet.wire.finding import (
    AddFindingOp,
    FindingCandidate,
    FindingDelta,
    FindingSurvey,
    GoneFindingOp,
    ObservedFindingOp,
)
from winter_fleet.wire.problem import Problem
from winter_fleet.wire.project import ProjectRef, ProjectRequiredBody
from winter_fleet.wire.sse import (
    ChunkChangedPayload,
    DecisionOpenedPayload,
    DecisionResolvedPayload,
    EventLoggedPayload,
    FlowChangedPayload,
    GardenChangedPayload,
    HostChangedPayload,
    QuestionAnsweredPayload,
    QuestionAskedPayload,
    QueueChangedPayload,
    RunnerChangedPayload,
)
from winter_fleet.wire.sse_runner import (
    AskChangedPayload,
    EnvironmentChangedPayload,
    EscalationChangedPayload,
    FactChangedPayload,
    LeaseChangedPayload,
    TakeoverChangedPayload,
)


@dto
@dataclass(frozen=True)
class SchemaComponents:
    """One spec's extra components: payload models, plus vocabularies keyed by component name."""

    models: tuple[type[BaseModel], ...]
    enums: dict[str, object]


HUB_SCHEMA_COMPONENTS = SchemaComponents(
    models=(
        FindingDelta,
        AddFindingOp,
        ObservedFindingOp,
        GoneFindingOp,
        FindingSurvey,
        FindingCandidate,
        BounceEnvelope,
        BounceAction,
        BounceUnlandedRepo,
        BouncePullRequest,
        Problem,
        ProjectRequiredBody,
        ProjectRef,
        ChunkChangedPayload,
        QuestionAskedPayload,
        QuestionAnsweredPayload,
        DecisionOpenedPayload,
        DecisionResolvedPayload,
        QueueChangedPayload,
        RunnerChangedPayload,
        HostChangedPayload,
        FlowChangedPayload,
        GardenChangedPayload,
        EventLoggedPayload,
    ),
    enums={
        "HubEventType": HubEventType,
        "ChunkChangeCause": ChunkChangeCause,
        "ActivityHubEventType": ActivityHubEventType,
        "ActivityChunkChangeCause": ActivityChunkChangeCause,
        "ActivityRunnerChangeKind": ActivityRunnerChangeKind,
        "RunnerChangeKind": RunnerChangeKind,
        "IdPrefix": IdPrefix,
        "FindingState": FindingState,
        "FindingExit": FindingExit,
        "FindingFactKind": FindingFactKind,
        "FindingSeverity": FindingSeverity,
        "FindingSource": FindingSource,
        "EscalationCause": EscalationCause,
        "SignInRefusal": SignInRefusal,
    },
)

RUNNER_SCHEMA_COMPONENTS = SchemaComponents(
    models=(
        Problem,
        LeaseChangedPayload,
        AskChangedPayload,
        EscalationChangedPayload,
        TakeoverChangedPayload,
        EnvironmentChangedPayload,
        FactChangedPayload,
    ),
    enums={
        "RunnerEventType": RunnerEventType,
        "LeaseChangeCause": LeaseChangeCause,
        "AskChangeCause": AskChangeCause,
        "EscalationChangeCause": EscalationChangeCause,
        "TakeoverChangeCause": TakeoverChangeCause,
        "EnvironmentChangeCause": EnvironmentChangeCause,
        "LeaseClosureReason": LeaseClosureReason,
    },
)

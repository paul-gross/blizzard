"""Integrate the concept-local problem type contributions."""

from winter_fleet.wire.analytics import ANALYTICS_PROBLEM_TYPES
from winter_fleet.wire.auth import AUTH_PROBLEM_TYPES
from winter_fleet.wire.cadence import CADENCE_PROBLEM_TYPES
from winter_fleet.wire.check_definitions import CHECK_PROBLEM_TYPES
from winter_fleet.wire.chunk import CHUNK_PROBLEM_TYPES
from winter_fleet.wire.config import CONFIG_PROBLEM_TYPES
from winter_fleet.wire.credential import CREDENTIAL_PROBLEM_TYPES
from winter_fleet.wire.decision import DECISION_PROBLEM_TYPES
from winter_fleet.wire.egress import EGRESS_PROBLEM_TYPES
from winter_fleet.wire.finding import FINDING_PROBLEM_TYPES
from winter_fleet.wire.flags import FLAGS_PROBLEM_TYPES
from winter_fleet.wire.fleet import FLEET_PROBLEM_TYPES
from winter_fleet.wire.floor import FLOOR_PROBLEM_TYPES
from winter_fleet.wire.flow import FLOW_PROBLEM_TYPES
from winter_fleet.wire.flow_submissions import FLOW_SUBMISSIONS_PROBLEM_TYPES
from winter_fleet.wire.forge import FORGE_PROBLEM_TYPES
from winter_fleet.wire.garden_proposal import GARDEN_PROPOSAL_PROBLEM_TYPES
from winter_fleet.wire.garden_run import GARDEN_RUN_PROBLEM_TYPES
from winter_fleet.wire.garden_sweeps import GARDEN_SWEEPS_PROBLEM_TYPES
from winter_fleet.wire.garden_window import GARDEN_WINDOW_PROBLEM_TYPES
from winter_fleet.wire.graph import GRAPH_PROBLEM_TYPES
from winter_fleet.wire.host import HOST_PROBLEM_TYPES
from winter_fleet.wire.hub_settings import HUB_SETTINGS_PROBLEM_TYPES
from winter_fleet.wire.invariants import INVARIANTS_PROBLEM_TYPES
from winter_fleet.wire.invitation import INVITATION_PROBLEM_TYPES
from winter_fleet.wire.mark import MARK_PROBLEM_TYPES
from winter_fleet.wire.problem import PROBLEM_TYPES
from winter_fleet.wire.project import PROJECT_PROBLEM_TYPES
from winter_fleet.wire.question import QUESTION_PROBLEM_TYPES
from winter_fleet.wire.queue import QUEUE_PROBLEM_TYPES
from winter_fleet.wire.release import RELEASE_PROBLEM_TYPES
from winter_fleet.wire.repository import REPOSITORY_PROBLEM_TYPES
from winter_fleet.wire.requeue import REQUEUE_PROBLEM_TYPES
from winter_fleet.wire.route import ROUTE_PROBLEM_TYPES
from winter_fleet.wire.routine import ROUTINE_PROBLEM_TYPES
from winter_fleet.wire.runner import RUNNER_PROBLEM_TYPES
from winter_fleet.wire.runner_selftest import RUNNER_SELFTEST_PROBLEM_TYPES
from winter_fleet.wire.runner_settings import RUNNER_SETTINGS_PROBLEM_TYPES
from winter_fleet.wire.scope import SCOPE_PROBLEM_TYPES
from winter_fleet.wire.secret import SECRET_PROBLEM_TYPES
from winter_fleet.wire.sign_in import SIGN_IN_PROBLEM_TYPES
from winter_fleet.wire.system_artifact import SYSTEM_ARTIFACT_PROBLEM_TYPES
from winter_fleet.wire.takeover import TAKEOVER_PROBLEM_TYPES
from winter_fleet.wire.tenant import TENANT_PROBLEM_TYPES
from winter_fleet.wire.tick_passes import TICK_PASSES_PROBLEM_TYPES
from winter_fleet.wire.traces import TRACES_PROBLEM_TYPES
from winter_fleet.wire.transcript_segment import TRANSCRIPT_SEGMENT_PROBLEM_TYPES
from winter_fleet.wire.urgency import URGENCY_PROBLEM_TYPES
from winter_fleet.wire.user import USER_PROBLEM_TYPES
from winter_fleet.wire.work_source import WORK_SOURCE_PROBLEM_TYPES

ALL_PROBLEM_TYPES: frozenset[str] = (
    PROBLEM_TYPES
    | ANALYTICS_PROBLEM_TYPES
    | AUTH_PROBLEM_TYPES
    | CADENCE_PROBLEM_TYPES
    | CHUNK_PROBLEM_TYPES
    | CONFIG_PROBLEM_TYPES
    | CREDENTIAL_PROBLEM_TYPES
    | DECISION_PROBLEM_TYPES
    | EGRESS_PROBLEM_TYPES
    | FINDING_PROBLEM_TYPES
    | FLAGS_PROBLEM_TYPES
    | FLEET_PROBLEM_TYPES
    | FLOW_PROBLEM_TYPES
    | FLOW_SUBMISSIONS_PROBLEM_TYPES
    | FORGE_PROBLEM_TYPES
    | GARDEN_PROPOSAL_PROBLEM_TYPES
    | GARDEN_RUN_PROBLEM_TYPES
    | GARDEN_SWEEPS_PROBLEM_TYPES
    | GARDEN_WINDOW_PROBLEM_TYPES
    | GRAPH_PROBLEM_TYPES
    | HOST_PROBLEM_TYPES
    | HUB_SETTINGS_PROBLEM_TYPES
    | INVARIANTS_PROBLEM_TYPES
    | INVITATION_PROBLEM_TYPES
    | MARK_PROBLEM_TYPES
    | PROJECT_PROBLEM_TYPES
    | QUESTION_PROBLEM_TYPES
    | QUEUE_PROBLEM_TYPES
    | RELEASE_PROBLEM_TYPES
    | REPOSITORY_PROBLEM_TYPES
    | CHECK_PROBLEM_TYPES
    | ROUTE_PROBLEM_TYPES
    | ROUTINE_PROBLEM_TYPES
    | RUNNER_PROBLEM_TYPES
    | SCOPE_PROBLEM_TYPES
    | SECRET_PROBLEM_TYPES
    | SIGN_IN_PROBLEM_TYPES
    | SYSTEM_ARTIFACT_PROBLEM_TYPES
    | TENANT_PROBLEM_TYPES
    | TRACES_PROBLEM_TYPES
    | TRANSCRIPT_SEGMENT_PROBLEM_TYPES
    | URGENCY_PROBLEM_TYPES
    | USER_PROBLEM_TYPES
    | WORK_SOURCE_PROBLEM_TYPES
    | FLOOR_PROBLEM_TYPES
    | REQUEUE_PROBLEM_TYPES
    | RUNNER_SELFTEST_PROBLEM_TYPES
    | RUNNER_SETTINGS_PROBLEM_TYPES
    | TAKEOVER_PROBLEM_TYPES
    | TICK_PASSES_PROBLEM_TYPES
)

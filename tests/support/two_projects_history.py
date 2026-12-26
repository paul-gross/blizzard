"""What happened in the projects of a :class:`~tests.support.two_projects_world.TwoProjects`: each project's chunk has a
transcript with its derived events and event rows naming the runner, and two of its chunks have usage; beside them are
the runner's own rows, which name no chunk."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from tests.support.analytics_events_world import record_transcript, tool_turn
from tests.support.reach_seeds import seed_member_with, seed_role
from tests.support.scaffolding import hub_store_connections, runner_token
from tests.support.two_projects_world import RUNNER_ID, RUNNER_NAME, ProjectRows, TwoProjects, ok
from winter_fleet.auth_core import Permission
from winter_fleet.foundation.event_log import EventLogKind, EventLogSeverity
from winter_fleet.hub.domain.observability.analytics.derivation import EventDerivationReconciler
from winter_fleet.hub.store.internal.chunk_events_store import ChunkEventsStore
from winter_fleet.hub.store.internal.chunk_usage_store import ChunkUsageStore
from winter_fleet.hub.store.internal.runner_registry_store import RunnerRegistryStore

#: A window's opening edge before every seeded row.
SINCE = "2020-01-01T00:00:00Z"
#: A hub-written row whose message is about its chunk's own step, and one whose message may name a forge.
TOLD: EventLogKind = "hub-action-overran"
WITHHELD: EventLogKind = "forge-auth-refused"
#: A row naming the runner and no chunk, and one naming neither.
RUNNERS_OWN: EventLogKind = "credential-check"
HUBS_OWN: EventLogKind = "trace-export-failed"
#: How many files each project's transcript reads, one event each.
READS = 3


@dataclass(frozen=True)
class HistoryRows:
    """One project's history: its transcript's segment, and the tokens each of its two chunks used."""

    segment: str
    tokens: int


@dataclass(frozen=True)
class History:
    winter: HistoryRows
    blizzard: HistoryRows
    #: The headers of a member reading the fleet and its transcripts in ``winter`` alone, and of one reading both
    #: across the tenant.
    reader: dict[str, str]
    everywhere: dict[str, str]


def seed_history(world: TwoProjects) -> History:
    hub = world.hub
    rows = {
        "winter": _history(world, world.winter, tokens=100),
        "blizzard": _history(world, world.blizzard, tokens=7),
    }
    _log(world, RUNNERS_OWN, chunk=None, runner=RUNNER_ID, message=f"{RUNNER_NAME} checked its credential")
    _log(world, HUBS_OWN, chunk=None, runner=None, message="the export failed")
    registry = RunnerRegistryStore(hub_store_connections(hub.engine))
    registry.record_pause(RUNNER_ID, paused=True, at=hub.clock.now(), by="op")
    hub.resolve_hub(EventDerivationReconciler).sweep()
    role = seed_role(hub, [Permission.FLEET_VIEW, Permission.TRANSCRIPT_READ])
    return History(
        rows["winter"],
        rows["blizzard"],
        seed_member_with(hub, "reader", {world.winter.project: role}),
        seed_member_with(hub, "historian", {None: role}),
    )


def history_paths(path: str, project: ProjectRows, rows: HistoryRows) -> list[str]:
    """The history view ``path`` naming ``rows``' records, with the query it needs; empty for any other route."""
    if path == "/api/spend":
        return [f"{path}?since={SINCE}"]
    if path in ("/api/events", "/api/activity"):
        return [f"{path}?since={SINCE}"]
    if path == "/api/chunks/{chunk_id}/transcripts/{segment_id}":
        return [path.format(chunk_id=project.chunk, segment_id=rows.segment)]
    return []


def _history(world: TwoProjects, project: ProjectRows, *, tokens: int) -> HistoryRows:
    hub, label = world.hub, project.slug
    segment = f"sg_{label}"
    turns = [
        tool_turn(at, "Read", {"file_path": f"src/{label}_{at}.py"}, timestamp=f"2026-08-12T0{at}:00:00Z")
        for at in range(READS)
    ]
    record = record_transcript(project.chunk, turns=turns, segment_id=segment, node_id=f"nd_{label}")
    ok(
        hub.client.post(
            "/api/fleet/transcripts",
            json={"runner_id": RUNNER_ID, "records": [record]},
            headers={"Authorization": f"Bearer {runner_token(RUNNER_ID)}"},
        )
    )
    for chunk in (project.chunk, project.item_chunk):
        ChunkUsageStore(hub_store_connections(hub.engine), hub.clock).record_usage(
            chunk,
            node_id=f"nd_{label}",
            epoch=1,
            runner_id=RUNNER_ID,
            kind="spawn",
            model="claude-opus-4-8",
            input_tokens=tokens,
            output_tokens=0,
            cache_read_tokens=0,
            cache_create_tokens=0,
            cost_usd=None,
            at=hub.clock.now(),
        )
    _log(world, TOLD, chunk=project.chunk, runner=None, message=f"the {label} step overran")
    _log(world, WITHHELD, chunk=project.chunk, runner=RUNNER_ID, message=f"{RUNNER_NAME} was refused by the forge")
    return HistoryRows(segment, tokens)


def _log(world: TwoProjects, kind: EventLogKind, *, chunk: str | None, runner: str | None, message: str) -> None:
    clock = world.hub.clock
    ChunkEventsStore(hub_store_connections(world.hub.engine), clock).record_event(
        severity=EventLogSeverity.WARNING,
        kind=kind,
        runner_id=runner,
        chunk_id=chunk,
        lease_id=None,
        node_name=None,
        message=message,
        detail={"host": RUNNER_NAME},
        at=clock.now(),
    )
    clock.advance(timedelta(seconds=1))

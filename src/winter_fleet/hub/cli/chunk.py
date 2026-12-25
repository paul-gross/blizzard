"""``blizzard hub chunk`` — operator commands over one chunk."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import click
from pydantic import TypeAdapter

from winter_fleet.cli.get_group import GetGroup
from winter_fleet.cli.refusal import refusal_of
from winter_fleet.cli.transcript_render import SegmentContentLines, SegmentIndexLines
from winter_fleet.foundation.chunk_demand import MAX_ENVIRONMENTS_WANTED
from winter_fleet.foundation.chunk_status import TERMINAL_STATUSES
from winter_fleet.foundation.roles import dto
from winter_fleet.hub.cli.command import FleetCommand
from winter_fleet.hub.cli.context import CliContext
from winter_fleet.hub.cli.flow import flow_label, place_label
from winter_fleet.hub.cli.project_option import project_option, project_query
from winter_fleet.hub.cli.views import CHUNK_PAGE, ChunkLine, Cost, Listing, pointer_label, urgency_label
from winter_fleet.wire.chunk import (
    DEPENDENCY_WOULD_CLOSE_CYCLE,
    DEPENDENT_NOT_EDITABLE,
    NO_STANDING_DEPENDENCY,
    POINTER_ALREADY_HELD,
    PREREQUISITE_EPHEMERAL,
    ChunkDeleteResponse,
    ChunkDependencyEdgeView,
    ChunkDetail,
    ChunkEscalationView,
    ChunkIngestResponse,
    ChunkNeighborView,
    ChunkPatchResponse,
    ChunkRepositoryTargetView,
    ChunksPageView,
    ChunkSummary,
    WorkItemEntry,
    WorkItemsView,
)
from winter_fleet.wire.queue import ChunkGroupResponse
from winter_fleet.wire.transcript_segment import TranscriptSegmentContentView, TranscriptSegmentIndexView

_CHUNKS = TypeAdapter(ChunksPageView)
LEFT_OUT = "note: older finished chunks are left out; pass --all to list every chunk"
_DETAIL = TypeAdapter(ChunkDetail)
_INGESTED = TypeAdapter(ChunkIngestResponse)
_PATCHED = TypeAdapter(ChunkPatchResponse)
_SUMMARY = TypeAdapter(ChunkSummary)
_EDGE = TypeAdapter(ChunkDependencyEdgeView)
_GROUPED = TypeAdapter(ChunkGroupResponse)
_DELETED = TypeAdapter(ChunkDeleteResponse)
_WORK_ITEMS = TypeAdapter(WorkItemsView)
_SEGMENTS = TypeAdapter(TranscriptSegmentIndexView)
_SEGMENT = TypeAdapter(TranscriptSegmentContentView)


class ChunkListing(Listing):
    empty = "no chunks"

    def line(self, row: ChunkSummary) -> str:
        return ChunkLine(row, show_urgency=True, show_landing=True).line()


@dto
@dataclass(frozen=True)
class ChunkDetailLines:
    body: ChunkDetail

    def lines(self) -> Iterator[str]:
        body = self.body
        graph = body.graph_name or body.graph_id
        urgency = urgency_label(body.urgency)
        yield f"{body.chunk_id}  status={body.status}  urgency={urgency}  graph={graph}"
        if body.landed_count:
            repos = ", ".join(r.repo for r in body.landed_repos)
            yield f"  landed {body.landed_count} of {body.landing_total}" + (f": {repos}" if repos else "")
        for place in body.flow_places:
            yield f"  on {flow_label(place)} ({place.flow_id}): {place_label(place)}"
        yield f"  node: {ChunkLine(body).node}"
        # Both defaults on their own line: `chunk set` can write either, so a text-mode
        # read-back exists for both. `-` is "express no preference", not unknown.
        models = ", ".join(body.default_model) or "-"
        yield f"  default model: {models}   default effort: {body.default_effort or '-'}"
        harnesses = ", ".join(body.default_harnesses) or "-"
        yield f"  default harnesses: {harnesses}"
        yield f"  environments wanted: {body.environments_wanted}"
        if body.work_refs:
            labels = ", ".join(pointer_label(p) for p in body.work_refs)
            yield f"  pointers: {labels}"
        route = body.route
        # A done or stopped chunk can still carry a route; no runner holds it.
        if route and body.status not in TERMINAL_STATUSES:
            yield f"  runner: {route.runner_id}  environments: {len(route.environment_ids)}"
        for target in body.repository_targets:
            yield f"  {_target_line(target)}"
        if body.blocked:
            yield f"  blocked: waiting on {body.blocked.prerequisite_chunk_id}"
        prerequisites = body.neighborhood.prerequisites
        dependents = body.neighborhood.dependents
        if prerequisites:
            yield f"  prerequisites: {', '.join(_neighbor_label(n) for n in prerequisites)}"
        if dependents:
            yield f"  dependents: {', '.join(_neighbor_label(n) for n in dependents)}"
        if body.history:
            yield "  history:"
            for transition in body.history:
                origin = transition.from_node_name or transition.from_node_id or "-"
                destination = transition.to_node_name or transition.to_node_id
                reason = f" — {transition.reason}" if transition.reason else ""
                yield f"    {origin} -> {destination}{reason}"
        yield f"  cost: {Cost.of(body.cost).rendered}"
        if body.escalation:
            yield from _escalation_lines(body.escalation)


def _target_line(target: ChunkRepositoryTargetView) -> str:
    """One repository's branch for the chunk: whether it is inherited or overridden, and captured or a preview."""
    origin = "inherited" if target.inherited else "override"
    held = f"captured {target.captured_at}" if target.captured_at else "preview"
    return f"repository {target.repository_slug}: {target.base_branch} ({origin}, {held})"


def _escalation_lines(escalation: ChunkEscalationView) -> Iterator[str]:
    """The open escalation's block: its cause and detail, then the takeover command to paste,
    preferring the wrapped form."""
    yield f"  escalated: {escalation.cause or 'unknown cause'}"
    if escalation.detail:
        yield f"    detail: {escalation.detail}"
    if escalation.wrapped_takeover_command:
        yield f"    takeover: {escalation.wrapped_takeover_command}"
    elif escalation.takeover_command:
        yield f"    takeover: {escalation.takeover_command}"


def _neighbor_label(neighbor: ChunkNeighborView) -> str:
    marker = "satisfied" if neighbor.satisfied else "unsatisfied"
    return f"{neighbor.chunk_id} ({marker})"


@dto
@dataclass(frozen=True)
class MigrationIntent:
    chunk_id: str
    body: ChunkPatchResponse
    cancelled: bool

    def lines(self) -> Iterator[str]:
        if self.cancelled:
            yield f"cleared {self.chunk_id}'s standing migration intent"
            return
        intent = self.body.intended_migration
        if intent is None:
            # Shouldn't happen for a successful set, but degrade legibly rather than raise.
            yield f"{self.chunk_id}: migration intent not set"
            return
        target = intent.graph_name or intent.graph_id
        if intent.mode == "forced":
            yield f"{self.chunk_id} will migrate to {target} node {intent.node_name} at its next transition"
        else:
            yield f"{self.chunk_id} will auto-migrate to {target} at its next transition (name-matched node)"


class WorkItemListing(Listing):
    empty = "no work items"

    def line(self, row: WorkItemEntry) -> str:
        label = pointer_label(row)
        if row.error:
            return f"{label}: error — {row.error}"
        return f"{label}: {row.title or '(no title)'}"


@click.group("chunk", cls=GetGroup)
def chunk_group() -> None:
    """Create, inspect, edit, and move chunks."""


@chunk_group.command("list", cls=FleetCommand)
@click.option(
    "--all", "everything", is_flag=True, default=False, help="List every chunk, finished ones of any age included."
)
@project_option(required_by_hub=False)
def chunk_list(cli: CliContext, everything: bool, project: str | None) -> None:
    """List chunks with each one's status.

    Lists what the board shows: every unfinished chunk, every chunk finished in the last 48 hours, and at least the 10
    most recently finished. Older finished chunks are left out unless --all."""
    params = project_query(project) | ({} if everything else {"board_window": "true"})
    windowed: list[bool] = []
    pairs = cli.get_all(
        "/api/chunks",
        "GET /chunks",
        page=_CHUNKS,
        rows=lambda p: p.chunks,
        key="chunks",
        params=params,
        limit=CHUNK_PAGE,
        on_page=lambda p: windowed.append(p.board_done_policy is not None),
    )
    cli.show([raw for raw, _ in pairs], ChunkListing([row for _, row in pairs]))
    # An answer naming no policy listed every chunk: nothing was left out.
    if any(windowed) and not cli.as_json:
        click.echo(LEFT_OUT, err=True)


@chunk_group.command("get", cls=FleetCommand)
@click.argument("chunk_id")
def chunk_show(cli: CliContext, chunk_id: str) -> None:
    """Show one chunk: status, current node, holding runner, pointers, dependencies, and cost."""
    resp = cli.get(f"/api/chunks/{chunk_id}", "GET /chunks/{id}")
    raw, detail = cli.decode(resp, _DETAIL, "GET /chunks/{id}")
    cli.show(raw, ChunkDetailLines(detail))


class Pointer(click.ParamType[str]):
    """One ``ingest`` argument as typed, bound to the token the hub is handed. The CLI carries no
    pointer grammar of its own, so a token travels through verbatim — bar a deprecated prefix."""

    name = "pointer"

    def convert(self, value: str, param: click.Parameter | None, ctx: click.Context | None) -> str:
        if not value.startswith("github:"):
            return value
        rest = value[len("github:") :]
        click.echo(
            f"warning: the 'github:' pointer prefix is deprecated (in {value!r}) — resolving {rest!r} on its own",
            err=True,
        )
        return rest


@chunk_group.command("ingest", cls=FleetCommand)
@click.argument("pointers", nargs=-1, required=True, type=Pointer())
@click.option(
    "--project",
    "project",
    default=None,
    metavar="PROJECT",
    help="The project to mint the chunk in, by id or slug. Without it, the project the pointers' work sources are "
    "linked to; needed when they name none or disagree.",
)
@click.option(
    "--urgency",
    "urgency",
    default=None,
    metavar="URGENCY",
    help="The urgency the minted chunk takes, by id or slug (default: the tenant's default urgency).",
)
def chunk_ingest(cli: CliContext, pointers: tuple[str, ...], project: str | None, urgency: str | None) -> None:
    """Ingest work items by token, minting a chunk.

    Each POINTER is ``source:ref``, ``source#ref``, or a work item URL; a batch mints one chunk. Refused for an
    unclaimed token, an unlinked source, a pointer another chunk holds, or an --urgency naming no live urgency."""
    tokens = list(pointers)
    request: dict[str, object] = {"tokens": tokens}
    if project is not None:
        request["project"] = project
    if urgency is not None:
        request["urgency"] = urgency
    resp = cli.send("post", "/api/chunks", json_body=request)
    refusal = refusal_of(resp)
    if refusal.type == POINTER_ALREADY_HELD:
        conflict = refusal.members
        raise click.ClickException(
            f"pointer {pointer_label(conflict)} already held by chunk {conflict.get('existing_chunk_id')}"
        )
    cli.check(resp, "POST /chunks")
    raw, body = cli.decode(resp, _INGESTED, "POST /chunks")
    cli.show_lines(raw, f"ingested {len(tokens)} pointer(s) → chunk {body.chunk_id}")


@chunk_group.command("set", cls=FleetCommand)
@click.argument("chunk_id")
@click.option(
    "--graph",
    "graph_id",
    default=None,
    help="Repin CHUNK's workflow graph to this graph id. Legal only while CHUNK has never moved.",
)
@click.option(
    "--default-model",
    "default_model",
    multiple=True,
    help=(
        "Repin CHUNK's default model preference. Repeatable and ORDERED — the first entry "
        "that resolves at session mint wins. An entry is a `blizzard:` tier alias "
        "(frontier/advanced/basic) or a harness-native model name."
    ),
)
@click.option("--default-effort", "default_effort", default=None, help="Repin CHUNK's default effort.")
@click.option(
    "--environments-wanted",
    type=click.IntRange(min=1, max=MAX_ENVIRONMENTS_WANTED),
    default=None,
    help="Set CHUNK's environment demand.",
)
@click.option(
    "--default-harnesses",
    "default_harnesses",
    multiple=True,
    help=(
        "Repin CHUNK's default harness preference. Repeatable and ORDERED — the first entry "
        "that resolves at session mint wins."
    ),
)
@click.option(
    "--urgency",
    "urgency",
    default=None,
    metavar="URGENCY",
    help="Set CHUNK's urgency, by id or slug. Leaves its place in its list where it was.",
)
def chunk_set(
    cli: CliContext,
    chunk_id: str,
    graph_id: str | None,
    default_model: tuple[str, ...],
    default_effort: str | None,
    default_harnesses: tuple[str, ...],
    urgency: str | None,
    environments_wanted: int | None,
) -> None:
    """Repin CHUNK's graph, defaults, environment demand, and/or urgency in one call.

    The fields apply together or not at all. Defaults and environment demand are refused once CHUNK is claimed,
    ``--graph`` once it is claimed or off its first node, ``--urgency`` once it is done or stopped or naming no live
    urgency."""
    if (
        graph_id is None
        and not default_model
        and default_effort is None
        and not default_harnesses
        and urgency is None
        and environments_wanted is None
    ):
        raise click.UsageError(
            "at least one of --graph/--default-model/--default-effort/--default-harnesses/"
            "--urgency/--environments-wanted is required"
        )
    body: dict[str, object] = {}
    if environments_wanted is not None:
        body["environments_wanted"] = environments_wanted
    if graph_id is not None:
        body["graph_id"] = graph_id
    if default_model:
        body["default_model"] = list(default_model)
    if default_effort is not None:
        body["default_effort"] = default_effort
    if default_harnesses:
        body["default_harnesses"] = list(default_harnesses)
    if urgency is not None:
        body["urgency"] = urgency
    resp = cli.patch(
        f"/api/chunks/{chunk_id}",
        "PATCH /chunks/{id}",
        json_body=body,
    )
    raw, view = cli.decode(resp, _PATCHED, "PATCH /chunks/{id}")
    parts: list[str] = []
    if environments_wanted is not None:
        parts.append(f"environments wanted → {view.environments_wanted}")
    if graph_id is not None:
        parts.append(f"graph → {view.graph_id}")
    if default_model:
        parts.append(f"default model → {', '.join(view.default_model) or '-'}")
    if default_effort is not None:
        parts.append(f"default effort → {view.default_effort or '-'}")
    if default_harnesses:
        parts.append(f"default harnesses → {', '.join(view.default_harnesses) or '-'}")
    if urgency is not None:
        parts.append(f"urgency → {urgency_label(view.urgency)}")
    cli.show_lines(raw, f"{chunk_id}: {', '.join(parts)}")


@chunk_group.command("promote", cls=FleetCommand)
@click.argument("chunk_id")
@click.option("--after", "after", default=None, help="Land right after this ready chunk; default is the queue tail.")
def chunk_promote(cli: CliContext, chunk_id: str, after: str | None) -> None:
    """Promote a not-ready CHUNK to ready so a runner may claim it.

    Promoting an already-ready chunk changes nothing. Refused when CHUNK is done or
    stopped, or ``--after`` names a chunk outside the ready queue or CHUNK itself."""
    resp = cli.post(
        f"/api/chunks/{chunk_id}/promote",
        "POST /chunks/{id}/promote",
        json_body={"after_chunk_id": after} if after is not None else None,
    )
    cli.finish(
        resp,
        f"promoted {chunk_id} — now ready for a runner to claim",
        "POST /chunks/{id}/promote",
        answer=_SUMMARY,
    )


@chunk_group.command("demote", cls=FleetCommand)
@click.argument("chunk_id")
@click.option(
    "--after", "after", default=None, help="Land right after this backlog chunk; default is the backlog tail."
)
def chunk_demote(cli: CliContext, chunk_id: str, after: str | None) -> None:
    """Demote a ready CHUNK back to not-ready, keeping its id, history, edges, pin, and defaults.

    Demoting a chunk that is not ready changes nothing. Refused when CHUNK is claimed,
    delivering, waiting on a human, or ended, or ``--after`` names a chunk outside the
    backlog or CHUNK itself. Detach a claimed chunk first."""
    resp = cli.post(
        f"/api/chunks/{chunk_id}/demote",
        "POST /chunks/{id}/demote",
        json_body={"after_chunk_id": after} if after is not None else None,
    )
    cli.finish(
        resp,
        f"demoted {chunk_id} — back to not ready",
        "POST /chunks/{id}/demote",
        answer=_SUMMARY,
    )


@chunk_group.command("pause", cls=FleetCommand)
@click.argument("chunk_id")
def chunk_pause(cli: CliContext, chunk_id: str) -> None:
    """Pause CHUNK — hold it where it stands until resumed.

    A runner holding the chunk parks its worker after a brief grace period, keeping the claim; an
    unclaimed chunk is held out of the queue. Refused when the chunk is done, stopped, or
    delivering."""
    resp = cli.post(
        f"/api/chunks/{chunk_id}/pause",
        "POST /chunks/{id}/pause",
        json_body={},
    )
    cli.finish(
        resp,
        f"paused {chunk_id} — a runner holding it parks its worker after a brief grace period, "
        "keeping the claim; an unclaimed chunk stays out of the queue",
        "POST /chunks/{id}/pause",
        answer=_SUMMARY,
    )


@chunk_group.command("resume", cls=FleetCommand)
@click.argument("chunk_id")
def chunk_resume(cli: CliContext, chunk_id: str) -> None:
    """Resume a paused CHUNK — clear the pause.

    A held chunk continues from its current node; an unclaimed one rejoins the queue.
    Resuming an unpaused chunk changes nothing; refused only when the chunk is unknown."""
    resp = cli.post(
        f"/api/chunks/{chunk_id}/resume",
        "POST /chunks/{id}/resume",
        json_body={},
    )
    cli.finish(
        resp,
        f"resumed {chunk_id} — the pause is cleared; a held chunk continues from its current node, "
        "an unclaimed one rejoins the queue",
        "POST /chunks/{id}/resume",
        answer=_SUMMARY,
    )


@chunk_group.command("detach", cls=FleetCommand)
@click.argument("chunk_id")
def chunk_detach(cli: CliContext, chunk_id: str) -> None:
    """Forcibly release CHUNK from its runner.

    The runner's claim is removed and the chunk stays at its current node; its status re-derives
    from its remaining facts, ready only when nothing else holds it. Refused when nothing holds the
    chunk — a stopped or done chunk is held by nothing."""
    resp = cli.post(
        f"/api/chunks/{chunk_id}/detach",
        "POST /chunks/{id}/detach",
    )
    cli.finish(
        resp,
        f"detached {chunk_id} — claim removed, still at its current node; status re-derives from its remaining facts",
        "POST /chunks/{id}/detach",
        answer=_SUMMARY,
    )


@chunk_group.command("depend", cls=FleetCommand)
@click.argument("chunk_id")
@click.argument("prerequisite_chunk_id")
def chunk_depend(cli: CliContext, chunk_id: str, prerequisite_chunk_id: str) -> None:
    """Declare that CHUNK_ID depends on PREREQUISITE_CHUNK_ID.

    CHUNK_ID waits until PREREQUISITE_CHUNK_ID is done. Declaring an existing
    dependency changes nothing. Refused when CHUNK_ID can no longer be edited, the dependency
    would close a cycle, or the prerequisite is ephemeral."""
    resp = cli.send(
        "post",
        f"/api/chunks/{chunk_id}/dependencies",
        json_body={"prerequisite_chunk_id": prerequisite_chunk_id},
    )
    refusal = refusal_of(resp)
    kind = refusal.type
    body = refusal.members
    if kind == DEPENDENT_NOT_EDITABLE:
        raise click.ClickException(
            f"{body['chunk_id']} is not editable at status {body['status']} — cannot declare a dependency"
        )
    if kind == DEPENDENCY_WOULD_CLOSE_CYCLE:
        raise click.ClickException(
            f"declaring {body['dependent_chunk_id']} → {body['prerequisite_chunk_id']} "
            "would close a cycle in the standing dependency graph"
        )
    if kind == PREREQUISITE_EPHEMERAL:
        raise click.ClickException(f"{body['chunk_id']} is ephemeral and cannot be named as a prerequisite")
    cli.check(
        resp,
        "POST /chunks/{id}/dependencies",
    )
    cli.finish(
        resp,
        f"{chunk_id} now depends on {prerequisite_chunk_id}",
        "POST /chunks/{id}/dependencies",
        answer=_EDGE,
    )


@chunk_group.command("release-dependency", cls=FleetCommand)
@click.argument("chunk_id")
@click.argument("prerequisite_chunk_id")
def chunk_release_dependency(cli: CliContext, chunk_id: str, prerequisite_chunk_id: str) -> None:
    """Release CHUNK_ID's standing dependency on PREREQUISITE_CHUNK_ID.

    Refused when CHUNK_ID has no such dependency."""
    resp = cli.send(
        "post",
        f"/api/chunks/{chunk_id}/dependencies/release",
        json_body={"prerequisite_chunk_id": prerequisite_chunk_id},
    )
    refusal = refusal_of(resp)
    if refusal.type == NO_STANDING_DEPENDENCY:
        body = refusal.members
        raise click.ClickException(
            f"no standing dependency from {body['dependent_chunk_id']} to {body['prerequisite_chunk_id']}"
        )
    cli.check(resp, "POST /chunks/{id}/dependencies/release")
    cli.finish(
        resp,
        f"released {chunk_id}'s dependency on {prerequisite_chunk_id}",
        "POST /chunks/{id}/dependencies/release",
        answer=_EDGE,
    )


@chunk_group.command("requeue", cls=FleetCommand)
@click.argument("chunk_id")
@click.option("--note", default=None, help="A note binding every later session on the chunk, as an answer does.")
def chunk_requeue(cli: CliContext, chunk_id: str, note: str | None) -> None:
    """Close CHUNK's open escalation and requeue it at its current node.

    CHUNK returns to the queue. At a graph-declared human gate it waits on a decision instead, opening a new one
    unless the visit has one still unused. A decision resolved to escalate is used up; one resolved to another
    choice and not yet carried out sends CHUNK to the queue. Refused when CHUNK has no open escalation."""
    resp = cli.post(
        f"/api/chunks/{chunk_id}/requeues",
        "POST /chunks/{id}/requeues",
        json_body={"note": note} if note is not None else None,
    )
    cli.finish(
        resp,
        f"requeued {chunk_id} at its current node",
        "POST /chunks/{id}/requeues",
        answer=_SUMMARY,
    )


@chunk_group.command("stop", cls=FleetCommand)
@click.argument("chunk_id")
def chunk_stop(cli: CliContext, chunk_id: str) -> None:
    """Terminally abandon CHUNK — the operator's last-resort verb.

    CHUNK becomes ``stopped`` and is never offered to a runner again; its runner is
    released and any open escalation closed. Refused when CHUNK is already done or
    stopped. There is no ``un-stop``."""
    resp = cli.post(
        f"/api/chunks/{chunk_id}/stop",
        "POST /chunks/{id}/stop",
        json_body={},
    )
    cli.finish(
        resp,
        f"stopped {chunk_id} — terminally abandoned, its route (if any) released",
        "POST /chunks/{id}/stop",
        answer=_SUMMARY,
    )


@chunk_group.command("done", cls=FleetCommand)
@click.argument("chunk_id")
def chunk_done(cli: CliContext, chunk_id: str) -> None:
    """Mark CHUNK done from any status, including ``stopped``.

    Its runner is released, it leaves the delivery lines it waits in, and its work items
    become eligible for closure. Completing a done chunk changes nothing."""
    resp = cli.post(
        f"/api/chunks/{chunk_id}/complete",
        "POST /chunks/{id}/complete",
        json_body={},
    )
    cli.finish(
        resp,
        f"completed {chunk_id} — done, its route (if any) released",
        "POST /chunks/{id}/complete",
        answer=_SUMMARY,
    )


@chunk_group.command("restart", cls=FleetCommand)
@click.argument("chunk_id")
@click.option(
    "--to-graph",
    default=None,
    help="Move CHUNK onto this graph as part of the same move — a graph id, or a name resolved to the "
    "newest enabled mint of it. Omit to restart CHUNK where it stands; naming its own pin is refused.",
)
@click.option(
    "--node",
    default=None,
    help="Node name to force CHUNK onto, on --to-graph's graph when one is given and CHUNK's own "
    "otherwise. Omit for its current node's name, or that graph's entry node if CHUNK has never moved.",
)
@click.option("--note", default=None, help="A note binding every later session on the chunk, as an answer does.")
def chunk_restart(cli: CliContext, chunk_id: str, to_graph: str | None, node: str | None, note: str | None) -> None:
    """Force CHUNK onto a node now, on a freshly minted session.

    The move has happened when the command returns: the running worker is stopped and the chunk
    re-enters at the node, where ``migrate`` only takes effect at the next transition. Refused when
    CHUNK is done or stopped, the node is not on the graph, or ``--to-graph`` names CHUNK's own
    graph or a retired one."""
    resp = cli.post(
        f"/api/chunks/{chunk_id}/restart",
        "POST /chunks/{id}/restart",
        json_body={"node": node, "to_graph": to_graph, **({"note": note} if note is not None else {})},
    )
    raw, restarted = cli.decode(resp, _SUMMARY, "POST /chunks/{id}/restart")
    landed = restarted.current_node_name or node or "its current node"
    onto = f" on graph `{to_graph}`" if to_graph is not None else ""
    cli.show_lines(raw, f"restarted {chunk_id} at `{landed}`{onto} — re-entering on a fresh session")


@chunk_group.command("migrate", cls=FleetCommand)
@click.argument("chunk_id")
@click.option("--to-graph", default=None, help="Migration target — a graph id or name. Required unless --cancel.")
@click.option(
    "--node",
    default=None,
    help="Force landing on this node name on the target graph (forced mode). Omit for auto (name-matched).",
)
@click.option("--cancel", is_flag=True, default=False, help="Clear the chunk's standing migration intent.")
def chunk_migrate(cli: CliContext, chunk_id: str, to_graph: str | None, node: str | None, cancel: bool) -> None:
    """Set, overwrite, or clear CHUNK's standing migration intent.

    ``--node`` present selects ``forced``, absent selects ``auto``; ``--cancel`` clears
    a standing intent and conflicts with ``--to-graph``/``--node``. The intent is consulted
    at the chunk's next transition."""
    if cancel and (to_graph is not None or node is not None):
        raise click.UsageError("--cancel cannot be combined with --to-graph/--node")
    if not cancel and to_graph is None:
        raise click.UsageError("--to-graph is required unless --cancel")

    if cancel:
        body: dict[str, object] = {"intended_migration": None}
    else:
        assert to_graph is not None, "checked above: --to-graph is required unless --cancel"
        intended: dict[str, str] = {"to_graph": to_graph}
        if node is not None:
            intended["node"] = node
        body = {"intended_migration": intended}

    resp = cli.patch(
        f"/api/chunks/{chunk_id}",
        "PATCH /chunks/{id}",
        json_body=body,
    )

    raw, patched = cli.decode(resp, _PATCHED, "PATCH /chunks/{id}")
    cli.show(raw, MigrationIntent(chunk_id, patched, cancelled=cancel))


@chunk_group.command("group", cls=FleetCommand)
@click.argument("chunk_id")
@click.argument("merge_ids", nargs=-1, required=True)
def chunk_group_cmd(cli: CliContext, chunk_id: str, merge_ids: tuple[str, ...]) -> None:
    """Merge MERGE_IDS into CHUNK_ID, which keeps its own status and gains their work items
    and dependencies.

    Refused when any named chunk is claimed or finished, belongs to another project than
    CHUNK_ID, or the merged dependencies would close a cycle."""
    resp = cli.post(
        f"/api/chunks/{chunk_id}/group",
        "POST /chunks/{id}/group",
        json_body={"merge_chunk_ids": list(merge_ids)},
    )
    raw, grouped = cli.decode(resp, _GROUPED, "POST /chunks/{id}/group")
    merged = ", ".join(grouped.merged_chunk_ids) or "none"
    cli.show_lines(raw, f"grouped into {grouped.chunk_id} (merged: {merged})")


@chunk_group.command("delete", cls=FleetCommand)
@click.argument("chunk_id")
@click.option("--yes", is_flag=True, default=False, help="Skip the confirmation prompt.")
def chunk_delete(cli: CliContext, chunk_id: str, yes: bool) -> None:
    """Delete CHUNK, withdrawing every open hub item it holds.

    Irreversible, so confirms first unless ``--yes``. Refused when CHUNK is claimed, done or
    stopped, or a prerequisite of another chunk, which the refusal names."""
    if not yes and not click.confirm(f"delete {chunk_id}? this withdraws its hub item(s) too"):
        raise click.Abort()
    resp = cli.delete(
        f"/api/chunks/{chunk_id}",
        "DELETE /chunks/{id}",
        json_body={},
    )
    cli.finish(
        resp,
        f"deleted {chunk_id} — its hub item(s), if any, withdrawn",
        "DELETE /chunks/{id}",
        answer=_DELETED,
    )


@dataclass(frozen=True)
class WorkItems:
    """One chunk's work items, read and rendered, as a callable body shareable across verbs
    that cannot reach each other through ``Context.invoke``."""

    cli: CliContext
    chunk_id: str

    def show(self) -> None:
        resp = self.cli.get(
            f"/api/chunks/{self.chunk_id}/work-items",
            "GET /chunks/{id}/work-items",
        )
        raw, body = self.cli.decode(resp, _WORK_ITEMS, "GET /chunks/{id}/work-items")
        self.cli.show(raw, WorkItemListing(body.items))


@chunk_group.command("work-items", cls=FleetCommand)
@click.argument("chunk_id")
def chunk_work_items(cli: CliContext, chunk_id: str) -> None:
    """Show CHUNK's work items as their sources report them, one entry per pointer.

    An item its source fails to fetch shows that error in its own entry; the rest still list."""
    WorkItems(cli, chunk_id).show()


@chunk_group.group("transcript", cls=GetGroup)
def chunk_transcript_group() -> None:
    """Read a chunk's recorded session transcript, as the board shows it."""


@chunk_transcript_group.command("list", cls=FleetCommand)
@click.argument("chunk_id")
def chunk_transcript_list(cli: CliContext, chunk_id: str) -> None:
    """List CHUNK_ID's transcript segments — id, node, epoch, turn range, whether it is closed or cut short, and size.

    A chunk no worker has run lists none. Pass a segment id to `transcript get` to read it."""
    resp = cli.get(f"/api/chunks/{chunk_id}/transcripts", "GET /chunks/{id}/transcripts")
    raw, body = cli.decode(resp, _SEGMENTS, "GET /chunks/{id}/transcripts")
    cli.show(raw, SegmentIndexLines(body))


@chunk_transcript_group.command("get", cls=FleetCommand)
@click.argument("chunk_id")
@click.argument("segment_id")
def chunk_transcript_get(cli: CliContext, chunk_id: str, segment_id: str) -> None:
    """Show SEGMENT_ID of CHUNK_ID, turn by turn: each turn's time and kind, a tool turn's name, input and output,
    a subagent's turns indented under the call that spawned it.

    Under --json, the segment as the hub stores it."""
    resp = cli.get(f"/api/chunks/{chunk_id}/transcripts/{segment_id}", "GET /chunks/{id}/transcripts/{segment_id}")
    raw, body = cli.decode(resp, _SEGMENT, "GET /chunks/{id}/transcripts/{segment_id}")
    cli.show(raw, SegmentContentLines(body))


@chunk_group.command("pm", hidden=True, cls=FleetCommand)
@click.argument("chunk_id")
def chunk_pm(cli: CliContext, chunk_id: str) -> None:
    """Deprecated alias for ``blizzard hub chunk work-items``."""
    click.echo(
        "warning: `blizzard hub chunk pm` is deprecated — use `blizzard hub chunk work-items`",
        err=True,
    )
    WorkItems(cli, chunk_id).show()

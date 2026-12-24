import { type ChunkCardBlocked, workLines } from 'fleet/chunk-card';
import {
  DONE_LANE,
  HUMAN_COLUMN,
  UNKNOWN_LANE,
  domainChunkLane,
  compactRef,
  runnerBoardParts,
  type RunnerBoardParts,
  type LaneStatus,
  type UrgencyReference,
} from 'fleet/core';
import type { BoardChunk } from '../../core/chunks.model';
import type { GraphProgressNode } from '../../core/chunks.domain';
import { chunkBlocked } from '../board-card/board-card-view.model';
import type { BoardQuestion } from '../questions/questions.domain';
import type { BoardDecision } from '../gates/gates.domain';
import type { BoardWorkItems } from '../../core/work-items/board-work-items.domain';
import type { GlanceRunner } from '../../core/runners.domain';

import type { RowWork, Vitals } from './glance-view';

/** The runners that count toward runners-up: a retired runner has left the fleet, and a never-connected
 * one (added but never started) has not joined it yet — neither reads as down. */
export function liveRunners(runners: readonly GlanceRunner[]): readonly GlanceRunner[] {
  return runners.filter((runner) => !runner.retired && runner.connection !== 'never_connected');
}

/** A chunk's work items as its row names them — the board card's own `workLines`, so a glance row and a
 * card agree on what a chunk is. */
function rowWork(chunk: BoardChunk | undefined, workItems: ReadonlyMap<string, BoardWorkItems>): RowWork {
  if (chunk === undefined) return { lines: [], itemsRead: true };
  const view = workItems.get(chunk.chunk_id);
  return { lines: workLines(chunk.work_refs ?? [], view), itemsRead: view !== undefined };
}

/** The vitals strip, counted off the mobile list: what needs a person, what is moving, what is queued, what
 * completed, and the registry's online fraction. */
export function glanceVitals(runners: readonly GlanceRunner[], list: GlanceListGroups): Vitals {
  const online = runners.filter((runner) => runner.online).length;
  return {
    needsYou: filterGlanceRows(list, 'needs').length,
    running: filterGlanceRows(list, 'running').length,
    ready: filterGlanceRows(list, 'ready').length,
    done: filterGlanceRows(list, 'done').length,
    runnersUpLabel: `${online}/${runners.length}`,
  };
}

/** One card of the mobile list — a chunk read the way the desktop list row reads it. */
export interface GlanceRow extends RowWork {
  readonly chunkId: string;
  readonly shortId: string;
  /** The board lane it sits in — the card's icon. */
  readonly lane: string;
  readonly status: string;
  readonly laneStatus: LaneStatus;
  /** `paused` or `stopped`, which the icon alone cannot tell from its lane on a touch screen; else `null`. */
  readonly statusWord: string | null;
  readonly node: string;
  /** The raw `nd_` id of the node it stands on, `''` when none. */
  readonly nodeId: string;
  readonly terminal: boolean;
  readonly urgency?: UrgencyReference | null;
  /** The mint of the graph the chunk is pinned to. */
  readonly graphId: string;
  /** The chunk's graph's name, `null` when unresolvable. */
  readonly graphName: string | null;
  /** The chunk's progress through its graph — the strip its card carries. */
  readonly graphProgress: readonly GraphProgressNode[];
  /** The holding runner's host and name, or `null` when none holds it. */
  readonly runner: (RunnerBoardParts & { readonly id: string }) | null;
  readonly gated: boolean;
  readonly blocked?: ChunkCardBlocked | null;
  /** An open ask's question, shown under the card. */
  readonly ask: string | null;
  readonly costUsd: number;
  readonly costPartial: boolean;
  readonly estimatedCostUsd: number | null;
  /** The chunk's project palette color, which tints the card as it does a desktop card; `null` untinted. */
  readonly projectColor: string | null;
  /** The chunk's completion instant, from `ChunkSummary.completed_at` — null outside the done lane. */
  readonly completedAt: string | null;
}

/** The mobile list in render order: attention and work in flight, then READY over BACKLOG, then done. */
export interface GlanceListGroups {
  readonly live: readonly GlanceRow[];
  readonly ready: readonly GlanceRow[];
  readonly backlog: readonly GlanceRow[];
  readonly done: readonly GlanceRow[];
}

/** `order`'s order as a rank lookup; an unranked chunk sorts last, keeping its own relative order. */
function byRank<T extends { readonly chunkId: string }>(rows: T[], order: readonly { readonly chunk_id: string }[]): T[] {
  const rank = new Map(order.map((entry, index) => [entry.chunk_id, index]));
  const of = (row: T): number => rank.get(row.chunkId) ?? Number.POSITIVE_INFINITY;
  return rows.sort((a, b) => (of(a) === of(b) ? 0 : of(a) < of(b) ? -1 : 1));
}

/** Every chunk as a mobile list card, grouped and ordered as the desktop list orders its rows: READY by the
 * hub's queue, BACKLOG by its backlog. */
export function glanceListGroups(
  chunks: readonly BoardChunk[],
  questions: readonly BoardQuestion[],
  decisions: readonly BoardDecision[],
  readyOrder: readonly { readonly chunk_id: string }[],
  backlogOrder: readonly { readonly chunk_id: string }[],
  runnerHosts: ReadonlyMap<string, string>,
  projectColors: ReadonlyMap<string, string> | null,
  workItems: ReadonlyMap<string, BoardWorkItems>,
): GlanceListGroups {
  const asks = new Map(questions.map((question) => [question.chunk_id, question.question]));
  const gated = new Set(decisions.map((decision) => decision.chunk_id));
  const statusById = new Map(chunks.map((chunk) => [chunk.chunk_id, chunk.status]));
  const byLane = new Map<string, GlanceRow[]>();
  const doneAt = new Map<string, number>();
  for (const chunk of chunks) {
    const lane = domainChunkLane({ status: chunk.laneStatus, terminal: chunk.terminal });
    const row: GlanceRow = {
      chunkId: chunk.chunk_id,
      shortId: compactRef(chunk.chunk_id),
      lane,
      status: chunk.status,
      laneStatus: chunk.laneStatus,
      statusWord: chunk.status === 'paused' || chunk.status === 'stopped' ? chunk.status : null,
      node: chunk.current_node_name ?? chunk.current_node_id ?? '—',
      nodeId: chunk.current_node_id ?? '',
      terminal: chunk.terminal ?? false,
      urgency: chunk.urgency,
      graphId: chunk.graph_id,
      graphName: chunk.graph_name,
      graphProgress: chunk.graphProgress,
      runner: chunk.runner_id ? { id: chunk.runner_id, ...runnerBoardParts(chunk.runner_id, chunk.runner_name, runnerHosts.get(chunk.runner_id) ?? null) } : null,
      gated: gated.has(chunk.chunk_id),
      blocked: chunkBlocked(chunk.blocked, statusById),
      ask: asks.get(chunk.chunk_id) ?? null,
      ...rowWork(chunk, workItems),
      costUsd: chunk.cost?.cost_usd ?? 0,
      costPartial: chunk.cost?.cost_partial ?? false,
      estimatedCostUsd: chunk.cost?.estimated_cost_usd ?? null,
      projectColor: projectColors?.get(chunk.project_id ?? '') ?? null,
      completedAt: lane === DONE_LANE ? (chunk.completed_at ?? null) : null,
    };
    if (lane === DONE_LANE) {
      const ms = Date.parse(chunk.completed_at ?? '');
      doneAt.set(chunk.chunk_id, Number.isNaN(ms) ? Number.NEGATIVE_INFINITY : ms);
    }
    byLane.set(lane, [...(byLane.get(lane) ?? []), row]);
  }
  const lane = (key: string): GlanceRow[] => byLane.get(key) ?? [];
  return {
    live: [...lane('needs'), ...lane('waiting'), ...lane('running'), ...lane(UNKNOWN_LANE)],
    ready: byRank(lane('ready'), readyOrder),
    backlog: byRank(lane('notready'), backlogOrder),
    done: lane(DONE_LANE).sort((a, b) => {
      const left = doneAt.get(a.chunkId)!;
      const right = doneAt.get(b.chunkId)!;
      return left === right ? 0 : left > right ? -1 : 1;
    }),
  };
}

/** A vital the mobile list can be narrowed to. */
export type GlanceFilter = 'needs' | 'running' | 'ready' | 'done';

/** The cards one vital counts — the same rows {@link glanceVitals} counts for it, in list order. */
export function filterGlanceRows(list: GlanceListGroups, filter: GlanceFilter | null): readonly GlanceRow[] {
  switch (filter) {
    case 'needs':
      return list.live.filter((row) => HUMAN_COLUMN.lanes.includes(row.lane));
    case 'running':
      return list.live.filter((row) => row.lane === 'running');
    case 'ready':
      return list.ready;
    case 'done':
      return list.done;
    default:
      return [];
  }
}

import type { Tone } from '../kit/tone';
import { openLookup } from './open-lookup';
import { type Open, openWord } from './open-vocabulary.domain';

/** Status vocabulary owned by the board, with the raw spelling retained for unknown values. */
export type KnownLaneStatus = 'not_ready' | 'ready' | 'running' | 'delivering' | 'waiting_on_human' | 'needs_human' | 'paused' | 'stopped' | 'done';
export type LaneStatus = Open<KnownLaneStatus>;
export interface LaneChunk { readonly status: LaneStatus; readonly terminal?: boolean; }
export interface LaneCounts { readonly statuses: Readonly<Record<KnownLaneStatus, number>>; readonly terminal: number; readonly total: number; }

/** The board's lanes, left → right: the backlog, the ready queue, the two lanes waiting on a human, then running → done. */
export interface Lane {
  readonly key: string;
  /** The board column's engraved heading. */
  readonly label: string;
  /** The titlebar stat cell's label — the same lane, named for a count rather than a column. */
  readonly headerLabel: string;
}

export const LANES: readonly Lane[] = [
  { key: 'notready', label: 'BACKLOG', headerLabel: 'Backlog' },
  { key: 'ready', label: 'READY', headerLabel: 'Ready' },
  { key: 'waiting', label: 'WAIT/HUMAN', headerLabel: 'Waiting' },
  { key: 'needs', label: 'NEEDS HUMAN', headerLabel: 'Needs human' },
  { key: 'running', label: 'RUNNING', headerLabel: 'Running' },
  { key: 'done', label: 'DONE', headerLabel: 'Done' },
];

/**
 * A board column: one or more {@link LANES} drawn as a single column. The human-attention lanes
 * share one column; every other lane is its own. It sits beside {@link LANES} rather than
 * replacing it, because lane placement ({@link STATUS_LANE}, {@link laneCounts}) stays per lane.
 */
export interface LaneColumn {
  /** The column's key — its first member lane's. */
  readonly key: string;
  /** The column's engraved heading. */
  readonly label: string;
  /** The titlebar stat cell's label. */
  readonly headerLabel: string;
  /** The lane keys the column holds, in the order its cards read. */
  readonly lanes: readonly string[];
}

/** The column holding the lanes that want a person: NEEDS HUMAN and WAIT/HUMAN. */
export const HUMAN_COLUMN: LaneColumn = { key: 'needs', label: 'HUMAN ATTENTION', headerLabel: 'Human', lanes: ['needs', 'waiting'] };

/** The board's columns, left → right: {@link LANES} with WAIT/HUMAN folded into the human column. */
export const LANE_COLUMNS: readonly LaneColumn[] = [
  { key: 'notready', label: 'BACKLOG', headerLabel: 'Backlog', lanes: ['notready'] },
  { key: 'ready', label: 'READY', headerLabel: 'Ready', lanes: ['ready'] },
  HUMAN_COLUMN,
  { key: 'running', label: 'RUNNING', headerLabel: 'Running', lanes: ['running'] },
  { key: 'done', label: 'DONE', headerLabel: 'Done', lanes: ['done'] },
];

/** A column's count: the sum of its member lanes' counts in `perLane`, a lane it omits counting zero. */
export function columnCount(column: LaneColumn, perLane: ReadonlyMap<string, number>): number {
  return column.lanes.reduce((sum, lane) => sum + (perLane.get(lane) ?? 0), 0);
}

/** The DONE lane's key — where every chunk the hub flags `terminal` sits. */
export const DONE_LANE = 'done';

/** The key of the lane a chunk sits in when this build does not know its status. */
export const UNKNOWN_LANE = 'unknown';

/**
 * The lane for chunks whose status this build does not know, or `null` when none does. It sits
 * beside {@link LANES} rather than in it: the board shows it only while such a chunk is on it,
 * headed with the raw statuses, and the titlebar gives it no stat cell — `ChunkCountsView`
 * carries no count for a status this build cannot name.
 */
export function unknownLane(chunks: readonly LaneChunk[]): Lane | null {
  const raw = [...new Set(chunks.filter((chunk) => chunkLane(chunk) === UNKNOWN_LANE).map((chunk) => openWord(chunk.status)))];
  if (raw.length === 0) return null;
  const label = raw.join(' · ');
  return { key: UNKNOWN_LANE, label, headerLabel: label };
}

/**
 * Every chunk status folded onto its board lane. DONE membership is the hub's `terminal`
 * flag, read by {@link chunkLane} and {@link laneCounts}; the `stopped` and `done` entries
 * only place a summary that omits the optional `terminal` wire field. The table stays total
 * over the domain status vocabulary so a new status fails to compile here until it is placed;
 * a status a newer hub sends before then lands in {@link UNKNOWN_LANE}.
 *
 * The transient `delivering` shows under RUNNING. `paused` shares WAIT/HUMAN with
 * `waiting_on_human`: that is the lane for work stopped pending a human, which is what
 * an operator's pause is. The BACKLOG lane's key is `notready`, independent of its
 * rendered labels.
 */
export const STATUS_LANE = openLookup<KnownLaneStatus, string>(
  {
    not_ready: 'notready',
    ready: 'ready',
    running: 'running',
    delivering: 'running',
    waiting_on_human: 'waiting',
    needs_human: 'needs',
    paused: 'waiting',
    stopped: DONE_LANE,
    done: DONE_LANE,
  },
  () => UNKNOWN_LANE,
);

/** The board lane a chunk sits in: DONE when the hub flags it `terminal`, else its
 * status's {@link STATUS_LANE} placement — which is how a summary that omits `terminal`
 * still lands a `stopped` or `done` chunk in DONE. */
export function chunkLane(chunk: LaneChunk): string {
  return chunk.terminal === true ? DONE_LANE : STATUS_LANE(openWord(chunk.status));
}

/**
 * The all-time per-lane counts. DONE is the hub's own `terminal` count; every other
 * lane sums the per-status counts {@link STATUS_LANE} places there, skipping the
 * statuses it places in DONE. Every lane is keyed, zero when empty.
 */
export function laneCounts(counts: LaneCounts): ReadonlyMap<string, number> {
  const perLane = new Map<string, number>(LANES.map((lane) => [lane.key, 0]));
  for (const status of STATUS_LANE.keys) {
    const lane = STATUS_LANE(status);
    if (lane === DONE_LANE) continue;
    perLane.set(lane, (perLane.get(lane) ?? 0) + counts.statuses[status]);
  }
  perLane.set(DONE_LANE, counts.terminal);
  return perLane;
}

/**
 * Every chunk status folded onto the shared {@link Tone} vocabulary — the fleet-side
 * half of the status-to-tone mapping (the other half is `deriveMachineChunkStatus`). A status
 * this build does not know reads `idle`.
 */
export const STATUS_TONE = openLookup<KnownLaneStatus, Tone>(
  {
    not_ready: 'idle',
    ready: 'idle',
    running: 'running',
    delivering: 'running',
    waiting_on_human: 'waiting',
    needs_human: 'needs',
    paused: 'waiting',
    stopped: 'done',
    done: 'done',
  },
  () => 'idle',
);

/** Each board lane's {@link Tone}, keyed by {@link Lane.key}. */
const LANE_TONE: Readonly<Record<string, Tone>> = {
  notready: 'idle',
  ready: 'idle',
  waiting: 'waiting',
  needs: 'needs',
  running: 'running',
  [DONE_LANE]: 'done',
};

/**
 * A board lane folded onto the shared {@link Tone} vocabulary — the color its count, beacon and
 * vitals read in. BACKLOG, READY and {@link UNKNOWN_LANE} read `idle`.
 */
export function laneTone(key: string): Tone {
  return Object.hasOwn(LANE_TONE, key) ? LANE_TONE[key] : 'idle';
}

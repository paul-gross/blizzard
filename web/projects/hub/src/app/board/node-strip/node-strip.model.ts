import { type LaneStatus, domainStatusLane, openWord, type Unknown } from 'fleet/core';
import { type Tone, toneColor, toneDimColor } from 'fleet/kit';
import type { GraphProgressNode, GraphProgressState } from '../../core/chunks.domain';

/** One drawn block: a node of the chunk's graph and how the chunk's visits left it — the hub's
 * `ChunkSummary.graph_progress` entry. */
export type NodeBlock = GraphProgressNode;

/** What a block draws as: its known state, or `unknown` for one this build cannot name. */
export type BlockState = Exclude<GraphProgressState, Unknown> | 'unknown';

/** The {@link BlockState} a block's graph-progress state draws as. */
export function blockState(state: GraphProgressState): BlockState {
  return typeof state === 'string' ? state : 'unknown';
}

/** The tone each block state draws in; `unvisited` has none and keeps the strip's dark resting block. The
 * `spawning` and `needs` mappings are colour matches, not meaning matches: retuning either tone retunes the strip. */
export const BLOCK_TONE: Record<BlockState, Tone | null> = {
  passed: 'done',
  failed: 'needs',
  current: 'spawning',
  unvisited: null,
  unknown: 'idle',
};

const HUB_GOLD = {
  unvisited: 'var(--viz-graph-exec-hub-unvisited)',
  current: 'var(--viz-graph-exec-hub-current)',
  passed: 'var(--viz-graph-exec-hub-passed)',
  failed: null,
  unknown: null,
} satisfies Record<BlockState, string | null>;

export function blockTitle(block: NodeBlock): string {
  const title = `${block.name} · ${openWord(block.state)}`;
  return block.executor == null ? title : `${title} · ${openWord(block.executor)}`;
}

/** A block's fill colour: its tone's, or null for the resting block. */
export function blockFill(state: BlockState, executor?: NodeBlock['executor']): string | null {
  if (executor === 'hub' && HUB_GOLD[state]) return HUB_GOLD[state];
  const tone = BLOCK_TONE[state];
  return tone === null ? null : toneColor(tone);
}

/** Keep the gold visible even when a dense block is only its two border pixels wide. */
export function blockEdge(state: BlockState, executor?: NodeBlock['executor']): string | null {
  if (executor === 'hub' && HUB_GOLD[state]) return HUB_GOLD[state];
  const tone = BLOCK_TONE[state];
  return tone === null ? null : toneDimColor(tone);
}

/** Blocks per group — the strip breaks into tens, as a subscription's window blocks do. */
export const NODE_STRIP_GROUP = 10;

/** The blocks broken into groups of {@link NODE_STRIP_GROUP}. */
export function groupBlocks(blocks: readonly NodeBlock[]): readonly (readonly NodeBlock[])[] {
  const groups: NodeBlock[][] = [];
  for (let i = 0; i < blocks.length; i += NODE_STRIP_GROUP) groups.push(blocks.slice(i, i + NODE_STRIP_GROUP));
  return groups;
}

/** Whether a chunk carries the strip: only in the lanes where it is mid-graph — RUNNING, WAIT/HUMAN, NEEDS HUMAN. */
export function showsNodeStrip(chunk: { readonly laneStatus: LaneStatus; readonly terminal: boolean }): boolean {
  const lane = domainStatusLane(openWord(chunk.laneStatus));
  return !chunk.terminal && (lane === 'running' || lane === 'waiting' || lane === 'needs');
}

/** Past twenty blocks the strip packs tighter, so each still reads. */
export function isDenseStrip(groups: readonly (readonly NodeBlock[])[]): boolean {
  return groups.reduce((n, g) => n + g.length, 0) > 20;
}

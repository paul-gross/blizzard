import { describe, expect, it } from 'vitest';

import { BLOCK_TONE, blockEdge, blockFill, blockState, groupBlocks, isDenseStrip, type NodeBlock, showsNodeStrip } from './node-strip.model';

describe('groupBlocks', () => {
  const blocks = (n: number): NodeBlock[] => Array.from({ length: n }, (_, i) => ({ nodeId: `nd_${i}`, name: `n${i}`, state: 'unvisited' }));

  it('breaks the strip into groups of ten, the last holding the rest', () => {
    expect(groupBlocks(blocks(25)).map((g) => g.length)).toEqual([10, 10, 5]);
    expect(groupBlocks(blocks(10)).map((g) => g.length)).toEqual([10]);
    expect(groupBlocks(blocks(11)).map((g) => g.length)).toEqual([10, 1]);
    expect(groupBlocks([])).toEqual([]);
  });

  it('packs the strip dense past twenty blocks', () => {
    expect(isDenseStrip(groupBlocks(blocks(20)))).toBe(false);
    expect(isDenseStrip(groupBlocks(blocks(21)))).toBe(true);
  });
});

describe('showsNodeStrip', () => {
  it('shows only in the mid-graph lanes — running, waiting on a human, needing one', () => {
    expect(showsNodeStrip({ laneStatus: 'running', terminal: false })).toBe(true);
    expect(showsNodeStrip({ laneStatus: 'delivering', terminal: false })).toBe(true);
    expect(showsNodeStrip({ laneStatus: 'waiting_on_human', terminal: false })).toBe(true);
    expect(showsNodeStrip({ laneStatus: 'needs_human', terminal: false })).toBe(true);
    expect(showsNodeStrip({ laneStatus: 'ready', terminal: false })).toBe(false);
    expect(showsNodeStrip({ laneStatus: 'not_ready', terminal: false })).toBe(false);
    expect(showsNodeStrip({ laneStatus: 'done', terminal: true })).toBe(false);
  });

  it('hides on a terminal chunk whatever lane its status reads as', () => {
    expect(showsNodeStrip({ laneStatus: 'stopped', terminal: true })).toBe(false);
    expect(showsNodeStrip({ laneStatus: 'running', terminal: true })).toBe(false);
  });
});

describe('blockState', () => {
  it('draws a known state as itself and an unknown one as unknown', () => {
    expect(blockState('current')).toBe('current');
    expect(blockState({ kind: 'unknown', raw: 'newer-state' })).toBe('unknown');
  });
});

describe('block tones', () => {
  it('maps passed, failed, current and unknown to a tone and leaves unvisited without one', () => {
    expect(BLOCK_TONE).toEqual({ passed: 'done', failed: 'needs', current: 'spawning', unvisited: null, unknown: 'idle' });
    expect(blockFill('passed')).toBe('var(--green)');
    expect(blockEdge('failed')).toBe('var(--red-dim)');
    expect(blockFill('current')).toBe('var(--cyan)');
    expect(blockFill('unknown')).toBe('var(--label-dim)');
    expect(blockFill('unvisited')).toBeNull();
    expect(blockEdge('unvisited')).toBeNull();
  });
});

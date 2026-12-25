import type { hubApi } from 'fleet/hub-api';
import { chunkSummary } from 'fleet/testing';
import { fromBoardPage, fromBoardSummary, fromGraphProgressNode, fromGraphProgressState } from './chunks.translate';

describe('graph progress translation', () => {
  it('carries known node states and identifiers', () => {
    expect(fromGraphProgressNode({ node_id: 'nd_1', name: 'build', executor: 'hub', state: 'current' })).toEqual({
      nodeId: 'nd_1',
      name: 'build',
      executor: 'hub',
      state: 'current',
    });
    expect(['current', 'passed', 'failed', 'unvisited'].map(
      (state) => fromGraphProgressState(state as hubApi.GraphProgressState),
    )).toEqual([
      'current',
      'passed',
      'failed',
      'unvisited',
    ]);
  });

  it('accepts progress from older hubs and preserves future executors', () => {
    const node = { node_id: 'nd_1', name: 'build', state: 'current' } as const;
    expect(fromGraphProgressNode(node as hubApi.GraphProgressNodeView).executor).toBeNull();
    expect(fromGraphProgressNode({ ...node, executor: 'future' as hubApi.Executor }).executor).toEqual({ kind: 'unknown', raw: 'future' });
  });

  it('retains an unknown state', () => {
    expect(fromGraphProgressState('newer' as hubApi.GraphProgressState)).toEqual({ kind: 'unknown', raw: 'newer' });
  });
});

describe('board page metadata translation', () => {
  it('keeps the server-selected policy and cursor without exposing page chunks', () => {
    const policy = { done_since: '2026-11-01T00:00:00Z', floor: 3, window_seconds: 7200 };
    expect(fromBoardPage({ chunks: [], next_cursor: 'next', board_done_policy: policy })).toEqual({
      next_cursor: 'next',
      board_done_policy: policy,
    });
    expect(fromBoardPage({ chunks: [], next_cursor: null, board_done_policy: null }).board_done_policy).toBeNull();
  });
});

describe('board summary translation', () => {
  it('retains server judgments and translates open states', () => {
    const wire = chunkSummary({
      chunk_id: 'ch_1', graph_id: 'gr_1', status: 'future' as hubApi.ChunkStatus,
      terminal: true, promotable: false,
      urgency: { urgency_id: 'u1', slug: 'urgent' },
      graph_progress: [{ node_id: 'nd_1', name: 'build', executor: 'runner', state: 'future' as hubApi.GraphProgressState }],
    });
    const result = fromBoardSummary(wire);
    expect(result).toMatchObject({
      chunk_id: 'ch_1', status: 'future', laneStatus: { kind: 'unknown', raw: 'future' },
      terminal: true, promotable: false,
      urgency: { id: 'u1', slug: 'urgent' },
      graphProgress: [{ nodeId: 'nd_1', name: 'build', state: { kind: 'unknown', raw: 'future' } }],
    });
    expect(result).not.toHaveProperty('graph_progress');
  });

  it('carries the hub\'s landing count', () => {
    expect(fromBoardSummary(chunkSummary({ chunk_id: 'ch_1', graph_id: 'gr_1', status: 'delivering', landed_count: 2, landing_total: 3 }))).toMatchObject({ landed_count: 2, landing_total: 3 });
  });
});

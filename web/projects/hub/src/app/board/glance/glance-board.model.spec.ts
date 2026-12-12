import { boardChunk } from '../board.fixture';
import type { BoardChunk } from '../../core/chunks.model';
import type { LaneStatus } from 'fleet/core';
type KnownLaneStatus = Extract<LaneStatus, string>;
import type { GlanceRunner } from '../../core/runners.domain';
import type { BoardWorkItems } from '../../core/work-items/board-work-items.domain';
import type { BoardDecision } from '../gates/gates.domain';
import type { BoardQuestion } from '../questions/questions.domain';
import { describe, expect, it, vi } from 'vitest';

import { chunkBlocked } from '../board-card/board-card-view.model';
import { filterGlanceRows, type GlanceFilter, glanceListGroups, glanceVitals, liveRunners } from './glance-board.model';

/** No chunk's work items read yet. */
const NO_ITEMS: ReadonlyMap<string, BoardWorkItems> = new Map();

const NOW = Date.parse('2026-06-01T12:00:00Z');
const HOUR = 60 * 60 * 1000;
const ago = (ms: number): string => new Date(NOW - ms).toISOString();

const chunk = (id: string, status: KnownLaneStatus, fields: Partial<BoardChunk> = {}): BoardChunk => (boardChunk({
  chunk_id: id,
  graph_id: 'gr_1',
  status,
  laneStatus: status,
  current_node_id: 'nd_build',
  ...fields,
}));

const question = (chunkId: string, text: string): BoardQuestion => ({ chunk_id: chunkId, question: text });

const decision = (chunkId: string): BoardDecision => ({ chunk_id: chunkId });

const runner = (id: string, fields: Partial<GlanceRunner>): GlanceRunner => ({
  runner_id: id, online: false, retired: false, connection: 'offline', ...fields,
});

describe('liveRunners', () => {
  it('drops retired runners and keeps the rest in order', () => {
    const rows = liveRunners([runner('r1', { retired: false }), runner('r2', { retired: true }), runner('r3', {})]);
    expect(rows.map((r) => r.runner_id)).toEqual(['r1', 'r3']);
  });

  it('drops a never-connected runner: added but never started, it is not down', () => {
    const rows = liveRunners([
      runner('r1', { connection: 'online' }),
      runner('r2', { connection: 'never_connected' }),
      runner('r3', { connection: 'offline' }),
    ]);
    expect(rows.map((r) => r.runner_id)).toEqual(['r1', 'r3']);
  });
});

/** {@link glanceListGroups} with no asks, gates, ordering, hosts, or colors unless a case supplies them. */
const groups = (
  chunks: readonly BoardChunk[],
  fields: {
    questions?: readonly BoardQuestion[];
    decisions?: readonly BoardDecision[];
    readyOrder?: readonly string[];
    backlogOrder?: readonly string[];
    hosts?: ReadonlyMap<string, string>;
    colors?: ReadonlyMap<string, string>;
    workItems?: ReadonlyMap<string, BoardWorkItems>;
  } = {},
) =>
  glanceListGroups(
    chunks,
    fields.questions ?? [],
    fields.decisions ?? [],
    (fields.readyOrder ?? []).map((chunkId) => ({ chunk_id: chunkId })),
    (fields.backlogOrder ?? []).map((chunkId) => ({ chunk_id: chunkId })),
    fields.hosts ?? new Map(),
    fields.colors ?? new Map(),
    fields.workItems ?? NO_ITEMS,
  );

const ids = (rows: readonly { chunkId: string }[]): string[] => rows.map((row) => row.chunkId);

describe('glanceListGroups', () => {
  it('carries the hub blocked marking on ready rows, naming one prerequisite or the count', () => {
    const list = groups([
      chunk('ch_one', 'ready', { blocked: { prerequisite_chunk_id: 'ch_01M7KSQP45FAZ2X7ZVV0AMNGDA', unmet_count: 1 } }),
      chunk('ch_many', 'ready', { blocked: { prerequisite_chunk_id: 'ch_01M7KSQP45FAZ2X7ZVV0AMNGDA', unmet_count: 3 } }),
      chunk('ch_clear', 'ready'),
    ]);
    expect(list.ready.map((row) => row.blocked)).toEqual([
      { label: 'C-NGDA', counted: false, title: 'ch_01M7KSQP45FAZ2X7ZVV0AMNGDA', state: null },
      { label: '3 chunks', counted: true, title: 'ch_01M7KSQP45FAZ2X7ZVV0AMNGDA', state: null },
      null,
    ]);
  });
  it('gives each blocked chunk the marking the board card gives it', () => {
    const prereq = 'ch_01M7KSQP45FAZ2X7ZVV0AMNGDA';
    const chunks = [
      chunk(prereq, 'running'),
      chunk('ch_known', 'ready', { blocked: { prerequisite_chunk_id: prereq, unmet_count: 1 } }),
      chunk('ch_absent', 'ready', { blocked: { prerequisite_chunk_id: 'ch_01OFFBOARD0000000000000000', unmet_count: 1 } }),
      chunk('ch_many', 'ready', { blocked: { prerequisite_chunk_id: prereq, unmet_count: 3 } }),
      chunk('ch_default', 'ready', { blocked: { prerequisite_chunk_id: prereq, unmet_count: undefined as unknown as number } }),
      chunk('ch_clear', 'ready'),
    ];
    const statusById = new Map(chunks.map((c) => [c.chunk_id, c.status]));
    const list = groups(chunks);
    for (const row of list.ready) {
      const source = chunks.find((c) => c.chunk_id === row.chunkId)!;
      expect(row.blocked, row.chunkId).toEqual(chunkBlocked(source.blocked, statusById));
    }
    expect(list.ready.find((row) => row.chunkId === 'ch_known')?.blocked).toMatchObject({ state: 'running' });
    expect(list.ready.find((row) => row.chunkId === 'ch_absent')?.blocked).toMatchObject({ state: null });
    expect(list.ready.find((row) => row.chunkId === 'ch_default')?.blocked).toEqual({
      label: 'C-NGDA', counted: false, title: prereq, state: 'running',
    });
  });
  it('leads with needs, then waiting, then running, then an unknown status', () => {
    const list = groups([
      chunk('ch_run', 'running'),
      boardChunk({ chunk_id: 'ch_odd', graph_id: 'gr_1', status: 'mystery' as BoardChunk['status'], laneStatus: { kind: 'unknown', raw: 'mystery' }, current_node_id: 'nd_build' }),
      chunk('ch_wait', 'waiting_on_human'),
      chunk('ch_needs', 'needs_human'),
      chunk('ch_deliver', 'delivering'),
    ]);
    expect(ids(list.live)).toEqual(['ch_needs', 'ch_wait', 'ch_run', 'ch_deliver', 'ch_odd']);
  });

  it('orders READY by the queue and BACKLOG by the backlog, an unranked chunk last in its own order', () => {
    const list = groups(
      [
        chunk('ch_r1', 'ready'),
        chunk('ch_r2', 'ready'),
        chunk('ch_r3', 'ready'),
        chunk('ch_b1', 'not_ready'),
        chunk('ch_b2', 'not_ready'),
        chunk('ch_b3', 'not_ready'),
      ],
      { readyOrder: ['ch_r3', 'ch_r1'], backlogOrder: ['ch_b2'] },
    );
    expect(ids(list.ready)).toEqual(['ch_r3', 'ch_r1', 'ch_r2']);
    expect(ids(list.backlog)).toEqual(['ch_b2', 'ch_b1', 'ch_b3']);
  });

  it('keeps every server-selected done chunk, including old and undated rows', () => {
    const list = groups([
      chunk('ch_recent', 'done', { terminal: true, completed_at: ago(HOUR) }),
      chunk('ch_stopped', 'stopped', { terminal: true, completed_at: ago(30 * HOUR) }),
      chunk('ch_stale', 'done', { terminal: true, completed_at: ago(49 * HOUR) }),
      chunk('ch_undated', 'done', { terminal: true, completed_at: null }),
    ]);
    expect(ids(list.done)).toEqual(['ch_recent', 'ch_stopped', 'ch_stale', 'ch_undated']);
  });

  it.each([
    { name: 'ten old', count: 10, completedAt: '2020-01-01T00:00:00Z' },
    { name: 'more than ten recent', count: 13, completedAt: '2026-06-01T11:00:00Z' },
    { name: 'fewer than ten', count: 3, completedAt: '2020-01-01T00:00:00Z' },
    { name: 'zero', count: 0, completedAt: '2020-01-01T00:00:00Z' },
  ])('keeps $name server-selected rows regardless of browser clock', ({ count, completedAt }) => {
    const chunks = Array.from({ length: count }, (_, i) => chunk(`ch_${i}`, 'done', { terminal: true, completed_at: completedAt }));
    vi.useFakeTimers();
    try {
      for (const clock of ['2010-01-01T00:00:00Z', '2099-01-01T00:00:00Z']) {
        vi.setSystemTime(new Date(clock));
        const list = groups(chunks);
        expect(ids(list.done)).toEqual(chunks.map((row) => row.chunk_id));
        expect(glanceVitals([], list).done).toBe(count);
        expect(ids(filterGlanceRows(list, 'done'))).toEqual(chunks.map((row) => row.chunk_id));
      }
    } finally {
      vi.useRealTimers();
    }
  });

  it('lists done newest-first, whatever order the read returns them in', () => {
    const list = groups([
      chunk('ch_old', 'done', { terminal: true, completed_at: ago(5 * HOUR) }),
      chunk('ch_new', 'done', { terminal: true, completed_at: ago(HOUR) }),
      chunk('ch_mid', 'stopped', { terminal: true, completed_at: ago(3 * HOUR) }),
    ]);
    expect(ids(list.done)).toEqual(['ch_new', 'ch_mid', 'ch_old']);
  });

  it('carries the completion instant on a done card only', () => {
    const list = groups([
      chunk('ch_done', 'done', { terminal: true, completed_at: ago(HOUR) }),
      chunk('ch_run', 'running', { completed_at: ago(HOUR) }),
    ]);
    expect(list.done[0].completedAt).toBe(ago(HOUR));
    expect(list.live[0].completedAt).toBeNull();
  });

  it("names a card's graph and carries its progress, node id and terminal flag", () => {
    const graphProgress = [{ nodeId: 'nd_build', name: 'build', state: 'current' }] as const;
    const [named] = groups([chunk('ch_1', 'running', { graph_name: 'adv-dwf', graphProgress })]).live;
    expect(named).toMatchObject({ graphName: 'adv-dwf', graphProgress, nodeId: 'nd_build', terminal: false });

    const [unread] = groups([chunk('ch_1', 'running')]).live;
    expect(unread.graphName).toBeNull();
    const [nodeless] = groups([chunk('ch_1', 'running', { current_node_id: null })]).live;
    expect(nodeless.nodeId).toBe('');
  });

  it('marks an open gate and carries an open ask\'s question', () => {
    const [row] = groups([chunk('ch_1', 'waiting_on_human')], {
      questions: [question('ch_1', 'Which branch?')],
      decisions: [decision('ch_1')],
    }).live;
    expect(row).toMatchObject({ gated: true, ask: 'Which branch?' });
    expect(groups([chunk('ch_2', 'running')]).live[0]).toMatchObject({ gated: false, ask: null });
  });

  it('words only a paused or stopped status, which its lane icon cannot tell apart', () => {
    const list = groups([
      chunk('ch_paused', 'paused'),
      chunk('ch_run', 'running'),
      chunk('ch_deliver', 'delivering'),
      chunk('ch_stopped', 'stopped', { terminal: true, completed_at: ago(HOUR) }),
    ]);
    const words = [...list.live, ...list.done].map((row) => [row.chunkId, row.statusWord]);
    expect(words).toEqual(expect.arrayContaining([
      ['ch_paused', 'paused'],
      ['ch_run', null],
      ['ch_deliver', null],
      ['ch_stopped', 'stopped'],
    ]));
  });

  it('names the node, the holding runner by host and name, the cost, and the project color', () => {
    const [row] = groups(
      [
        chunk('ch_1', 'running', {
          current_node_name: 'Build',
          runner_id: 'rn_1',
          runner_name: 'r-claude',
          project_id: 'pj_1',
          cost: { cost_usd: 1.5, cost_partial: true, estimated_cost_usd: 2 } as BoardChunk['cost'],
        }),
      ],
      { hosts: new Map([['rn_1', 'atlas']]), colors: new Map([['pj_1', 'teal']]) },
    ).live;
    expect(row).toMatchObject({
      node: 'Build',
      runner: { host: 'atlas', name: 'r-claude' },
      costUsd: 1.5,
      costPartial: true,
      estimatedCostUsd: 2,
      projectColor: 'teal',
    });
  });

  it('falls back to the node id, no runner, a zero cost, and no tint', () => {
    const [row] = groups([chunk('ch_1', 'running', { cost: undefined as unknown as BoardChunk['cost'] })]).live;
    expect(row).toMatchObject({ node: 'nd_build', runner: null, costUsd: 0, costPartial: false, estimatedCostUsd: null, projectColor: null });
  });

  it('leads each card with its work items\' labels and titles, as a board card does', () => {
    const refs = [
      { source: 'wsrc_api', ref: '1', label: 'toy-api#1', web_url: null },
      { source: 'wsrc_web', ref: '3', label: 'toy-web#3', web_url: null },
    ];
    const read = new Map([
      ['ch_1', { items: [{ source: 'wsrc_api', ref: '1', title: 'Rate-limit login', label: null, web_url: null, error: null }, { source: 'wsrc_web', ref: '3', title: 'Drop moment.js', label: null, web_url: null, error: null }], failure: null }],
    ]);
    expect(groups([chunk('ch_1', 'running', { work_refs: refs })], { workItems: read }).live[0]).toMatchObject({
      itemsRead: true,
      lines: [
        { label: 'toy-api#1', title: 'Rate-limit login', url: null },
        { label: 'toy-web#3', title: 'Drop moment.js', url: null },
      ],
    });
    expect(groups([chunk('ch_1', 'running', { work_refs: refs })]).live[0]).toMatchObject({
      itemsRead: false,
      lines: [{ label: 'toy-api#1', title: null }, { label: 'toy-web#3', title: null }],
    });
  });
});

describe('glanceVitals', () => {
  it('counts the needs and waiting lanes as needing you, the running lane as running, READY, and done today, beside the online fraction', () => {
    const list = groups([
      chunk('ch_needs', 'needs_human'),
      chunk('ch_wait', 'waiting_on_human'),
      chunk('ch_run', 'running'),
      chunk('ch_deliver', 'delivering'),
      chunk('ch_paused', 'paused'),
      chunk('ch_ready', 'ready'),
      chunk('ch_backlog', 'not_ready'),
      chunk('ch_done', 'done', { terminal: true, completed_at: ago(HOUR) }),
    ]);
    expect(glanceVitals([runner('r1', { online: true }), runner('r2', { online: false })], list)).toEqual({
      // needs_human, waiting_on_human, and paused, which waits in WAIT/HUMAN
      needsYou: 3,
      // running, and delivering, which shows under RUNNING
      running: 2,
      ready: 1,
      done: 1,
      runnersUpLabel: '1/2',
    });
  });

  it('counts neither up nor total a runner that has never connected', () => {
    const fleet = [
      runner('r1', { online: true, connection: 'online' }),
      runner('r2', { online: false, connection: 'offline' }),
      runner('r3', { online: false, connection: 'never_connected' }),
    ];
    expect(glanceVitals(liveRunners(fleet), groups([])).runnersUpLabel).toBe('1/2');
  });
});

describe('filterGlanceRows', () => {
  const LIST = groups(
    [
      chunk('ch_needs', 'needs_human'),
      chunk('ch_wait', 'waiting_on_human'),
      chunk('ch_run', 'running'),
      chunk('ch_deliver', 'delivering'),
      chunk('ch_r2', 'ready'),
      chunk('ch_r1', 'ready'),
      chunk('ch_backlog', 'not_ready'),
      chunk('ch_done', 'done', { terminal: true, completed_at: ago(HOUR) }),
    ],
    { readyOrder: ['ch_r1', 'ch_r2'] },
  );

  it('narrows to each vital in list order', () => {
    expect(ids(filterGlanceRows(LIST, 'needs'))).toEqual(['ch_needs', 'ch_wait']);
    expect(ids(filterGlanceRows(LIST, 'running'))).toEqual(['ch_run', 'ch_deliver']);
    expect(ids(filterGlanceRows(LIST, 'ready'))).toEqual(['ch_r1', 'ch_r2']);
    expect(ids(filterGlanceRows(LIST, 'done'))).toEqual(['ch_done']);
  });

  it('never narrows to the backlog, which no vital counts', () => {
    const all = (['needs', 'running', 'ready', 'done'] as const).flatMap((filter) => ids(filterGlanceRows(LIST, filter)));
    expect(all).not.toContain('ch_backlog');
  });

  it('lists exactly as many cards as the vital it is narrowed to counts', () => {
    const vitals = glanceVitals([], LIST);
    const counts: Record<GlanceFilter, number> = { needs: vitals.needsYou, running: vitals.running, ready: vitals.ready, done: vitals.done };
    for (const [filter, count] of Object.entries(counts)) expect(filterGlanceRows(LIST, filter as GlanceFilter)).toHaveLength(count);
  });

  it('answers no cards with no filter — the unfiltered list renders its own groups', () => {
    expect(filterGlanceRows(LIST, null)).toEqual([]);
  });
});

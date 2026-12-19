import { type AsyncStateQuery } from 'fleet/core';
import { HubEventKind as HubEventType, type ActivityFact, type HubChunkCause } from 'fleet/shell';
import { describe, expect, it } from 'vitest';

import { activityPanelState, activityRows, backfillEvents, mergeActivityFeeds } from './activity-panel.model';
import { type LoggedEvent } from '../../core/live/hub-live-updates';

/** No runner's host known — every runner keeps its compact-id name. */
const NO_HOSTS: ReadonlyMap<string, string> = new Map();

const event = (seq: number, at: number, fields: Partial<LoggedEvent> = {}): LoggedEvent => ({
  seq,
  type: HubEventType.QUEUE_CHANGED,
  data: {},
  at,
  ...fields,
});

const query = (fields: Partial<Record<keyof AsyncStateQuery, boolean>>): AsyncStateQuery => ({
  isPending: () => fields.isPending ?? false,
  isError: () => fields.isError ?? false,
});

describe('backfillEvents', () => {
  it('is empty before the read resolves', () => {
    expect(backfillEvents(undefined)).toEqual([]);
  });

  it('shapes each row into a logged event with a distinct negative seq and an epoch `at`', () => {
    const rows = [
      { at: Date.parse('2026-06-01T12:00:00Z'), type: HubEventType.QUEUE_CHANGED, key: 'k1', data: { key: 'k1' } },
      { at: Date.parse('2026-06-01T11:00:00Z'), type: HubEventType.QUESTION_ASKED, key: 'k2', data: { key: 'k2', chunk_id: 'ch_1' } },
    ] satisfies ActivityFact[];
    expect(backfillEvents(rows)).toEqual([
      { seq: -1, type: HubEventType.QUEUE_CHANGED, data: { key: 'k1' }, at: Date.parse('2026-06-01T12:00:00Z'), key: 'k1' },
      {
        seq: -2,
        type: HubEventType.QUESTION_ASKED,
        data: { key: 'k2', chunk_id: 'ch_1' },
        at: Date.parse('2026-06-01T11:00:00Z'),
        key: 'k2',
      },
    ]);
  });
});

describe('mergeActivityFeeds', () => {
  it('drops a backfilled row whose key a live frame also names, keeping keyless rows', () => {
    const backfill = [event(-1, 10, { key: 'dup' }), event(-2, 5), event(-3, 7, { key: 'only-backfill' })];
    const live = [event(1, 20, { key: 'dup' })];
    expect(mergeActivityFeeds(backfill, live, 10).map((e) => e.seq)).toEqual([-2, -3, 1]);
  });

  it('keeps the backfill row\'s time on a replayed live frame, and a live-only frame\'s own time', () => {
    const backfill = [event(-1, 10, { key: 'dup' })];
    const live = [event(1, 500, { key: 'dup' }), event(2, 600, { key: 'fresh' })];
    expect(mergeActivityFeeds(backfill, live, 10).map((e) => [e.seq, e.at])).toEqual([
      [1, 10],
      [2, 600],
    ]);
  });

  it('sorts oldest to newest on `at` and keeps only the newest `limit`', () => {
    const backfill = [event(-1, 30), event(-2, 10)];
    const live = [event(1, 20), event(2, 40)];
    expect(mergeActivityFeeds(backfill, live, 3).map((e) => e.seq)).toEqual([1, -1, 2]);
  });

  it('drops a deleted chunk\'s other rows from both sources before the cap, keeping its deletion row, other chunks\' rows and chunkless rows', () => {
    const changed = (seq: number, at: number, chunk_id: string, cause: HubChunkCause): LoggedEvent =>
      event(seq, at, { type: HubEventType.CHUNK_CHANGED, data: { chunk_id, cause } });
    const backfill = [
      changed(-1, 10, 'ch_gone', 'claimed'),
      event(-2, 20, { type: HubEventType.QUESTION_ASKED, data: { chunk_id: 'ch_gone' } }),
      changed(-3, 30, 'ch_kept', 'claimed'),
      event(-4, 40),
    ];
    const live = [changed(1, 50, 'ch_gone', 'node-completed'), changed(2, 60, 'ch_gone', 'deleted')];
    expect(mergeActivityFeeds(backfill, live, 3).map((e) => e.seq)).toEqual([-3, -4, 2]);
  });
});

describe('activityRows', () => {
  it('renders newest first with a summary per event type', () => {
    const rows = activityRows(
      [
        event(1, 0, { type: HubEventType.QUESTION_ASKED, data: { chunk_id: 'ch_1' } }),
        event(2, 0, { type: { kind: 'unknown', raw: 'some-new-type' } }),
      ],
      NO_HOSTS,
    );
    expect(rows.map((r) => [r.seq, r.type])).toEqual([
      [2, 'some-new-type'],
      [1, HubEventType.QUESTION_ASKED],
    ]);
    expect(rows[0].message).toBe('some-new-type');
    expect(rows[1].message).toMatch(/ asked a question$/);
    expect(rows.every((r) => typeof r.time === 'string')).toBe(true);
  });

  it.each([
    ['added', 'added to the fleet'], ['retired', 'retired'], ['reinstated', 'reinstated'], ['token-revoked', 'had its token revoked'],
    ['registered', 'registered'], ['heartbeat', 'heartbeat'], ['external-usage', 'external-usage'],
    ['paused', 'paused'], ['resumed', 'resumed'], ['locally-paused', 'locally paused'], ['locally-resumed', 'locally resumed'],
  ] as const)('phrases the %s runner kind as "%s"', (runner_kind, verb) => {
    const [row] = activityRows([event(1, 0, { type: HubEventType.RUNNER_CHANGED, data: { runner_id: 'r1', runner_kind } })], NO_HOSTS);
    expect(row.message).toBe(`runner r1 ${verb}`);
  });

  it('lifts the chunk ref off the front of a message that opens with it, and off no other', () => {
    const chunk_id = 'ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9';
    const [runner, asked] = activityRows(
      [
        event(1, 0, { type: HubEventType.QUESTION_ASKED, data: { chunk_id } }),
        event(2, 0, { type: HubEventType.RUNNER_CHANGED, data: { chunk_id, runner_id: 'r1', runner_kind: 'paused' } }),
      ],
      NO_HOSTS,
    );
    expect([asked.chunkRef, asked.message]).toEqual(['C-3YJ9', ' asked a question']);
    expect([runner.chunkRef, runner.message]).toEqual([undefined, 'runner r1 paused']);
  });

  it('reads a runner change with no kind as changed', () => {
    const [row] = activityRows([event(1, 0, { type: HubEventType.RUNNER_CHANGED, data: { runner_id: 'r1', runner_kind: null } })], NO_HOSTS);
    expect(row.message).toBe('runner r1 changed');
  });

  it('phrases a runner change, falling back to the raw kind', () => {
    const [paused, unrecognized] = activityRows(
      [
        event(1, 0, { type: HubEventType.RUNNER_CHANGED, data: { runner_id: 'r1', runner_kind: { kind: 'unknown', raw: 'mystery' } } }),
        event(2, 0, { type: HubEventType.RUNNER_CHANGED, data: { runner_id: 'r1', runner_kind: 'paused', by: 'op', reason: 'why' } }),
      ],
      NO_HOSTS,
    );
    expect(paused.message).toMatch(/^runner \S+ paused by op — why$/);
    expect(unrecognized.message).toMatch(/^runner \S+ mystery$/);
  });

  it('names a runner by display name, a runner with no name by its compact id', () => {
    const named = { runner_id: 'rn_01KXKVVF1J3D6H6VYZ3XYNABF3', runner_name: 'r-claude' };
    const [logged, nameless, added] = activityRows(
      [
        event(1, 0, { type: HubEventType.RUNNER_CHANGED, data: { ...named, runner_kind: 'added', by: 'alice' } }),
        event(2, 0, { type: HubEventType.RUNNER_CHANGED, data: { runner_id: 'rn_01KXKVVF1J3D6H6VYZ3XYN7Q2M', runner_kind: 'paused', by: 'op' } }),
        event(3, 0, { type: HubEventType.EVENT_LOGGED, data: { ...named, severity: 'warning', kind: 'attempt-failed' } }),
      ],
      NO_HOSTS,
    );
    expect(added.message).toBe('runner R-ABF3.r-claude added to the fleet by alice');
    expect(nameless.message).toBe('runner R-7Q2M paused by op');
    expect(logged.message).toBe('R-ABF3.r-claude · warning attempt-failed');
  });
});

describe('activityRows with known hosts', () => {
  it('names a runner host/name where the host map knows its host', () => {
    const named = { runner_id: 'rn_01KXKVVF1J3D6H6VYZ3XYNABF3', runner_name: 'r-claude' };
    const hosts = new Map([['rn_01KXKVVF1J3D6H6VYZ3XYNABF3', 'atlas']]);
    const [logged, added] = activityRows(
      [
        event(1, 0, { type: HubEventType.RUNNER_CHANGED, data: { ...named, runner_kind: 'added', by: 'alice' } }),
        event(2, 0, { type: HubEventType.EVENT_LOGGED, data: { ...named, severity: 'warning', kind: 'attempt-failed' } }),
      ],
      hosts,
    );
    expect(added.message).toBe('runner atlas/r-claude added to the fleet by alice');
    expect(logged.message).toBe('atlas/r-claude · warning attempt-failed');
  });
});

describe('activityPanelState', () => {
  it('reads an SSE auth failure as error whatever the backfill holds', () => {
    expect(activityPanelState(true, query({}), false)).toBe('error');
  });

  it('otherwise follows the backfill query', () => {
    expect(activityPanelState(false, query({ isPending: true }), true)).toBe('loading');
    expect(activityPanelState(false, query({}), true)).toBe('empty');
    expect(activityPanelState(false, query({}), false)).toBe('ready');
  });
});

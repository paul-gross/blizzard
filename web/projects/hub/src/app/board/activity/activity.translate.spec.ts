import { hubApi, type ActivityView } from 'fleet/hub-api';
import { translateHubEvent } from 'fleet/shell';
import { activityView } from './activity-fixtures.translate';
import { translateActivityRow } from './activity.translate';

describe('translateActivityRow', () => {
  it('converges a durable row on the live activity fact shape', () => {
    const row = { at: '2026-06-01T12:00:00Z', type: 'chunk-changed', key: 'k1', chunk_id: 'ch_1', cause: 'completed' } as ActivityView;
    expect(translateActivityRow(row)).toEqual({
      at: Date.parse(row.at), type: row.type, key: 'k1', data: { key: 'k1', chunk_id: 'ch_1', cause: 'completed' },
    });
  });

  it.each(Object.values(hubApi.ActivityChunkChangeCause))('names the %s cause as the live frame does', (cause) => {
    const row = activityView({ type: 'chunk-changed', cause });
    expect(translateActivityRow(row).data.cause).toBe(translateHubEvent('chunk-changed', { cause })?.data.cause);
    expect(translateActivityRow(row).data.cause).toBe(cause);
  });

  it.each(Object.values(hubApi.ActivityRunnerChangeKind))('carries the %s runner kind as the live frame does', (kind) => {
    const data = translateActivityRow(activityView({ type: 'runner-changed', kind })).data;
    expect(data.runner_kind).toBe(translateHubEvent('runner-changed', { kind })?.data.runner_kind);
    expect(data.runner_kind).toBe(kind);
    expect(data).not.toHaveProperty('kind');
  });

  it('keeps an unforeseen cause or runner kind raw, a null one null, and a logged event\'s kind open', () => {
    const unknown = { kind: 'unknown', raw: 'future' };
    expect(translateActivityRow(activityView({ cause: 'future' })).data.cause).toEqual(unknown);
    expect(translateActivityRow(activityView({ type: 'runner-changed', kind: 'future' })).data.runner_kind).toEqual(unknown);
    expect(translateActivityRow(activityView({ type: 'runner-changed' })).data).toMatchObject({ cause: null, runner_kind: null });
    expect(translateActivityRow(activityView({ type: 'event-logged', kind: 'worker-lost' })).data.kind).toBe('worker-lost');
  });

  it('preserves an unforeseen row and its raw event type', () => {
    const row = { at: '2026-06-01T12:00:00Z', type: 'future', key: 'k2', future: 42 } as unknown as ActivityView;
    expect(translateActivityRow(row)).toEqual({
      at: Date.parse(row.at), type: { kind: 'unknown', raw: 'future' }, key: 'k2',
      data: { key: 'k2', future: 42, raw: row },
    });
  });
});

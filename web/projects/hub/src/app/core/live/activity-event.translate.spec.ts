import { hubApi } from 'fleet/hub-api';
import { HubEventKind, translateHubEvent } from 'fleet/shell';
import { isActivityEvent } from './activity-event.translate';

function admits(type: 'chunk-changed' | 'runner-changed', payload: object): boolean {
  const frame = translateHubEvent(type, payload)!;
  return isActivityEvent(frame.type, frame.data);
}

describe('isActivityEvent', () => {
  it('admits exactly the durable chunk causes', () => {
    const durable: readonly string[] = Object.values(hubApi.ActivityChunkChangeCause);
    for (const cause of [...Object.values(hubApi.ChunkChangeCause), 'future']) {
      expect([cause, admits('chunk-changed', { cause })]).toEqual([cause, durable.includes(cause)]);
    }
    for (const cause of durable) expect(admits('chunk-changed', { cause })).toBe(true);
    expect(admits('chunk-changed', { cause: 'edited' })).toBe(false);
    expect(admits('chunk-changed', {})).toBe(false);
  });

  it('admits exactly the durable runner kinds', () => {
    const durable: readonly string[] = Object.values(hubApi.ActivityRunnerChangeKind);
    for (const kind of [...Object.values(hubApi.RunnerChangeKind), 'future']) {
      expect([kind, admits('runner-changed', { kind })]).toEqual([kind, durable.includes(kind)]);
    }
    for (const kind of durable) expect(admits('runner-changed', { kind })).toBe(true);
    expect(admits('runner-changed', {})).toBe(false);
  });

  it('admits logged events and no other event type', () => {
    expect(isActivityEvent(HubEventKind.EVENT_LOGGED, {})).toBe(true);
    expect(isActivityEvent(HubEventKind.QUESTION_ASKED, {})).toBe(false);
    expect(isActivityEvent({ kind: 'unknown', raw: 'future' }, {})).toBe(false);
  });
});

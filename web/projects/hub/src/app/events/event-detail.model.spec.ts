import { eventLogEntry } from './event-log.builders';
import { findEvent } from './event-detail.model';

describe('findEvent', () => {
  const event = eventLogEntry({
    id: -7, recordedAt: '2026-07-16T00:00:00Z', kind: 'needs-human', chunkId: 'ch_1', message: 'needs a human',
  });
  const find = (events: readonly (typeof event)[], id = '-7', at: string | null = event.recordedAt,
    chunk: string | null = event.chunkId) => findEvent(events, id, at, event.kind, chunk);

  it('resolves a projected escalation by its id with no crypto.subtle', () => {
    vi.stubGlobal('crypto', {});
    try {
      expect(find([event])).toEqual(event);
    } finally {
      vi.unstubAllGlobals();
    }
  });
  it('refuses an id whose at or chunk does not match', () => {
    expect(find([event], '-7', '2026-07-17T00:00:00Z')).toBeNull();
    expect(find([event], '-7', event.recordedAt, 'ch_2')).toBeNull();
    expect(find([event], '-7', null)).toBeNull();
  });
  it('refuses a stale positional id that names no event', () => {
    expect(find([event], '-1')).toBeNull();
    expect(find([])).toBeNull();
  });
  it('resolves a persisted event by id and tuple', () => {
    const persisted = { ...event, id: 4 };
    expect(find([persisted], '4')).toEqual(persisted);
    expect(find([persisted], '5')).toBeNull();
  });
});

import { asyncState, type AsyncStateQuery } from 'fleet/core';
import { type KitAsyncStateValue } from 'fleet/kit';
import type { EventLogEntry } from './event-log.domain';

/**
 * The event a detail link names: resolved by `id`, and only when the link's `at`, `kind` and chunk agree with it — so a
 * link minted before a projected id was stable, carrying a stale positional id, finds nothing rather than another event.
 */
export function findEvent(
  events: readonly EventLogEntry[], id: string | null, at: string | null, kind: string | null, chunk: string | null,
): EventLogEntry | null {
  if (!id || !at || !kind) return null;
  const matches = events.filter((event) =>
    String(event.id) === id && event.recordedAt === at && event.kind === kind && event.chunkId === chunk,
  );
  return matches.length === 1 ? matches[0] : null;
}

export function detailState(query: AsyncStateQuery, event: EventLogEntry | null): KitAsyncStateValue {
  if (query.isPending()) return 'loading';
  return asyncState(query, event === null);
}

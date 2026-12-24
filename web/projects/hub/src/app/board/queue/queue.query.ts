import { injectQuery } from '@tanstack/angular-query-experimental';

import { LIVE_COVERED_POLL_BACKSTOP_MS } from 'fleet/core';
import {
  type BacklogPeekEntry,
  type QueuePeekEntry,
  getBacklogApiBacklogGet,
  getQueueApiQueueGet,
} from 'fleet/hub-api';
import { DRAIN_LIMIT, drainPages } from '../../core/paginated-read';
import { hubBacklogKey, hubQueueKey, lensedKey } from '../../core/query-keys';
import { injectProjectFilter } from '../../core/project-filter';
import { fromBoardOrderEntry } from './queue.translate';

/**
 * Hub `GET /api/queue` read — the ready queue in the hub's explicit reorder +
 * grouping order, through TanStack Query and the generated hub client
 * (bzh:generated-client). Each entry carries its `position`, `graph_id`, and work
 * refs so the board can render and reshape the queue. The read is keyset-paginated
 * on the hub; {@link drainPages} follows `next_cursor` to exhaustion,
 * so each entry's `position` still reads as its absolute index in the whole order. Under a project lens the read sends
 * `?project=` and keys on it: the hub keeps the lensed project's entries, each still at its whole-order position.
 * Freshness: `EVENT_INVALIDATION_REGISTRY` (`web/projects/hub/src/app/core/live/hub-live-updates.ts`).
 */
export function injectHubQueueQuery() {
  const projectFilter = injectProjectFilter();
  return injectQuery(() => {
    const project = projectFilter() ?? undefined;
    return {
      queryKey: lensedKey(hubQueueKey, project ?? null),
      queryFn: (): Promise<QueuePeekEntry[]> =>
        drainPages(
          (cursor) => getQueueApiQueueGet({ query: { cursor, limit: DRAIN_LIMIT, project }, throwOnError: false }),
          (page) => page.entries,
        ),
      select: (entries: QueuePeekEntry[]) => entries.map(fromBoardOrderEntry),
      refetchInterval: LIVE_COVERED_POLL_BACKSTOP_MS,
    };
  });
}

/**
 * Hub `GET /api/backlog` read — the `not_ready` list in the hub's explicit
 * reorder order, through TanStack Query and the generated hub client
 * (bzh:generated-client). The read requires `fleet:view`, so `canRead` gates
 * this query's `enabled` — the read must never fire and then discard a 403, it
 * must not fire at all without the permission. Pass the identity's `fleet:view`
 * check as a reactive accessor; reordering the backlog is a separate
 * `queue:reorder` write.
 * Each entry carries its `position`, `graph_id`, and work refs so the board can
 * render and reshape the backlog. The read is keyset-paginated on the hub;
 * {@link drainPages} follows `next_cursor` to exhaustion, the same
 * as {@link injectHubQueueQuery}. Freshness: `EVENT_INVALIDATION_REGISTRY` (`web/projects/hub/src/app/core/live/hub-live-updates.ts`).
 */
export function injectHubBacklogQuery(canRead: () => boolean) {
  const projectFilter = injectProjectFilter();
  return injectQuery(() => {
    const project = projectFilter() ?? undefined;
    return {
      queryKey: lensedKey(hubBacklogKey, project ?? null),
      enabled: canRead(),
      queryFn: (): Promise<BacklogPeekEntry[]> =>
        drainPages(
          (cursor) => getBacklogApiBacklogGet({ query: { cursor, limit: DRAIN_LIMIT, project }, throwOnError: false }),
          (page) => page.entries,
        ),
      select: (entries: BacklogPeekEntry[]) => entries.map(fromBoardOrderEntry),
      refetchInterval: LIVE_COVERED_POLL_BACKSTOP_MS,
    };
  });
}

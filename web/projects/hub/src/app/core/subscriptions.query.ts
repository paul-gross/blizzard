import { injectQuery } from '@tanstack/angular-query-experimental';
import { hubApi } from 'fleet/hub-api';
import { LIVE_COVERED_POLL_BACKSTOP_MS } from 'fleet/shell';

import { hubSubscriptionsKey } from './query-keys';
import { toConsolidatedSubscription } from './subscriptions.translate';

/**
 * Hub `GET /api/subscriptions` read — the tenant's subscriptions consolidated by account fingerprint.
 * Keyed {@link hubSubscriptionsKey}, under `hubRunnersKey`, so every registry invalidation (`runner-changed`, `host-changed`)
 * re-reads it too. Freshness: `EVENT_INVALIDATION_REGISTRY` (`web/projects/hub/src/app/core/live/hub-live-updates.ts`).
 */
export function injectConsolidatedSubscriptionsQuery() {
  return injectQuery(() => ({
    queryKey: hubSubscriptionsKey,
    queryFn: async (): Promise<hubApi.ConsolidatedSubscriptionView[]> => {
      const { data, error } = await hubApi.listSubscriptionsApiSubscriptionsGet({ throwOnError: false });
      if (error) throw error;
      return data?.subscriptions ?? [];
    },
    select: (rows: hubApi.ConsolidatedSubscriptionView[]) => rows.map(toConsolidatedSubscription),
    refetchInterval: LIVE_COVERED_POLL_BACKSTOP_MS,
  }));
}

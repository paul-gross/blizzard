import { sampleMiss, renewalResult, renewalFailure } from 'fleet/runner-shell';
import type { runnerApi } from 'fleet/runner-shell';

import { hostRecordFacts } from './host-record.translate';
import type { HostSubscription } from './host-subscription.domain';

/** Copy the host's subscription facts, and its record's, at the runner read boundary. */
export function runnerSubscription(row: runnerApi.HostSubscriptionView): HostSubscription {
  return {
    slug: row.slug, name: row.name, provider: row.provider,
    condition: sampleMiss(row.condition), miss_reason: sampleMiss(row.miss_reason),
    ok: row.ok ?? null, sampled_at: row.sampled_at ?? null,
    windows_sampled_at: row.windows_sampled_at ?? null,
    windows: (row.windows ?? []).map(({ window, utilization_pct, resets_at, window_seconds }) =>
      ({ window, utilization_pct, resets_at, window_seconds })),
    not_started: [...(row.not_started_windows ?? [])],
    spenders: [...(row.spenders ?? [])], renewal_result: renewalResult(row.renewal_result),
    renewal_failure_reason: renewalFailure(row.renewal_failure_reason),
    renewal_attempted_at: row.renewal_attempted_at ?? null,
    ...hostRecordFacts(row),
  };
}

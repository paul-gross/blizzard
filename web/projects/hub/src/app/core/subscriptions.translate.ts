import type { hubApi } from 'fleet/hub-api';
import { sampleMiss } from 'fleet/shell';

import type { ConsolidatedSubscription } from './subscriptions.domain';

/** A consolidated subscription off the wire, its runners counted once across every member, carrying the hub's own
 * pick of the plan's reading. */
export function toConsolidatedSubscription(wire: hubApi.ConsolidatedSubscriptionView): ConsolidatedSubscription {
  const runners = new Set<string>();
  for (const member of wire.members ?? []) {
    for (const runnerId of member.runners ?? []) runners.add(runnerId);
    if (member.runner_id) runners.add(member.runner_id);
  }
  const members = wire.members ?? [];
  return {
    fingerprint: wire.fingerprint ?? null,
    members: members.map((member) => ({
      hostId: member.host_id ?? null,
      hostName: member.host_name ?? null,
      runnerId: member.runner_id ?? null,
      slug: member.slug,
    })),
    runnerCount: runners.size,
    sampledAt: wire.sampled_at ?? null,
    windows: (wire.windows ?? []).map(({ window, utilization_pct, resets_at, window_seconds }) => ({
      window,
      utilization_pct,
      resets_at,
      window_seconds,
    })),
    lapsed: members.length > 0 && members.every((member) => sampleMiss(member.condition) === 'credential_lapsed'),
  };
}

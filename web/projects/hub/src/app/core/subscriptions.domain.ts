import type { SubscriptionUsage } from 'fleet/core';

/** One owner's place in a consolidated subscription: a host's (by `hostId`, named `hostName`) or a host-less
 * runner's (by `runnerId`). */
export interface ConsolidatedSubscriptionMember {
  readonly hostId: string | null;
  readonly hostName: string | null;
  readonly runnerId: string | null;
  readonly slug: string;
}

/**
 * One plan the tenant spends — the members reporting one account fingerprint, or a lone member with none —
 * how many distinct runners spend it across those members, and the hub's own pick of its reading.
 */
export interface ConsolidatedSubscription {
  readonly fingerprint: string | null;
  readonly members: readonly ConsolidatedSubscriptionMember[];
  readonly runnerCount: number;
  /** The hub's pick of the plan's reading: the newest sample among the members not lapsed, else the newest of any;
   * `null` when no member has been sampled. */
  readonly sampledAt: string | null;
  /** That reading's rate-limit windows. */
  readonly windows: SubscriptionUsage['windows'];
  /** Every member's credential has lapsed — no member can refresh the reading. */
  readonly lapsed: boolean;
}

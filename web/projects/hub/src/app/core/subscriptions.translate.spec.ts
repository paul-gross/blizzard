import type { hubApi } from 'fleet/hub-api';
import { describe, expect, it } from 'vitest';

import { toConsolidatedSubscription } from './subscriptions.translate';

const member = (over: Partial<hubApi.SubscriptionMemberView>): hubApi.SubscriptionMemberView => ({
  condition: null,
  host_id: null,
  host_name: null,
  miss_reason: null,
  missed_at: null,
  name: 'Claude Max',
  runner_id: null,
  runners: [],
  sampled_at: null,
  slug: 'claude',
  ...over,
});

const wire = (members: hubApi.SubscriptionMemberView[], fingerprint: string | null = 'fp'): hubApi.ConsolidatedSubscriptionView => ({
  fingerprint,
  members,
  provider: 'anthropic',
  sampled_at: null,
  windows: [],
});

describe('toConsolidatedSubscription', () => {
  it('carries the fingerprint and each member as a host or host-less runner owner of a slug', () => {
    const out = toConsolidatedSubscription(
      wire([member({ host_id: 'hs_1', runners: ['rn_a'] }), member({ runner_id: 'rn_solo', slug: 'claude-2' })]),
    );

    expect(out.fingerprint).toBe('fp');
    expect(out.members).toEqual([
      { hostId: 'hs_1', hostName: null, runnerId: null, slug: 'claude' },
      { hostId: null, hostName: null, runnerId: 'rn_solo', slug: 'claude-2' },
    ]);
  });

  it('counts each distinct runner once across every member — a host’s runners and a host-less runner alike', () => {
    const out = toConsolidatedSubscription(
      wire([
        member({ host_id: 'hs_1', runners: ['rn_a', 'rn_b'] }),
        member({ host_id: 'hs_2', runners: ['rn_b', 'rn_c'] }),
        member({ runner_id: 'rn_solo' }),
      ]),
    );

    expect(out.runnerCount).toBe(4);
  });

  it('reads a lone member with no fingerprint, and one with no runners counts none', () => {
    const out = toConsolidatedSubscription(wire([member({ host_id: 'hs_1' })], null));

    expect(out).toEqual({
      fingerprint: null,
      members: [{ hostId: 'hs_1', hostName: null, runnerId: null, slug: 'claude' }],
      runnerCount: 0,
      sampledAt: null,
      windows: [],
      lapsed: false,
    });
  });

  it('carries the hub’s own pick of the reading — its windows and sample instant — and lapses only when every member has', () => {
    const window = { window: '5h', utilization_pct: 40, resets_at: '2026-01-01T05:00:00Z', window_seconds: 18000 };
    const out = toConsolidatedSubscription({
      ...wire([member({ host_id: 'hs_1', host_name: 'atlas', condition: 'credential_lapsed' }), member({ host_id: 'hs_2' })]),
      sampled_at: '2026-01-01T01:00:00Z',
      windows: [window],
    });

    expect(out.sampledAt).toBe('2026-01-01T01:00:00Z');
    expect(out.windows).toEqual([window]);
    expect(out.members[0].hostName).toBe('atlas');
    expect(out.lapsed).toBe(false);
    expect(toConsolidatedSubscription(wire([member({ condition: 'credential_lapsed' })])).lapsed).toBe(true);
  });
});

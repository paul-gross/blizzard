import { openUnknown } from 'fleet/core';

import { hostRegistration } from '../core/host-registration.builders';
import type { KnownHostRegistrationState } from '../core/host-registration.domain';
import { hostRegistrationSummary } from './host-registration.model';

describe('hostRegistrationSummary', () => {
  it('is null before the read lands', () => {
    expect(hostRegistrationSummary(undefined)).toBeNull();
  });

  it('counts one held runner in the singular and carries the last answer', () => {
    const summary = hostRegistrationSummary(hostRegistration({
      state: 'registered',
      host_id: 'hs_1',
      held_runner_ids: ['rn_1'],
      answered_at: '2026-07-16T11:59:26.000Z',
      buffered_facts: 0,
      detail: null,
      host_name: null,
      tenant_id: null,
    }));

    expect(summary?.tone).toBe('done');
    expect(summary?.lines).toEqual(['host hs_1', '1 runner held']);
    expect(summary?.answeredAt).toBe('2026-07-16T11:59:26.000Z');
  });

  it('reads version refused with the hub\'s sentence naming what to upgrade', () => {
    const detail = "runner 0.1.4 is older than this hub's oldest supported line, 0.2; upgrade the runner host to 0.2 or later, up to 0.3";
    const summary = hostRegistrationSummary(hostRegistration({ state: 'version_refused', host_id: 'hs_1', detail }));

    expect(summary?.label).toBe('version refused');
    expect(summary?.tone).toBe('needs');
    expect(summary?.lines).toEqual(['host hs_1', detail]);
    expect(summary?.detail).toBe(detail);
  });

  it('counts one buffered fact in the singular', () => {
    expect(hostRegistrationSummary(hostRegistration({ state: 'no_hosts', buffered_facts: 1 }))?.lines).toEqual(['1 fact buffered']);
  });

  it('reads a state this build does not know raw, in the idle tone, rather than throwing', () => {
    const summary = hostRegistrationSummary(
      hostRegistration({ state: { kind: 'unknown', raw: 'suspended' }, detail: 'held for review', host_id: 'hs_1' }),
    );

    expect(summary?.label).toBe('suspended');
    expect(summary?.tone).toBe('idle');
    expect(summary?.state).toBe('suspended');
    expect(summary?.lines).toEqual(['host hs_1', 'held for review']);
  });
});

describe('the registration tone the host light and badge both read', () => {
  const tones: Record<KnownHostRegistrationState, string> = {
    unregistered: 'idle',
    pending: 'waiting',
    registered: 'done',
    refused: 'needs',
    no_hosts: 'waiting',
    unreachable: 'stale',
    version_refused: 'needs',
  };

  it.each(Object.entries(tones))('reads %s in %s', (state, tone) => {
    expect(hostRegistrationSummary(hostRegistration({ state: state as KnownHostRegistrationState }))?.tone).toBe(tone);
  });

  it('reads a state it does not know in idle', () => {
    expect(hostRegistrationSummary(hostRegistration({ state: { kind: 'unknown', raw: 'suspended' } }))?.tone).toBe('idle');
  });
});

describe('the registration label the host badge reads', () => {
  const labels: Record<KnownHostRegistrationState, string> = {
    unregistered: 'unregistered',
    pending: 'pending',
    registered: 'registered',
    refused: 'refused',
    no_hosts: 'hub without hosts',
    unreachable: 'unreachable',
    version_refused: 'version refused',
  };

  it.each(Object.entries(labels))('labels %s as %s', (state, label) => {
    const summary = hostRegistrationSummary(hostRegistration({ state: state as KnownHostRegistrationState }));
    expect(summary?.label).toBe(label);
    expect(summary?.state).toBe(state);
  });

  it('reads an unknown state raw and idle even when its raw word spells a known one', () => {
    const summary = hostRegistrationSummary(hostRegistration({ state: openUnknown('no_hosts') }));
    expect(summary).toMatchObject({ state: 'no_hosts', label: 'no_hosts', tone: 'idle' });
  });
});

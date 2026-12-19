import { compactRef, unlisted } from 'fleet/core';
import { type BeaconTone, type Tone } from 'fleet/kit';

import type { HostRunner } from './host-runner.domain';
import type { IdentityVerdict, RunnerStatus } from './runner-status.domain';

/** Why the hub will not take a runner's work, from its identity verdict, worded once for every surface that shows it. */
export interface IdentityRefusal {
  /** The badge word on the host row. */
  readonly label: string;
  /** The sentence on the hub panel's issue line. */
  readonly issue: string;
  /** The remedy or the hub's reason, for a hover; `null` when there is none. */
  readonly title: string | null;
  /** `needs` for a refusal this build knows; `idle` for a state it does not — read raw, never an alarm. */
  readonly tone: Tone;
}

/** The identity verdict's refusal, `null` while it checks out or goes unchecked. A state this build does not know
 * reads raw, in `idle` (`bzh:frontend-open-vocabulary`). */
export function identityRefusal(identity: IdentityVerdict | null | undefined): IdentityRefusal | null {
  if (!identity) return null;
  const state = identity.state;
  if (typeof state !== 'string') return { label: state.raw, issue: state.raw, title: identity.reason, tone: 'idle' };
  switch (state) {
    case 'unchecked':
    case 'matched':
      return null;
    case 'mismatched':
      return {
        label: 'REFUSING',
        issue: `refusing — its token belongs to ${compactRef(identity.token_runner_id ?? '')}`,
        title: identity.reset_command,
        tone: 'needs',
      };
    case 'refused':
      return {
        label: 'REFUSED',
        issue: 'the hub refuses its token',
        title: [identity.reason, identity.reset_command].filter(Boolean).join(' — ') || null,
        tone: 'needs',
      };
    case 'not_held':
      return { label: 'NOT HELD', issue: 'halted — not held by its host', title: identity.reason ?? null, tone: 'needs' };
    case 'tenant_differs':
      return { label: 'TENANT DIFFERS', issue: "halted — tenant differs from its host's", title: identity.reason ?? null, tone: 'needs' };
    case 'version_refused':
      return { label: 'VERSION REFUSED', issue: 'the hub refuses its version', title: identity.reason ?? null, tone: 'needs' };
    default: {
      const raw = unlisted(state);
      return { label: raw, issue: raw, title: identity.reason ?? null, tone: 'idle' };
    }
  }
}

/** One runner's light, read the same on every surface: red for a halted runner, an unreachable hub, or a known
 * identity refusal; amber while the runner reads itself held (its pause's `effective`); else green. `status` is the
 * runner's own read, `undefined` until it lands, when its pause falls back to the host's report. */
export function runnerLight(runner: Pick<HostRunner, 'state' | 'pause'>, status: RunnerStatus | null | undefined): BeaconTone {
  if (runner.state !== 'serving') return 'red';
  if (status && !status.hub.reachable) return 'red';
  if (identityRefusal(status?.identity)?.tone === 'needs') return 'red';
  const pause = status?.pause ?? runner.pause;
  return pause?.effective ? 'amber' : 'green';
}

/** The runners' hub link folded to one badge: all reachable is `done`, none is `stale`, some is `waiting`. `unread` counts
 * the runners in `total` whose read failed — while any is, none reaching the hub is a count, never `UNREACHABLE`. */
export function hubLink(reachable: number, total: number, unread = 0): { readonly label: string; readonly tone: Tone } {
  if (reachable >= total) return { label: 'CONNECTED', tone: 'done' };
  if (reachable === 0 && unread === 0) return { label: 'UNREACHABLE', tone: 'stale' };
  return { label: `${reachable} / ${total} CONNECTED`, tone: 'waiting' };
}

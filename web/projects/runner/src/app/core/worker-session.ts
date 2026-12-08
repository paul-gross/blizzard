import { openWord } from 'fleet/runner-shell';

import type { KnownLeaseClosureReason, Lease } from './lease.domain';

/** Whether `lease` has ended, as the runner reads it — only a positive `ended` reading ends it; an unrecognized one
 * keeps the lease live. */
export function hasEnded(lease: Pick<Lease, 'liveness'>): boolean {
  return lease.liveness === 'ended';
}

/** Whether `lease` is a live worker — not yet exited or closed. A chunk has at most one. */
export function isLiveLease(lease: Pick<Lease, 'liveness'>): boolean {
  return !hasEnded(lease);
}

/** How a closed lease's closure reads to an operator, by `closure_reason` — every known reason, so a new one
 * fails to compile until it is worded; a reason this build does not know shows as itself. */
const ENDINGS: Readonly<Record<KnownLeaseClosureReason, string>> = 
  {
    transitioned: 'completed',
    reaped: 'timed out',
    failed: 'failed',
    escalated: 'escalated',
    parked: 'parked',
    released: 'released',
    preempted: 'restarted',
};

/**
 * How `lease`'s session ended, in operator wording — `null` while it is live, `exited` once
 * its worker exited without a closure yet, else its closure reason (an unknown reason
 * shows as itself).
 */
export function sessionEnding(lease: Lease): string | null {
  if (!hasEnded(lease)) return null;
  if (lease.state === 'exited') return 'exited';
  const reason = lease.closure_reason;
  if (reason === null) return 'unknown';
  return typeof reason === 'string' ? ENDINGS[reason] : openWord(reason);
}


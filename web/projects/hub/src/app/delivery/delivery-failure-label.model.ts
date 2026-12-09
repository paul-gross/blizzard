import type { BounceCause, FlowOutcome, KnownBounceCause } from 'fleet/chunk-page';
import { openLookup, openWord } from 'fleet/core';

export function deliveryDiagnostic(account: string, cause: string): string {
  return account === cause ? account : `${cause}\n${account}`;
}

const GENERIC = 'delivery failed';

/** The wording of each bounce cause. A turn that bounces ends on the answer its bounce records, so a bounced outcome
 * reads from this table too; a cause or outcome it does not hold reads as itself rather than as a guess. */
const FAILURE_LABELS = openLookup<KnownBounceCause, string>(
  {
    conflict: 'merge conflict',
    'inherited-failure': 'existing check failures',
    'poll-timeout': 'timed out',
    failure: GENERIC,
  },
  (raw) => raw,
);

/** Human wording for a structured delivery failure outcome or bounce cause; no reason reads as a generic failure. */
export function deliveryFailureLabel(value: BounceCause | FlowOutcome | null): string {
  return value === null ? GENERIC : FAILURE_LABELS(openWord(value));
}

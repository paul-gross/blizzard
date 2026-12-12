import type { Urgency } from 'fleet/core';

/** The active tenant default, if one exists. */
export function activeDefaultUrgency(urgencies: readonly Urgency[] | undefined): Urgency | null {
  return urgencies?.find((urgency) => urgency.default && !urgency.retired) ?? null;
}

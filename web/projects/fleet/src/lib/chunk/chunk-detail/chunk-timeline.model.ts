import { harnessName } from '../../core/harness-name';
import type { HistoryRow, StepUsageTotal } from './chunk-timeline-rows';

/** A history row's test id — `history-step` for a transition, `history-<kind>-step` otherwise. */
export function rowTestid(row: Pick<HistoryRow, 'kind'>): string {
  return row.kind === 'transition' ? 'history-step' : `history-${row.kind}-step`;
}

/** What activating a row's `key` emits: `null` when it is the already-selected row (a re-activation
 * clears the selection), else the key itself. */
export function activatedKey(key: string, selectedKey: string | null): string | null {
  return key === selectedKey ? null : key;
}

/** How many grid rows an entry takes — its main row, plus its usage line when it has one, plus a
 * bounce's reason when it names an identity. */
export function rowSpan(hasUsage: boolean, bounceIdentity: string | null | undefined): number {
  return 1 + (hasUsage ? 1 : 0) + (bounceIdentity ? 1 : 0);
}

/** Who ran a step — `xps/r-claude · claude code`: its runner as `runnerLabel` writes it, then its
 * harness; either alone when the other is unrecorded, `null` when neither is. `runnerLabel` is
 * called only when a runner is recorded. */
export function ranBy(u: Pick<StepUsageTotal, 'runnerId' | 'harnessId'>, runnerLabel: (runnerId: string) => string): string | null {
  const runner = u.runnerId !== null ? runnerLabel(u.runnerId) : null;
  const harness = u.harnessId ? harnessName(u.harnessId) : null;
  return [runner, harness].filter((part) => part !== null).join(' · ') || null;
}

import type { Open } from 'fleet/core';

export type KnownSelftestStatus = 'running' | 'passed' | 'failed';
/** A selftest run's status; an unknown one is one this build cannot name. */
export type SelftestStatus = Open<KnownSelftestStatus>;

/** One check's pass/fail result. */
export interface SelftestCheck {
  readonly name: string;
  readonly passed: boolean;
  readonly detail: string;
}

/** A selftest run's current state. `settled` is the runner's own judgment that the run no longer moves,
 * `null` from a runner that does not say. */
export interface SelftestRun {
  readonly id: string;
  readonly harness: string;
  readonly status: SelftestStatus;
  readonly settled: boolean | null;
  readonly checks: readonly SelftestCheck[];
  readonly error: string | null;
}

/** The gardening reporting window, "the last four weeks": `since` is its start as of `nowMs`. The routine pane's
 * trend, sweeps and proposal-count reads slide it, taking {@link windowSince} at each fetch. A pure function of
 * `nowMs` so a spec drives it without a real clock. */
export interface RoutineWindow {
  readonly since: string;
  readonly introducedBoundary: string;
  readonly periodDays: number;
  /** How many days the window reaches back. */
  readonly days: number;
  readonly label: string;
}

const WINDOW_DAYS = 28;
const PERIOD_DAYS = 7;
const DAY_MS = 24 * 60 * 60 * 1000;

export function defaultRoutineWindow(nowMs: number): RoutineWindow {
  const since = new Date(nowMs - WINDOW_DAYS * DAY_MS);
  return {
    since: since.toISOString(),
    introducedBoundary: since.toISOString(),
    periodDays: PERIOD_DAYS,
    days: WINDOW_DAYS,
    label: `last ${WINDOW_DAYS} days`,
  };
}

/** The start of a `days`-wide window ending at `nowMs`. */
export function windowSince(nowMs: number, days: number): string {
  return new Date(nowMs - days * DAY_MS).toISOString();
}

/** The gardening routine panel's reporting window — the trend and measurement reads share
 * one window from `since`, four weeks before the page opened, to the moment of each read. A
 * pure function of `nowMs` so a spec drives it without a real clock. */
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

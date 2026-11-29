import { openLookup, type Open, openWord } from 'fleet/core';
import { type Tone } from 'fleet/kit';

import type { FindingExit, FindingSeverity, FindingState } from './finding.domain';

/** The findings state classification — `exit` and `state` decide it. */

/** Whether a finding has exited — it carries an `exit` (`outflow` or `withdrawn`, or one this build does not know). */
export function isFindingExited(exit: Open<FindingExit> | null | undefined): boolean {
  return exit != null;
}

/** Whether `state` is `'gone'` — still open (not counted as exited anywhere),
 * but flagged for review and rendered tinted. */
export function isFindingGoneFlagged(state: Open<FindingState>): boolean {
  return state === 'gone';
}

/** A finding state → badge tone, on the shared `Tone` ladder, so every surface that
 * shows the state shows it the same color; pinned by `finding-state.spec.ts`'s "tones
 * each state by open, delivered, outflow, or withdrawn". */
const STATE_TONE = openLookup<FindingState, Tone>(
  {
    live: 'running',
    gone: 'waiting',
    delivered: 'takeover',
    resolved: 'done',
    'gone-confirmed': 'done',
    'wont-fix': 'idle',
    'not-a-finding': 'idle',
    superseded: 'idle',
  },
  () => 'idle',
);

/** {@link STATE_TONE}'s lookup, falling back to `idle` for a state this build does
 * not know; pinned by `finding-state.spec.ts`'s "falls back to idle for a state this
 * build does not know". */
export function findingStateTone(state: Open<FindingState>): Tone {
  return STATE_TONE(openWord(state));
}

/** A review-sourced finding's severity → badge tone. */
const SEVERITY_TONE = openLookup<FindingSeverity, Tone>({ blocking: 'needs', 'should-fix': 'waiting' }, () => 'idle');

/** {@link SEVERITY_TONE}'s lookup, falling back to `idle` for a severity this build
 * does not know — {@link findingStateTone}'s own reasoning. */
export function findingSeverityTone(severity: Open<FindingSeverity>): Tone {
  return SEVERITY_TONE(openWord(severity));
}

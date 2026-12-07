import { unlisted } from 'fleet/runner-shell';
import type { Tone } from 'fleet/kit';

import type { HostRunnerState } from './host-runner.domain';

/** A runner state's word and its tone. */
export interface RunnerStateWord {
  readonly label: string;
  readonly tone: Tone;
}

/** How a runner's state is worded: `null` while it serves, an unknown state's raw word. */
export function runnerStateWord(state: HostRunnerState): RunnerStateWord | null {
  if (typeof state !== 'string') return { label: state.raw, tone: 'idle' };
  switch (state) {
    case 'serving':
      return null;
    case 'halted':
      return { label: 'HALTED', tone: 'needs' };
    case 'starting':
      return { label: 'STARTING', tone: 'idle' };
    case 'start_failed':
      return { label: 'START FAILED', tone: 'needs' };
    case 'retired':
      return { label: 'RETIRED', tone: 'idle' };
    default:
      return { label: unlisted(state), tone: 'idle' };
  }
}

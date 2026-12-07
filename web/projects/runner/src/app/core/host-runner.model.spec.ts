import { runnerStateWord } from './host-runner.model';

describe('runnerStateWord', () => {
  it.each([
    ['halted', 'HALTED', 'needs'],
    ['starting', 'STARTING', 'idle'],
    ['start_failed', 'START FAILED', 'needs'],
    ['retired', 'RETIRED', 'idle'],
  ] as const)('words %s as %s', (state, label, tone) => {
    expect(runnerStateWord(state)).toEqual({ label, tone });
  });

  it('words a serving runner not at all, and an unknown state by its raw word', () => {
    expect(runnerStateWord('serving')).toBeNull();
    expect(runnerStateWord({ kind: 'unknown', raw: 'draining' })).toEqual({ label: 'draining', tone: 'idle' });
  });
});

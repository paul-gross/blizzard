import { namePartsText } from '../../core/marks/name-part';
import { activatedKey, ranBy, rowSpan, rowTestid } from './chunk-timeline.model';

describe('rowTestid', () => {
  it('names a transition row history-step', () => {
    expect(rowTestid({ kind: 'transition' })).toBe('history-step');
  });

  it('names every other row by its kind', () => {
    expect(rowTestid({ kind: 'migration' })).toBe('history-migration-step');
    expect(rowTestid({ kind: 'bounce' })).toBe('history-bounce-step');
    expect(rowTestid({ kind: 'restart' })).toBe('history-restart-step');
  });
});

describe('activatedKey', () => {
  it('emits the key of a row that is not selected', () => {
    expect(activatedKey('s2', 's1')).toBe('s2');
    expect(activatedKey('s2', null)).toBe('s2');
  });

  it('clears the selection when the selected row is re-activated', () => {
    expect(activatedKey('s2', 's2')).toBeNull();
  });
});

describe('rowSpan', () => {
  it('spans only the main row with no usage and no bounce identity', () => {
    expect(rowSpan(false, undefined)).toBe(1);
    expect(rowSpan(false, null)).toBe(1);
    expect(rowSpan(false, '')).toBe(1);
  });

  it('adds a line for usage and a line for a bounce identity', () => {
    expect(rowSpan(true, null)).toBe(2);
    expect(rowSpan(false, 'blizzard · PR #3')).toBe(2);
    expect(rowSpan(true, 'blizzard · PR #3')).toBe(3);
  });
});

describe('ranBy', () => {
  const label = (id: string) => [{ text: 'xps' }, { text: '/' }, { text: id }];
  const text = (parts: ReturnType<typeof ranBy>) => parts && namePartsText(parts);

  it('writes the runner, then the harness', () => {
    expect(text(ranBy({ runnerId: 'r-claude', harnessId: 'claude_code' }, label))).toBe('xps/r-claude · claude code');
  });

  it('writes either alone when the other is unrecorded', () => {
    expect(text(ranBy({ runnerId: 'r-claude', harnessId: null }, label))).toBe('xps/r-claude');
    expect(text(ranBy({ runnerId: null, harnessId: 'claude_code' }, label))).toBe('claude code');
  });

  it('treats an empty harness id as unrecorded', () => {
    expect(ranBy({ runnerId: null, harnessId: '' }, label)).toBeNull();
  });

  it('is null, and never labels a runner, when neither is recorded', () => {
    const runnerLabel = vi.fn(label);
    expect(ranBy({ runnerId: null, harnessId: null }, runnerLabel)).toBeNull();
    expect(runnerLabel).not.toHaveBeenCalled();
  });
});

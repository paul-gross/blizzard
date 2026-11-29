import { type Open, openUnknown, openWord } from './open-vocabulary.domain';

type Light = 'red' | 'green';

describe('openWord', () => {
  it('reads a known word as itself', () => {
    expect(openWord<Light>('red')).toBe('red');
  });

  it('reads a future word as the raw text it arrived as', () => {
    const value: Open<Light> = openUnknown('amber');
    expect(value).toEqual({ kind: 'unknown', raw: 'amber' });
    expect(openWord(value)).toBe('amber');
  });

  it('reads an empty raw word back as the empty string', () => {
    expect(openWord<Light>(openUnknown(''))).toBe('');
  });
});

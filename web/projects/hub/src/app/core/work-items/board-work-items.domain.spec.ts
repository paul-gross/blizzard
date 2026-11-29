import { describe, expect, it } from 'vitest';

import { workItemsReadFailed, workRefsKey } from './board-work-items.domain';

describe('workItemsReadFailed', () => {
  it('judges a read failed once any item carries an error', () => {
    expect(workItemsReadFailed([{ error: null }, { error: 'forge said no' }])).toBe(true);
    expect(workItemsReadFailed([{ error: null }])).toBe(false);
    expect(workItemsReadFailed([])).toBe(false);
  });
});

describe('workRefsKey', () => {
  const a = { source: 'hub', ref: '1' };
  const b = { source: 'hub', ref: '2' };

  it('ignores order and repeats', () => {
    expect(workRefsKey([b, a, b])).toBe(workRefsKey([a, b]));
  });

  it('tells apart sets that differ in a source or a ref', () => {
    expect(workRefsKey([a])).not.toBe(workRefsKey([a, b]));
    expect(workRefsKey([a])).not.toBe(workRefsKey([{ source: 'web', ref: '1' }]));
  });
});

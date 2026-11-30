import { describe, expect, it } from 'vitest';

import { rowIds } from './row-ids.model';

describe('rowIds', () => {
  it('lists each row by the named id, in list order', () => {
    const rows = [{ slug: 'b', name: 'x' }, { slug: 'a', name: 'y' }];
    expect(rowIds(rows, 'slug')).toEqual(['b', 'a']);
    expect(rowIds([{ chunkId: 'c1' }], 'chunkId')).toEqual(['c1']);
  });

  it('lists nothing for no rows', () => {
    expect(rowIds([], 'slug')).toEqual([]);
  });
});

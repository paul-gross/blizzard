import { describe, expect, it } from 'vitest';

import { repositionPlacement } from './queue.domain';

describe('repositionPlacement', () => {
  it('asks for the strict gap between rank neighbours with no lens, the head or tail at an edge', () => {
    expect(repositionPlacement('ch_a', 'ch_b', false)).toEqual({ kind: 'gap', afterChunkId: 'ch_a', beforeChunkId: 'ch_b' });
    expect(repositionPlacement(null, 'ch_a', false)).toEqual({ kind: 'gap', afterChunkId: null, beforeChunkId: 'ch_a' });
    expect(repositionPlacement('ch_b', null, false)).toEqual({ kind: 'gap', afterChunkId: 'ch_b', beforeChunkId: null });
  });

  it('asks to land between the visible neighbours under a lens, beside the one at an edge', () => {
    expect(repositionPlacement('ch_a', 'ch_b', true)).toEqual({ kind: 'between', afterChunkId: 'ch_a', beforeChunkId: 'ch_b' });
    expect(repositionPlacement(null, 'ch_a', true)).toEqual({ kind: 'before', anchorChunkId: 'ch_a' });
    expect(repositionPlacement('ch_b', null, true)).toEqual({ kind: 'after', anchorChunkId: 'ch_b' });
    expect(repositionPlacement(null, null, true)).toEqual({ kind: 'front' });
  });
});

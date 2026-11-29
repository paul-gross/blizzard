import { describe, expect, it } from 'vitest';
import { laneStatusWord } from './runner-next-claim.domain';

describe('next claim words', () => {
  it('reads a known lane status as itself and an unknown one raw', () => {
    expect(laneStatusWord({ kind: 'needs_human' })).toBe('needs_human');
    expect(laneStatusWord({ kind: 'unknown', raw: 'orbiting' })).toBe('orbiting');
  });
});

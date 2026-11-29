import type { BoardWorkItems } from './board-work-items.domain';
import { describe, expect, it } from 'vitest';

import {
  carryAnswers,
  failureExpiry,
  keepUnchanged,
  mergeWorkItemBatches,
  stillHeld,
  successExpiry,
  WORK_ITEMS_BATCH_SIZE,
  withinHold,
  workItemBatches,
} from './board-work-items.model';

describe('workItemBatches', () => {
  it('names each id once, sorted, a full batch at a time', () => {
    const ids = Array.from(
      { length: WORK_ITEMS_BATCH_SIZE + 1 },
      (_, i) => `ch_${String(i).padStart(4, '0')}`,
    );
    const batches = workItemBatches([...ids].reverse().concat(ids[0]));

    expect(batches.map((batch) => batch.length)).toEqual([
      WORK_ITEMS_BATCH_SIZE,
      1,
    ]);
    expect(batches.flat()).toEqual(ids);
  });

  it('makes no batch for no ids', () => {
    expect(workItemBatches([])).toEqual([]);
  });
});

describe('mergeWorkItemBatches', () => {
  it('merges answered batches by chunk id and skips one still reading', () => {
    const view: BoardWorkItems = { items: [], failure: null };
    const merged = mergeWorkItemBatches([
      new Map([['ch_a', view]]),
      undefined,
      new Map([['ch_b', view]]),
    ]);

    expect([...merged.keys()]).toEqual(['ch_a', 'ch_b']);
  });
});

describe('holds', () => {
  const minutes = (n: number) => n * 60_000;

  it('places a success between 45 and 75 minutes out by its draw', () => {
    expect(successExpiry(0, 0)).toBe(minutes(45));
    expect(successExpiry(0, 0.5)).toBe(minutes(60));
    expect(successExpiry(0, 1)).toBe(minutes(75));
  });

  it('holds a failure for two minutes, and nothing at or past its expiry', () => {
    expect(failureExpiry(1_000)).toBe(1_000 + minutes(2));
    expect(stillHeld(1_000, 999)).toBe(true);
    expect(stillHeld(1_000, 1_000)).toBe(false);
  });

  it('batches sixteen chunks at a time', () => {
    expect(WORK_ITEMS_BATCH_SIZE).toBe(16);
  });
});

describe('carryAnswers', () => {
  const answer = (readAt: number, title = `at ${readAt}`) => ({ readAt, title });

  it('takes the new answer, keeps the previous one for a chunk not yet answered, and drops one no longer asked', () => {
    const previous = new Map([['a', answer(1)], ['b', answer(2)], ['gone', answer(3)]]);

    expect([...carryAnswers(previous, new Map([['a', answer(10)]]), ['a', 'b', 'new'])]).toEqual([['a', answer(10)], ['b', answer(2)]]);
  });

  it('keeps the previous answer over an earlier read, and takes one read at the same instant', () => {
    const previous = new Map([['a', answer(5)], ['b', answer(5)]]);
    const next = new Map([['a', answer(1)], ['b', answer(5, 'again')]]);

    expect([...carryAnswers(previous, next, ['a', 'b'])]).toEqual([['a', answer(5)], ['b', answer(5, 'again')]]);
  });
});

describe('keepUnchanged', () => {
  const items = (title: string) => ({ title });

  it('keeps the previous map when nothing changed', () => {
    const previous = new Map([['a', items('A')]]);

    expect(keepUnchanged(previous, new Map([['a', items('A')]]))).toBe(previous);
  });

  it('keeps each unchanged object beside a changed or new one', () => {
    const previous = new Map([['a', items('A')], ['b', items('B')]]);
    const next = keepUnchanged(previous, new Map([['a', items('A')], ['b', items('B2')], ['c', items('C')]]));

    expect(next).not.toBe(previous);
    expect(next.get('a')).toBe(previous.get('a'));
    expect(next.get('b')).toEqual(items('B2'));
    expect(next.get('c')).toEqual(items('C'));
  });

  it('answers a new map when an entry went', () => {
    const previous = new Map([['a', items('A')], ['b', items('B')]]);

    expect([...keepUnchanged(previous, new Map([['a', items('A')]])).keys()]).toEqual(['a']);
  });
});

describe('withinHold', () => {
  it('holds a write younger than the hold, and nothing older or never written', () => {
    expect(withinHold(1_000, 1_500, 1_000)).toBe(true);
    expect(withinHold(1_000, 2_000, 1_000)).toBe(false);
    expect(withinHold(0, 10, 1_000)).toBe(false);
  });
});

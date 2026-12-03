import type { AsyncStateQuery } from 'fleet/core';
import type { GraphSummary } from '../../graphs/graph.domain';
import { describe, expect, it } from 'vitest';

import { gardenRoutine, gardenRoutineKeeper } from '../core/routine.builders';
import type { Routine } from '../core/routine.domain';
import { presentRoutineKey, routineListRows } from './gardening-routines-page.model';

const NIGHTLY: Routine = gardenRoutine({
  id: 'rtn_1',
  slug: 'nightly',
  name: 'Nightly sweep',
  graph: 'garden-routine',
  revision: null,
});

const ORPHAN: Routine = { ...NIGHTLY, id: 'rtn_2', slug: 'orphan', name: 'Orphan', graph: 'unminted', retired: true };

const EFFECTIVE_GRAPH: GraphSummary = {
  graphId: 'gr_1',
  name: 'garden-routine',
  createdAt: '2026-01-01T00:00:00Z',
  effective: true,
  lifecycle: 'effective',
  retired: false,
};

describe('presentRoutineKey', () => {
  it('answers null on the bare child route', () => {
    expect(presentRoutineKey(null, [NIGHTLY], false)).toBeNull();
  });

  it('answers the slug while it names a loaded routine', () => {
    expect(presentRoutineKey('nightly', [NIGHTLY, ORPHAN], false)).toBe('nightly');
  });

  it('answers null for a display name, which never keys a routine', () => {
    expect(presentRoutineKey('Nightly sweep', [NIGHTLY], false)).toBeNull();
  });

  it('answers null for a slug no loaded routine carries', () => {
    expect(presentRoutineKey('gone', [NIGHTLY], false)).toBeNull();
  });
});

const query = (state: 'pending' | 'error' | 'success'): AsyncStateQuery => ({
  isPending: () => state === 'pending',
  isError: () => state === 'error',
});

describe('routineListRows', () => {
  it('flags a routine blocked when its graph has no effective mint', () => {
    expect(routineListRows([NIGHTLY, ORPHAN], [EFFECTIVE_GRAPH], query('success'), false, () => null)).toEqual([
      { key: 'nightly', routineId: 'rtn_1', slug: 'nightly', name: 'Nightly sweep', graphName: 'garden-routine', blocked: false, retired: false, kept: false, project: null },
      { key: 'orphan', routineId: 'rtn_2', slug: 'orphan', name: 'Orphan', graphName: 'unminted', blocked: true, retired: true, kept: false, project: null },
    ]);
  });

  it('flags no routine blocked while the graph read is pending', () => {
    expect(routineListRows([ORPHAN], [], query('pending'), false, () => null).map((row) => row.blocked)).toEqual([false]);
  });

  it('flags no routine blocked when the graph read failed', () => {
    expect(routineListRows([ORPHAN], [], query('error'), false, () => null).map((row) => row.blocked)).toEqual([false]);
  });

  it('marks a routine kept when its keptBy is non-empty, and not when it is empty', () => {
    const kept: Routine = { ...NIGHTLY, keptBy: [gardenRoutineKeeper()] };
    expect(routineListRows([kept, ORPHAN], [EFFECTIVE_GRAPH], query('success'), false, () => null).map((r) => r.kept)).toEqual([true, false]);
  });

  it("carries each routine's project marker", () => {
    const marker = { color: 'blue', name: 'Alpha' };
    const [row] = routineListRows([{ ...NIGHTLY, projectId: 'p1' }], [EFFECTIVE_GRAPH], query('success'), true, (id) => (id === 'p1' ? marker : null));
    expect(row.project).toEqual(marker);
  });

  it('answers no rows for no routines', () => {
    expect(routineListRows([], [EFFECTIVE_GRAPH], query('success'), false, () => null)).toEqual([]);
  });
});

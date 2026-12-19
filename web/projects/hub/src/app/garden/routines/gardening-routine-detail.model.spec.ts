import type { AsyncStateQuery } from 'fleet/core';
import { describe, expect, it } from 'vitest';
import type { Graph, GraphNode, GraphSummary } from '../../graphs/graph.domain';
import { fixtureInstant } from 'fleet/testing';

import { gardenRoutine, gardenRoutineKeeper } from '../core/routine.builders';
import {
  gardenMeasurementReading,
  gardenProposalCountsRow,
  gardenScopeLastSwept,
  gardenTrendPeriod,
} from '../core/routine-read.builders';
import type { RoutineProposalCounts, RoutineSweeps, RoutineTrend } from '../core/routine-read.domain';
import { gardenDeliveredSet, gardenRunRow } from '../core/run.builders';
import type { RunRow } from '../core/run.domain';
import type { Routine } from '../core/routine.domain';
import {
  keptByVms,
  modelEffortLabel,
  routineRecentRuns,
  lastSweptRows,
  measurementReadings,
  proposalCountsRows,
  relatedScopeRows,
  routineByRef,
  routineIdNamed,
  routineEffectiveGraph,
  routineOverrideRetired,
  whileEditing,
  routinePanelState,
  routinePanelVm,
  strategySteps,
  trendTotals,
  type RoutinePanelParts,
  routineEditBaseline,
  routineEditOpening,
  routineLifecycleCapture,
} from './gardening-routine-detail.model';

const ROUTINE: Routine = gardenRoutine({
  id: 'rtn_1',
  slug: 'nightly',
  name: 'Nightly sweep',
  graph: 'garden-routine',
  defaultModel: ['claude-sonnet-5'],
  defaultEffort: 'medium',
  revision: null,
});

const OTHER_ROUTINE: Routine = { ...ROUTINE, id: 'rtn_2', slug: 'weekly', name: 'Weekly sweep' };

const EFFECTIVE_GRAPH: GraphSummary = {
  graphId: 'gr_1',
  name: 'garden-routine',
  createdAt: '2026-01-01T00:00:00Z',
  effective: true,
  lifecycle: 'effective',
  retired: false,
};

const SUPERSEDED_GRAPH: GraphSummary = { ...EFFECTIVE_GRAPH, graphId: 'gr_0', effective: false, lifecycle: 'superseded' };

function node(fields: Pick<GraphNode, 'nodeId' | 'name'> & Partial<GraphNode>): GraphNode {
  return {
    executor: 'runner',
    session: 'fresh',
    judgedBy: 'worker',
    prompt: null,
    action: null,
    actionArgs: {},
    checks: [],
    choices: [],
    judgementPrompt: null,
    produces: [],
    retriesExhausted: null,
    retriesMax: null,
    sessionSource: null,
    ...fields,
  };
}

const GRAPH: Graph = {
  graphId: 'gr_1',
  name: 'garden-routine',
  entryNodeId: 'nd_1',
  nodes: [
    node({ nodeId: 'nd_1', name: 'survey', prompt: 'Survey the repo.' }),
    node({ nodeId: 'nd_2', name: 'report' }),
  ],
  edges: [],
  retired: false,
  sessions: [],
};

const SWEEPS: RoutineSweeps = {
  lastSwept: [
    gardenScopeLastSwept({
      scopeSlug: 'blizzard',
      findingSetId: 'fins_1',
      producedAt: '2026-01-10T00:00:00Z',
      revisions: { hub: 'def456', blizzard: 'abc123' },
    }),
    gardenScopeLastSwept({ scopeSlug: 'never-swept' }),
  ],
  measurements: [gardenMeasurementReading({ scopeSlug: 'blizzard', producedAt: '2026-01-10T00:00:00Z', measurement: '3 findings' })],
};

const TREND: RoutineTrend = {
  periods: [
    gardenTrendPeriod({ created: 2, outflow: 1, withdrawn: 0, reopened: 3 }),
    gardenTrendPeriod({ created: 4, outflow: 2, withdrawn: 1, reopened: 0 }),
  ],
};

const PROPOSAL_COUNTS: RoutineProposalCounts = {
  rows: [gardenProposalCountsRow({ open: 2, passed: 1, acceptedWithItem: 3, acceptedWithoutItem: 0, created: 6 })],
};

function query(state: { pending?: boolean; error?: boolean }): AsyncStateQuery {
  return { isPending: () => state.pending ?? false, isError: () => state.error ?? false };
}

const PARTS: RoutinePanelParts = {
  blocked: false,
  graphId: 'gr_1',
  strategy: [{ name: 'survey', prompt: 'Survey the repo.' }],
  trend: undefined,
  measurements: [],
  lastSwept: [],
  windowLabel: 'last 28 days',
  relatedScopes: null,
  overrideRetired: null,
  recentRuns: null,
  recentRunsState: 'loading',
  measurementsState: 'loading',
  keptBy: null,
  keptByState: 'loading',
};

describe('routineIdNamed', () => {
  it('names the selected routine only, never another that shares its slug', () => {
    expect(routineIdNamed(ROUTINE, 'nightly')).toBe('rtn_1');
    expect(routineIdNamed(ROUTINE, 'weekly')).toBeUndefined();
    expect(routineIdNamed(null, 'nightly')).toBeUndefined();
  });
});

describe('routineByRef', () => {
  it('answers null on the bare child route', () => {
    expect(routineByRef(null, [ROUTINE])).toBeNull();
  });

  it('finds the routine the slug names', () => {
    expect(routineByRef({ project: null, slug: 'weekly' }, [ROUTINE, OTHER_ROUTINE])).toBe(OTHER_ROUTINE);
  });

  it('never resolves a routine by its display name', () => {
    expect(routineByRef({ project: null, slug: 'Weekly sweep' }, [ROUTINE, OTHER_ROUTINE])).toBeNull();
  });

  it('answers null for a slug no loaded routine carries', () => {
    expect(routineByRef({ project: null, slug: 'gone' }, [ROUTINE])).toBeNull();
  });
});

describe('routineEffectiveGraph', () => {
  it('answers null with no routine', () => {
    expect(routineEffectiveGraph(null, [EFFECTIVE_GRAPH], false)).toBeNull();
  });

  it('answers null while the graph read is pending', () => {
    expect(routineEffectiveGraph(ROUTINE, [EFFECTIVE_GRAPH], true)).toBeNull();
  });

  it("resolves the effective mint of the routine's graph", () => {
    expect(routineEffectiveGraph(ROUTINE, [SUPERSEDED_GRAPH, EFFECTIVE_GRAPH], false)).toBe(EFFECTIVE_GRAPH);
  });

  it('answers null when the graph has no effective mint', () => {
    expect(routineEffectiveGraph(ROUTINE, [SUPERSEDED_GRAPH], false)).toBeNull();
  });
});

describe('routineOverrideRetired', () => {
  it('answers null with no routine', () => {
    expect(routineOverrideRetired(null, [{ routineId: 'rtn_1', revision: 2, retired: true }])).toBeNull();
  });

  it('answers null when nothing is pending for the routine', () => {
    expect(routineOverrideRetired(ROUTINE, [{ routineId: 'rtn_2', revision: 2, retired: true }])).toBeNull();
  });

  it("answers the pending mutation's retired flag", () => {
    expect(routineOverrideRetired(ROUTINE, [{ routineId: 'rtn_1', revision: 2, retired: true }])).toBe(true);
    expect(routineOverrideRetired(ROUTINE, [{ routineId: 'rtn_1', revision: 2, retired: false }])).toBe(false);
  });
});

describe('strategySteps', () => {
  it('answers no steps before the graph resolves', () => {
    expect(strategySteps(undefined)).toEqual([]);
  });

  it('answers no steps for a graph carrying no nodes', () => {
    expect(strategySteps({ ...GRAPH, nodes: [] })).toEqual([]);
  });

  it('maps each node to its name and prompt, null when it has none', () => {
    expect(strategySteps(GRAPH)).toEqual([
      { name: 'survey', prompt: 'Survey the repo.' },
      { name: 'report', prompt: null },
    ]);
  });
});

describe('measurementReadings', () => {
  it('answers no readings before the sweeps read resolves', () => {
    expect(measurementReadings(undefined)).toEqual([]);
  });

  it('maps each measurement', () => {
    expect(measurementReadings(SWEEPS)).toEqual([
      { scopeSlug: 'blizzard', producedAt: '2026-01-10T00:00:00Z', measurement: '3 findings' },
    ]);
  });
});

describe('lastSweptRows', () => {
  it('answers no rows before the sweeps read resolves', () => {
    expect(lastSweptRows(undefined)).toEqual([]);
  });

  it('renders revisions repo@rev in repo order, and a dash when there are none', () => {
    expect(lastSweptRows(SWEEPS)).toEqual([
      {
        scopeSlug: 'blizzard',
        findingSetId: 'fins_1',
        producedAt: '2026-01-10T00:00:00Z',
        revisions: [{ repo: 'blizzard', revision: 'abc123' }, { repo: 'hub', revision: 'def456' }],
      },
      { scopeSlug: 'never-swept', findingSetId: null, producedAt: null, revisions: [] },
    ]);
  });
});

describe('relatedScopeRows', () => {
  it('answers null until the related-scopes read resolves', () => {
    expect(relatedScopeRows(undefined, ROUTINE)).toBeNull();
  });

  it('answers null with no routine', () => {
    expect(relatedScopeRows(['blizzard'], null)).toBeNull();
  });

  it("marks the routine's own default scope", () => {
    expect(relatedScopeRows(['blizzard', 'docs'], ROUTINE)).toEqual([
      { slug: 'blizzard', isDefault: true },
      { slug: 'docs', isDefault: false },
    ]);
  });
});

describe('proposalCountsRows', () => {
  it('answers no rows before the read resolves', () => {
    expect(proposalCountsRows(undefined)).toEqual([]);
  });

  it('maps each row', () => {
    expect(proposalCountsRows(PROPOSAL_COUNTS)).toEqual([
      {
        origin: 'routine-run',
        proposalClass: 'stale-docstring',
        created: 6,
        open: 2,
        passed: 1,
        acceptedWithItem: 3,
        acceptedWithoutItem: 0,
      },
    ]);
  });

  it('renders an origin this build does not know raw', () => {
    const rows = proposalCountsRows({ rows: [gardenProposalCountsRow({ origin: { kind: 'unknown', raw: 'imported' } })] });
    expect(rows[0].origin).toBe('imported');
  });
});

describe('trendTotals', () => {
  it('sums every period of the window', () => {
    expect(trendTotals(TREND)).toEqual({ created: 6, outflow: 3, withdrawn: 1, reopened: 3 });
  });

  it('answers zeros for a window with no periods', () => {
    expect(trendTotals({ ...TREND, periods: [] })).toEqual({ created: 0, outflow: 0, withdrawn: 0, reopened: 0 });
  });
});

describe('keptByVms', () => {
  it('keeps nothing when the routine carries no keptBy', () => {
    expect(keptByVms(ROUTINE)).toEqual([]);
  });

  it('maps every keeping chore to a row, in the hub’s order', () => {
    const routine: Routine = {
      ...ROUTINE,
      keptBy: [
        gardenRoutineKeeper({ nextMoment: fixtureInstant(14 * 3600) }),
        gardenRoutineKeeper({ cadenceSlug: 'weekly', cadenceName: 'Weekly', choreKey: 'deep' }),
      ],
    };
    expect(keptByVms(routine)).toEqual([
      { cadenceSlug: 'evening', cadenceName: 'Evening', choreKey: 'nightly', nextMoment: fixtureInstant(14 * 3600) },
      { cadenceSlug: 'weekly', cadenceName: 'Weekly', choreKey: 'deep', nextMoment: null },
    ]);
  });
});

describe('routinePanelVm', () => {
  it('answers null with no routine selected', () => {
    expect(routinePanelVm(null, PARTS)).toBeNull();
  });

  it('composes the record and passes the parts through', () => {
    expect(routinePanelVm(ROUTINE, PARTS)).toEqual({
      record: {
        slug: 'nightly',
        name: 'Nightly sweep',
        graphName: 'garden-routine',
        graphId: 'gr_1',
        defaultScopeSlug: 'blizzard',
        modelEffort: 'claude-sonnet-5 · medium',
      },
      blockedReason: null,
      strategy: PARTS.strategy,
      trend: null,
      measurements: [],
      lastSwept: [],
      windowLabel: 'last 28 days',
      relatedScopes: null,
      retired: false,
      renderedRetired: false,
      recentRuns: null,
      recentRunsState: 'loading',
      measurementsState: 'loading',
      keptBy: null,
      keptByState: 'loading',
    });
  });

  it('carries no graph id while the effective graph is unresolved', () => {
    expect(routinePanelVm(ROUTINE, { ...PARTS, graphId: null })?.record.graphId).toBeNull();
  });

  it('defaults an unset model and effort', () => {
    const vm = routinePanelVm({ ...ROUTINE, defaultModel: [], defaultEffort: null }, PARTS);
    expect(vm?.record.modelEffort).toBe('—');
  });

  it("names the routine's graph as the blocked reason", () => {
    expect(routinePanelVm(ROUTINE, { ...PARTS, blocked: true })?.blockedReason).toBe(
      'graph garden-routine has no effective mint',
    );
  });

  it('summarises a resolved trend', () => {
    expect(routinePanelVm(ROUTINE, { ...PARTS, trend: TREND })?.trend).toEqual(trendTotals(TREND));
  });

  it('renders the real retired flag with nothing pending', () => {
    const vm = routinePanelVm({ ...ROUTINE, retired: true }, PARTS);
    expect(vm?.retired).toBe(true);
    expect(vm?.renderedRetired).toBe(true);
  });

  it('renders a pending override over the real retired flag', () => {
    const vm = routinePanelVm(ROUTINE, { ...PARTS, overrideRetired: true });
    expect(vm?.retired).toBe(false);
    expect(vm?.renderedRetired).toBe(true);
  });
});

describe('routinePanelState', () => {
  it('rests empty on the bare child route, whatever the routine read says', () => {
    expect(routinePanelState(null, null, query({ pending: true }), false, false)).toBe('empty');
  });

  it('answers off the routine read while the named routine is unresolved', () => {
    expect(routinePanelState('nightly', null, query({ pending: true }), false, false)).toBe('loading');
    expect(routinePanelState('nightly', null, query({ error: true }), false, false)).toBe('error');
    expect(routinePanelState('gone', null, query({}), false, false)).toBe('empty');
  });

  it('waits on the graph read once the routine resolves', () => {
    expect(routinePanelState('nightly', ROUTINE, query({}), true, false)).toBe('loading');
    expect(routinePanelState('nightly', ROUTINE, query({}), false, true)).toBe('error');
  });

  it('is ready once the routine and the graph read resolve', () => {
    expect(routinePanelState('nightly', ROUTINE, query({}), false, false)).toBe('ready');
  });
});

describe('modelEffortLabel', () => {
  it('merges the model and effort into one fact', () => {
    expect(modelEffortLabel(['opus'], 'high')).toBe('opus · high');
    expect(modelEffortLabel(['opus', 'sonnet'], 'medium')).toBe('opus, sonnet · medium');
  });

  it('dashes a part the routine leaves unset, and reads a single dash when both are', () => {
    expect(modelEffortLabel([], 'high')).toBe('— · high');
    expect(modelEffortLabel(['opus'], null)).toBe('opus · —');
    expect(modelEffortLabel([], null)).toBe('—');
  });
});

function runRow(chunkId: string, routineSlug: string, mintedAt: string, added: number[]): RunRow {
  return gardenRunRow({
    chunkId,
    routineSlug,
    mintedAt,
    scopeSlug: 'hub-api',
    mode: 'delta',
    delivered: added.map((addedCount) => gardenDeliveredSet({ addedCount })),
  });
}

describe('routineRecentRuns', () => {
  const runs = [
    runRow('ch_1', 'nightly', '2026-03-01T00:00:00Z', [2]),
    runRow('ch_2', 'weekly', '2026-03-04T00:00:00Z', [9]),
    runRow('ch_3', 'nightly', '2026-03-05T00:00:00Z', [1, 3]),
  ];

  it("keeps the routine's own runs, newest first, counting the findings each added", () => {
    expect(routineRecentRuns(runs, { project: null, slug: 'nightly' })).toEqual([
      { chunkId: 'ch_3', scopeSlug: 'hub-api', mode: 'delta', findings: 4, mintedAt: '2026-03-05T00:00:00Z' },
      { chunkId: 'ch_1', scopeSlug: 'hub-api', mode: 'delta', findings: 2, mintedAt: '2026-03-01T00:00:00Z' },
    ]);
  });

  it("matches runs by the routine's slug, never its display name", () => {
    expect(routineRecentRuns(runs, { project: null, slug: 'Nightly sweep' })).toEqual([]);
  });

  it("keeps two projects' same-slug routines apart", () => {
    const both = [
      gardenRunRow({ chunkId: 'ch_b', routineSlug: 'nightly', projectSlug: 'blizzard', projectId: 'p_b' }),
      gardenRunRow({ chunkId: 'ch_w', routineSlug: 'nightly', projectSlug: 'winter', projectId: 'p_w' }),
    ];
    expect(routineRecentRuns(both, { project: 'winter', slug: 'nightly' })?.map((r) => r.chunkId)).toEqual(['ch_w']);
    expect(routineRecentRuns(both, { project: 'blizzard', slug: 'nightly' })?.map((r) => r.chunkId)).toEqual(['ch_b']);
  });

  it('answers null while the runs read is pending or no routine is selected', () => {
    expect(routineRecentRuns(undefined, { project: null, slug: 'nightly' })).toBeNull();
    expect(routineRecentRuns(runs, null)).toBeNull();
  });

});

describe('whileEditing', () => {
  it('answers the value only while a baseline is held', () => {
    expect(whileEditing({ id: 'rtn_1' }, 'graph')).toBe('graph');
    expect(whileEditing(null, 'graph')).toBeNull();
  });
});

describe('routineEditBaseline', () => {
  it('captures the selected routine at its revision, null with none or no revision', () => {
    const routine = gardenRoutine({ slug: 'docs', revision: 3 });
    expect(routineEditBaseline(routine)).toEqual({
      id: routine.id,
      revision: 3,
      draft: { graph: routine.graph, urgency: routine.defaultUrgency ?? '' },
    });
    expect(routineEditBaseline(gardenRoutine({ slug: 'docs', revision: null }))).toBeNull();
    expect(routineEditBaseline(null)).toBeNull();
  });
});

describe('routineEditOpening', () => {
  const draft = { graph: 'sweep', urgency: 'low' };

  it('opens on a copy of the baseline draft', () => {
    expect(routineEditOpening(draft)).toEqual(draft);
    expect(routineEditOpening(draft)).not.toBe(draft);
  });
});

describe('routineLifecycleCapture', () => {
  it('captures the routine id and revision, null with none selected', () => {
    expect(routineLifecycleCapture(gardenRoutine({ slug: 'docs', revision: 4 }))).toEqual({ routineId: 'rtn_docs', revision: 4 });
    expect(routineLifecycleCapture(gardenRoutine({ slug: 'docs', revision: null }))).toEqual({ routineId: 'rtn_docs', revision: null });
    expect(routineLifecycleCapture(null)).toBeNull();
  });
});

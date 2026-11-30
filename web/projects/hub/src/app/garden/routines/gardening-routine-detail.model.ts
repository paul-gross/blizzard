import { type AsyncStateQuery, restingAsyncState, openWord } from 'fleet/core';
import { type KitAsyncStateValue } from 'fleet/kit';
import { type EditBaseline } from 'fleet/forms';
import type { Routine, RoutineEditDraft } from '../core/routine.domain';
import { toEditBaseline } from '../core/routine.translate';
import type { RoutineProposalCounts, RoutineSweeps, RoutineTrend } from '../core/routine-read.domain';
import type { RunRow } from '../core/run.domain';
import type { Graph, GraphSummary } from '../../graphs/graph.domain';
import { effectiveGraphByName } from './gardening-effective-graph';
import type { RoutineLifecycleVars } from './routine-lifecycle.mutations';
import type {
  KeptByVm,
  LastSweptRowVm,
  MeasurementReadingVm,
  RecentRunVm,
  RelatedScopeVm,
  RoutinePanelVm,
  StrategyStepVm,
  TrendSummaryVm,
} from './routine-panel';
import type { ProposalCountsRowVm } from './routine-proposal-counts';

/** The routine `slug` names, or `null` when `slug` is `null` (the bare child route)
 * or names no loaded routine. Routines are keyed by their immutable `slug`; `name` is only what one reads as. */
export function routineBySlug(slug: string | null, routines: readonly Routine[]): Routine | null {
  return slug === null ? null : (routines.find((r) => r.slug === slug) ?? null);
}

/** The effective graph `routine` runs against — `null` with no routine, or while the
 * graph read is still pending (see {@link effectiveGraphByName}). */
export function routineEffectiveGraph(
  routine: Routine | null,
  graphs: readonly GraphSummary[],
  graphsPending: boolean,
): GraphSummary | null {
  if (routine === null) return null;
  return effectiveGraphByName(graphs, graphsPending, routine.graph);
}

/** `routine`'s `retired` flag as it will read once a pending Retire/Enable settles
 * (`bzh:frontend-pending-override`) — `null` with no routine or nothing pending for it. */
export function routineOverrideRetired(
  routine: Routine | null,
  pending: readonly RoutineLifecycleVars[],
): boolean | null {
  if (routine === null) return null;
  const vars = pending.find((v) => v.routineId === routine.id);
  return vars ? vars.retired : null;
}

/** The read-only strategy steps of the routine's effective graph, in node order. */
export function strategySteps(graph: Graph | undefined): readonly StrategyStepVm[] {
  return (graph?.nodes ?? []).map((n) => ({ name: n.name, prompt: n.prompt }));
}

/** The window's measurement readings, one per sweep that produced one. */
export function measurementReadings(sweeps: RoutineSweeps | undefined): readonly MeasurementReadingVm[] {
  return (sweeps?.measurements ?? []).map((m) => ({
    scopeSlug: m.scopeSlug,
    producedAt: m.producedAt,
    measurement: m.measurement,
  }));
}

/** Each related scope's last sweep, its revisions rendered `repo@rev` in repo order —
 * `—` when the sweep pinned no revision. */
export function lastSweptRows(sweeps: RoutineSweeps | undefined): readonly LastSweptRowVm[] {
  return (sweeps?.lastSwept ?? []).map((row) => ({
    scopeSlug: row.scopeSlug,
    findingSetId: row.findingSetId,
    producedAt: row.producedAt,
    revisionsLabel:
      Object.entries(row.revisions)
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([repo, rev]) => `${repo}@${rev}`)
        .join(', ') || '—',
  }));
}

/** The routine's related scopes, each marked whether it is the routine's own default —
 * `null` until the related-scopes read resolves, or with no routine. */
export function relatedScopeRows(
  slugs: readonly string[] | undefined,
  routine: Routine | null,
): readonly RelatedScopeVm[] | null {
  if (slugs === undefined || routine === null) return null;
  return slugs.map((slug) => ({ slug, isDefault: slug === routine.defaultScope }));
}

/** The proposal-counts table's rows, one per origin and class. */
export function proposalCountsRows(counts: RoutineProposalCounts | undefined): readonly ProposalCountsRowVm[] {
  return (counts?.rows ?? []).map((row) => ({
    origin: openWord(row.origin),
    proposalClass: row.proposalClass,
    created: row.created,
    open: row.open,
    passed: row.passed,
    acceptedWithItem: row.acceptedWithItem,
    acceptedWithoutItem: row.acceptedWithoutItem,
  }));
}

/** The trend read summed across every period of the window. */
export function trendTotals(trend: RoutineTrend): TrendSummaryVm {
  return {
    created: trend.periods.reduce((sum, p) => sum + p.created, 0),
    outflow: trend.periods.reduce((sum, p) => sum + p.outflow, 0),
    withdrawn: trend.periods.reduce((sum, p) => sum + p.withdrawn, 0),
    reopened: trend.periods.reduce((sum, p) => sum + p.reopened, 0),
  };
}

/**
 * The default model and effort as one fact: `opus · high`, several models joined by commas. A part the routine leaves
 * unset reads `—`, and both unset read a single `—`.
 */
export function modelEffortLabel(models: readonly string[], effort: string | null): string {
  if (models.length === 0 && effort === null) return '—';
  return `${models.length > 0 ? models.join(', ') : '—'} · ${effort ?? '—'}`;
}

/** The routine `slug`'s runs in the runs window, newest first, each with the findings its delivered sets added — `null`
 * while the runs read is pending. */
export function routineRecentRuns(runs: readonly RunRow[] | undefined, slug: string | null): readonly RecentRunVm[] | null {
  if (runs === undefined || slug === null) return null;
  return runs
    .filter((run) => run.routineSlug === slug)
    .sort((a, b) => Date.parse(b.mintedAt) - Date.parse(a.mintedAt))
    .map((run) => ({
      chunkId: run.chunkId,
      scopeSlug: run.scopeSlug,
      mode: openWord(run.mode),
      findings: run.delivered.reduce((sum, set) => sum + set.addedCount, 0),
      mintedAt: run.mintedAt,
    }));
}

/** The Runs fact: how many runs the window holds, labelled with it — `3 in the last 28 days`; `null` while pending. */
export function routineRunsLabel(recent: readonly RecentRunVm[] | null, windowLabel: string): string | null {
  return recent === null ? null : `${recent.length} in the ${windowLabel}`;
}

/** The chores keeping `routine`, one row each, as the hub serves them on its `kept_by`; `null` with no routine selected. */
export function keptByVms(routine: Pick<Routine, 'keptBy'> | null): readonly KeptByVm[] | null {
  if (routine === null) return null;
  return routine.keptBy.map((k) => ({
    cadenceSlug: k.cadenceSlug,
    cadenceName: k.cadenceName,
    choreKey: k.choreKey,
    nextMoment: k.nextMoment,
  }));
}

/** Everything {@link routinePanelVm} composes beside the routine itself. */
export interface RoutinePanelParts {
  readonly blocked: boolean;
  readonly strategy: readonly StrategyStepVm[];
  readonly trend: RoutineTrend | undefined;
  readonly measurements: readonly MeasurementReadingVm[];
  readonly lastSwept: readonly LastSweptRowVm[];
  readonly windowLabel: string;
  readonly relatedScopes: readonly RelatedScopeVm[] | null;
  readonly overrideRetired: boolean | null;
  readonly recentRuns: readonly RecentRunVm[] | null;
  readonly recentRunsState: KitAsyncStateValue;
  readonly measurementsState: KitAsyncStateValue;
  readonly keptBy: readonly KeptByVm[] | null;
  readonly keptByState: KitAsyncStateValue;
}

/** The routine panel's view model — `null` with no routine selected. `renderedRetired`
 * reads the pending override while one names this routine, else its real flag. */
export function routinePanelVm(routine: Routine | null, parts: RoutinePanelParts): RoutinePanelVm | null {
  if (routine === null) return null;
  return {
    record: {
      slug: routine.slug,
      name: routine.name,
      graphName: routine.graph,
      defaultScopeSlug: routine.defaultScope,
      modelEffort: modelEffortLabel(routine.defaultModel, routine.defaultEffort),
    },
    blockedReason: parts.blocked ? `graph ${routine.graph} has no effective mint` : null,
    strategy: parts.strategy,
    trend: parts.trend ? trendTotals(parts.trend) : null,
    measurements: parts.measurements,
    lastSwept: parts.lastSwept,
    windowLabel: parts.windowLabel,
    relatedScopes: parts.relatedScopes,
    retired: routine.retired,
    renderedRetired: parts.overrideRetired ?? (routine.retired),
    recentRuns: parts.recentRuns,
    recentRunsState: parts.recentRunsState,
    measurementsState: parts.measurementsState,
    runsLabel: routineRunsLabel(parts.recentRuns, parts.windowLabel),
    keptBy: parts.keptBy,
    keptByState: parts.keptByState,
  };
}

/** The routine panel's async state, gated only on what the record and its blocked
 * flag need: "nothing selected" rests as `'empty'`; an unresolved routine answers off
 * the routine read; a resolved one waits on the graph read, so a graph-list failure
 * never reads as a confident "blocked". */
export function routinePanelState(
  routineSlug: string | null,
  selected: Routine | null,
  routinesQuery: AsyncStateQuery,
  graphsPending: boolean,
  graphsError: boolean,
): KitAsyncStateValue {
  if (selected === null) return restingAsyncState(routineSlug === null, routinesQuery, true);
  if (graphsPending) return 'loading';
  if (graphsError) return 'error';
  return 'ready';
}

/** The inline edit's value — its field tree, or the open field — while it holds a baseline, else `null`. */
export function whileEditing<T>(baseline: unknown, value: T): T | null {
  return baseline === null ? null : value;
}

/** What an inline edit of the selected routine starts from — `null` with none selected, or one with no revision. */
export function routineEditBaseline(routine: Routine | null): EditBaseline<RoutineEditDraft> | null {
  return routine === null ? null : toEditBaseline(routine);
}

/** The draft an inline edit opens on: the baseline's own, with an urgency edit's choice in place of its urgency. */
export function routineEditOpening(draft: RoutineEditDraft, urgency: string | null): RoutineEditDraft {
  return { ...draft, ...(urgency === null ? {} : { urgency }) };
}

/** The routine and revision a retire or enable confirmation acts on — `null` with no routine selected. */
export function routineLifecycleCapture(
  routine: Routine | null,
): { readonly routineId: string; readonly revision: number | null } | null {
  return routine === null ? null : { routineId: routine.id, revision: routine.revision };
}

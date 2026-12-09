import { asyncState, type AsyncStateQuery, formatAbsolute, openWord } from 'fleet/core';
import { type KitAsyncStateValue } from 'fleet/kit';

import { type Cadence, type CadenceAttention, type CadenceErrand, type Chore } from '../core/cadence.domain';
import { toChoresBaseline } from '../core/cadence.translate';
import { type GardenProjectOwned, type GardenRecordRef, recordMatches, recordRef, sameRecord } from '../core/garden-record.domain';
import type { ChoresBaseline } from './chore.service';
import type { CadenceLifecycleVars } from './cadence-lifecycle.mutations';
import type { AttentionVm, CadencePanelVm, ChorePanelVm, ErrandRowVm } from './cadence-panel';
import { attentionReasonLabel, choreModeLabel, errandStateLook } from './cadence-vocabulary';
import { rhythmText } from './gardening-cadences-page.model';

/** The cadence `ref` names — by its project and slug on All, by its slug under a lens — or `null` on the bare child
 * route or for a reference no loaded cadence holds. */
export function cadenceByRef(ref: GardenRecordRef | null, cadences: readonly Cadence[]): Cadence | null {
  return ref === null ? null : (cadences.find((c) => recordMatches(ref, c)) ?? null);
}

/** `cadence`'s `retired` flag as it reads once a pending retire or enable of it settles — `null` while none is. */
export function cadenceOverrideRetired(
  cadence: Cadence | null,
  pending: readonly CadenceLifecycleVars[],
): boolean | null {
  if (cadence === null) return null;
  const vars = pending.find((v) => v.cadenceId === cadence.id);
  return vars ? vars.retired : null;
}

/** One attention entry as the panel lists it: what it stops, and why. */
export function attentionVm(attention: CadenceAttention): AttentionVm {
  return { chore: attention.chore, scope: attention.scope, reason: attentionReasonLabel(openWord(attention.reason)) };
}

/** One errand as a chore's table row: its scope, state, last run, when it is next due, and why it is stopped. */
export function errandRow(errand: CadenceErrand): ErrandRowVm {
  return {
    scope: errand.scope,
    ...errandStateLook(openWord(errand.state)),
    lastRunChunkId: errand.lastRun?.chunkId ?? null,
    lastRunAt: errand.lastRun?.scheduledAt ?? null,
    dueAt: errand.dueAt,
    attention: errand.attention.map((a) => attentionReasonLabel(openWord(a.reason))).join('; '),
  };
}

/** The cadence's chores, each with its own errands and read state. */
export function choreRows(cadence: Cadence, errands: readonly CadenceErrand[] | undefined, query: AsyncStateQuery): readonly ChorePanelVm[] {
  return cadence.chores.map((chore) => ({
    id: chore.id,
    key: chore.key,
    routine: chore.routine,
    allScopes: chore.scopes === 'all',
    mode: choreModeLabel(openWord(chore.mode)),
    promote: chore.promote,
    note: chore.note,
    heldMode: openWord(chore.mode),
    errands: (errands ?? []).filter((e) => e.chore === chore.key).map(errandRow),
    errandsState: asyncState(query, !(errands ?? []).some((e) => e.chore === chore.key)),
  }));
}

/** The cadence panel's view model — `null` with no cadence selected. */
export function cadencePanelVm(
  cadence: Cadence | null,
  overrideRetired: boolean | null,
  errands: readonly CadenceErrand[] | undefined,
  query: AsyncStateQuery = { isPending: () => errands === undefined, isError: () => false },
): CadencePanelVm | null {
  if (cadence === null) return null;
  return {
    cadenceId: cadence.id,
    slug: cadence.slug,
    name: cadence.name,
    revision: cadence.revision,
    retired: cadence.retired,
    renderedRetired: overrideRetired ?? cadence.retired,
    rhythm: rhythmText(cadence),
    nextMoment: cadence.nextMoments[0] ? { iso: cadence.nextMoments[0], text: formatAbsolute(cadence.nextMoments[0]) } : null,
    attention: cadence.attention.map(attentionVm),
    chores: choreRows(cadence, errands, query),
  };
}

/** The edit's field tree while an edit is under way — while it holds a baseline — else `null`. */
export function whileEditing<T>(baseline: unknown, tree: T): T | null {
  return baseline === null ? null : tree;
}

/** One chore edit under way: what it started from, and the key of the chore it edits. */
export interface ChoreSession {
  readonly baseline: ChoresBaseline;
  readonly key: string;
}

/** The chore form the panel renders for `session` over `tree`, offering `scopeOptions` in `scopesState`, else `null`. */
export function choreFormVm<T>(
  session: ChoreSession | null,
  tree: T,
  scopeOptions: readonly string[],
  scopesState: KitAsyncStateValue,
): {
  readonly key: string;
  readonly form: T;
  readonly scopeOptions: readonly string[];
  readonly scopesState: KitAsyncStateValue;
} | null {
  return session === null ? null : { key: session.key, form: tree, scopeOptions, scopesState };
}

/**
 * Where a chore edit's scope options stand: the routine list's own state first, then — once it names the chore's
 * routine — its linked-scopes read; a routine the list does not name offers only the chosen scopes, so no read is owed.
 */
export function choreScopesState(
  routines: AsyncStateQuery,
  routineId: string | null,
  routineScopes: AsyncStateQuery,
  options: readonly string[],
): KitAsyncStateValue {
  if (routines.isPending()) return 'loading';
  if (routines.isError()) return 'error';
  if (routineId === null) return options.length === 0 ? 'empty' : 'ready';
  return asyncState(routineScopes, options.length === 0);
}

/** The id of the routine slugged `slug` (trimmed) in the cadence's own project, `null` while `routines` holds none such.
 * A chore names its routine by slug inside the cadence's project, so a same-slug routine of another project is no match. */
export function routineIdBySlug(
  slug: string,
  routines: readonly (GardenProjectOwned & { readonly id: string; readonly slug: string })[],
  cadence: GardenProjectOwned | null,
): string | null {
  const wanted = recordRef(cadence ?? { projectId: null, projectSlug: null }, slug.trim());
  return routines.find((r) => sameRecord(recordRef(r, r.slug), wanted))?.id ?? null;
}

/** The scopes a chore edit offers: those linked to its routine, then any chosen scope the routine no longer links. */
export function choreScopeOptions(linked: readonly string[], chosen: readonly string[]): readonly string[] {
  return [...linked, ...chosen.filter((s) => !linked.includes(s))];
}

/** The chore keyed `key` in the shown cadence's chores, `null` with no cadence shown or no such chore. */
export function cadenceChore(cadence: Cadence | null, key: string): Chore | null {
  return cadence === null ? null : baselineChore(toChoresBaseline(cadence), key);
}

/** The chore keyed `key` in `baseline`, `null` when it holds none. */
export function baselineChore(baseline: ChoresBaseline, key: string): Chore | null {
  return baseline.draft.find((chore) => chore.key === key) ?? null;
}

/** The cadence and revision a retire or enable confirmation acts on, captured as it opens; `null` with no cadence. */
export function cadenceLifecycleCapture(cadence: Cadence | null): { readonly cadenceId: string; readonly revision: number } | null {
  return cadence === null ? null : { cadenceId: cadence.id, revision: cadence.revision };
}

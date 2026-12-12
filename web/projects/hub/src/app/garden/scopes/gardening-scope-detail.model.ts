import { type GardenRecordRef, recordKey, recordMatches, recordRef } from '../core/garden-record.domain';
import type { Scope, ScopeDescriptionBaseline, ScopeRoutine } from '../core/scope.domain';
import { scopeDescriptionBaseline } from '../core/scope.translate';
import type { ScopeLifecycleVars } from './scope-lifecycle.mutations';
import type { ScopeSweptVm } from './scope-list';
import type { RelatedRoutineVm, ScopePanelVm } from './scope-panel';

/** The scope `ref` names — by its project and slug on All, by its slug under a lens — or `null` when `ref` is `null`
 * (the bare child route) or names no loaded scope. */
export function scopeByRef(ref: GardenRecordRef | null, scopes: readonly Scope[]): Scope | null {
  return ref === null ? null : (scopes.find((s) => recordMatches(ref, s)) ?? null);
}

/** The scope's related routines, each resolved to its name (its id when the routine
 * read does not carry it) and marked whether this scope is that routine's own default —
 * `null` until both the related-routines read and the routine read resolve, or with no
 * scope. */
export function relatedRoutineRows(
  ids: readonly string[] | undefined,
  scope: Scope | null,
  routines: readonly ScopeRoutine[] | undefined,
): readonly RelatedRoutineVm[] | null {
  if (ids === undefined || scope === null || routines === undefined) return null;
  const routinesById = new Map(routines.map((r) => [r.routineId, r]));
  return ids.map((id) => {
    const routine = routinesById.get(id);
    return { slug: routine?.slug ?? id, name: routine?.name ?? id, isDefault: routine?.defaultScopeSlug === scope.slug };
  });
}

/** `scope`'s `retired` flag as it will read once a pending Retire/Enable settles
 * (`bzh:frontend-pending-override`) — `null` with no scope or nothing pending for it. */
export function scopeOverrideRetired(scope: Scope | null, pending: readonly ScopeLifecycleVars[]): boolean | null {
  if (scope === null) return null;
  const key = recordKey(recordRef(scope, scope.slug));
  const vars = pending.find((v) => recordKey(v.scope) === key);
  return vars ? vars.retired : null;
}

/** The scope panel's view model — `null` with no scope selected. `renderedRetired`
 * reads the pending override while one names this scope, else its real flag. */
export function scopePanelVm(
  scope: Scope | null,
  overrideRetired: boolean | null,
  relatedRoutines: readonly RelatedRoutineVm[] | null,
  swept: ScopeSweptVm | null,
): ScopePanelVm | null {
  if (scope === null) return null;
  const real = scope.retired;
  return {
    slug: scope.slug,
    description: scope.description,
    retired: real,
    renderedRetired: overrideRetired ?? real,
    relatedRoutines,
    swept,
  };
}

/**
 * The names of the other projects holding a scope of `scope`'s slug, by name — a slug is unique only inside its
 * project, so these are different records sharing a name. Empty with no scope, or one the hub gave no project.
 */
export function sameSlugProjects(scope: Scope | null, tenantScopes: readonly Scope[]): readonly string[] {
  if (scope === null || scope.projectId === null) return [];
  const names = tenantScopes
    .filter((other) => other.slug === scope.slug && other.projectId !== null && other.projectId !== scope.projectId)
    .map((other) => other.projectName ?? other.projectId ?? '');
  return [...new Set(names)].sort((a, b) => a.localeCompare(b));
}

/** What tells one scope record from another: its slug names it only inside its project. */
export function scopeIdentity(scope: Scope | null): string | null {
  return scope === null ? null : `${scope.projectId ?? ''}/${scope.slug}`;
}

/** What a description edit of `scope` would start from; `null` with no scope, or one with no revision to guard it. */
export function scopeEditBaseline(scope: Scope | null): ScopeDescriptionBaseline | null {
  return scope === null ? null : scopeDescriptionBaseline(scope);
}

/** The scope and revision a retire or enable confirmation acts on, captured as it opens: the scope's whole reference,
 * since its bare slug can name a scope in each project. `null` with no scope. */
export function scopeLifecycleCapture(
  scope: Scope | null,
): { readonly scope: GardenRecordRef; readonly revision: number | null } | null {
  return scope === null ? null : { scope: recordRef(scope, scope.slug), revision: scope.revision };
}

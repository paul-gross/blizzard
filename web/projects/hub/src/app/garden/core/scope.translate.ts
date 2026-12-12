// bzh:frontend-domain-boundary — the one place a scope's wire is read and its description edit written and refused.
import type { RefusalMap } from 'fleet/forms';
import type { RoutineView, RunRowView, ScopeView } from 'fleet/hub-api';

import { recordKey, recordRef } from './garden-record.domain';
import {
  type Scope,
  type ScopeDescriptionBaseline,
  type ScopeDescriptionDraft,
  scopeDescriptionDraft,
  type ScopeRoutine,
  type ScopeSweep,
} from './scope.domain';

/** A scope as the domain holds it. A project's name falls back to its slug, so a chip never shows a bare id. */
export function fromScopeView(wire: ScopeView): Scope {
  return {
    slug: wire.slug,
    description: wire.description,
    retired: wire.retired ?? false,
    revision: wire.revision ?? null,
    projectId: wire.project_id ?? null,
    projectSlug: wire.project_slug ?? null,
    projectName: wire.project_name ?? wire.project_slug ?? null,
  };
}

/** A routine as a scope's panel names it. */
export function fromRoutineView(wire: RoutineView): ScopeRoutine {
  return {
    routineId: wire.routine_id,
    slug: wire.slug,
    name: wire.name,
    defaultScopeSlug: wire.default_scope_slug ?? null,
  };
}

/** A run as the sweep of its scope. */
export function toScopeSweep(wire: RunRowView): ScopeSweep {
  return {
    scopeSlug: wire.scope_slug,
    projectId: wire.project_id ?? null,
    projectSlug: wire.project_slug ?? null,
    mintedAt: wire.minted_at,
  };
}

/**
 * What an edit of `scope`'s description starts from: its reference, the revision it was read at, and its draft, from
 * that one read. `null` when the scope has no revision — nothing to guard an edit with, so none is offered.
 */
export function scopeDescriptionBaseline(scope: Scope): ScopeDescriptionBaseline | null {
  if (scope.revision === null) return null;
  const ref = recordRef(scope, scope.slug);
  return { id: recordKey(ref), scope: ref, revision: scope.revision, draft: scopeDescriptionDraft(scope) };
}

/** What a description edit is sent as: the trimmed description. */
export interface ScopeDescriptionRequest {
  readonly description: string;
}

/** A draft as the edit request. */
export function toScopeDescriptionRequest(draft: ScopeDescriptionDraft): ScopeDescriptionRequest {
  return { description: draft.description.trim() };
}

/** How the hub's refusals of a description edit reach the draft: its own field on the field, anything else on the form
 * line. */
export const SCOPE_DESCRIPTION_REFUSALS: RefusalMap<ScopeDescriptionDraft> = {
  field: (path) => (path === 'description' ? 'description' : null),
  kinds: {},
};

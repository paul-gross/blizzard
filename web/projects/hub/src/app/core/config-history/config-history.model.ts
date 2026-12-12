import { fieldDiffRows } from './config-field-diff.model';
import type { ConfigChange, ConfigChangePage } from './config-history.domain';

/** Who made a change, as a person reads it: the hub's name for the acting member, else the actor as recorded (the hub
 * itself, a removed member). */
export function changeActor(change: ConfigChange): string {
  return change.actor_name ?? change.actor;
}

/** Who last changed a record, and through which door — its newest change row. */
export interface LastChangeVm {
  readonly revision: number;
  readonly at: string;
  readonly actor: string;
  readonly door: string;
}

/** One row of a record's Revisions list. */
export interface RevisionRowVm {
  readonly id: number;
  readonly revision: number;
  readonly op: string;
  /** The fields this revision changed, comma-joined — empty for a change that
   * carries no field diff (a secret's value replace). */
  readonly fields: string;
  readonly at: string;
  readonly actor: string;
  /** The recorded actor id, shown on hover when a display name stands in for it. */
  readonly actorId?: string;
  readonly door: string;
  readonly applyId?: string | null;
  /** True for a revision that brought the record into being — its diff reads as initial values. */
  readonly created?: boolean;
  /** Each field this revision changed, values as text (labels preferred). The hub never logs a secret's value,
   * so a secret replace arrives with no field rows. Absent when the caller builds
   * rows without the change's diff — the list then shows only the header line. */
  readonly changes?: readonly RevisionFieldVm[];
}

/** One field a revision changed. */
export interface RevisionFieldVm {
  readonly field: string;
  readonly old: string;
  readonly new: string;
}

/** A record's newest change, or `null` before the history resolves or when it is
 * empty. The history read is newest first. */
export function lastChange(history: readonly ConfigChange[] | undefined): LastChangeVm | null {
  const newest = history?.[0];
  if (!newest) return null;
  return { revision: newest.revision, at: newest.recorded_at, actor: changeActor(newest), door: newest.door };
}

/** The Revisions list — one row per change, newest first. */
export function revisionRows(history: readonly ConfigChange[] | undefined, names?: ReadonlyMap<string, string>): readonly RevisionRowVm[] {
  return (history ?? []).map((change) => ({
    id: change.id,
    revision: change.revision,
    op: change.op,
    fields: change.diff.map((field) => field.old_label !== null || field.new_label !== null
      ? `${field.field}: ${field.old_label ?? field.old ?? '—'} → ${field.new_label ?? field.new ?? '—'}`
      : field.field).join(', '),
    at: change.recorded_at,
    actor: changeActor(change),
    actorId: change.actor,
    door: change.door,
    applyId: change.apply_id,
    created: change.op === 'create',
    changes: fieldDiffRows(change.diff, names),
  }));
}

/** Every change across `pages`, in page order — newest first, since each page is. */
export function changesOfPages<P extends { readonly changes: readonly unknown[] }>(pages: readonly P[] | undefined): readonly P['changes'][number][] {
  return (pages ?? []).flatMap((page) => page.changes);
}

/** The key a record's history read filters on — `null` for a built-in record, which
 * carries no revision history, so its read stays at rest. */
export function historyRecordKey(record: { readonly name: string; readonly built_in?: boolean } | null | undefined): string | null {
  if (!record || record.built_in) return null;
  return record.name;
}

/** The server total on the first page, or null before it answers. */
export function changesTotal(pages: readonly ConfigChangePage[] | undefined): number | null {
  return pages?.[0]?.total ?? null;
}

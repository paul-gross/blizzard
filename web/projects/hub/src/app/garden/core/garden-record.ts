/**
 * A garden record reference: a named record (a scope, routine or cadence) addressed by its own project plus its slug.
 * A slug names a record only inside its project, so every by-name call, link and join goes through here — the project
 * is the record's, never the lens (`blizzard-context:/domain/projects.md` §A call that needs a project).
 */

/** The project fields every garden record's read carries. */
export interface GardenProjectOwned {
  readonly projectId: string | null;
  readonly projectSlug: string | null;
}

/** A named record: the project it belongs to — its slug, else its id, `null` when the hub names neither — and its slug. */
export interface GardenRecordRef {
  readonly project: string | null;
  readonly slug: string;
}

/** The project a record belongs to as a call names it: its slug, else its id; `null` when the hub names neither. */
export function ownerOf(record: GardenProjectOwned): string | null {
  return record.projectSlug ?? record.projectId;
}

/** The reference to a record `slug` of `owner`'s project — the record itself, or one that names it by slug. */
export function recordRef(owner: GardenProjectOwned, slug: string): GardenRecordRef {
  return { project: ownerOf(owner), slug };
}

/** The reference to `record` by its own project and slug; `null` with no record. */
export function refOfRecord(record: (GardenProjectOwned & { readonly slug: string }) | null): GardenRecordRef | null {
  return record === null ? null : recordRef(record, record.slug);
}

/** The project a by-name call for `ref` goes to; a record the hub gave no project cannot be addressed by name. */
export function recordProject(ref: GardenRecordRef): string {
  if (ref.project === null) throw new Error(`The record "${ref.slug}" names no project, so it cannot be addressed by name.`);
  return ref.project;
}

/** The key one record is joined, tracked and selected by: its project and its slug (`project/slug`). A record naming no
 * project — a lensed link, where the lens is the project — keys by its slug alone. */
export function recordKey(ref: GardenRecordRef): string {
  return ref.project === null ? ref.slug : `${ref.project}/${ref.slug}`;
}

/** The reference a {@link recordKey} names; `null` with no key. */
export function parseRecordKey(key: string | null): GardenRecordRef | null {
  if (key === null) return null;
  const split = key.indexOf('/');
  return split < 0 ? { project: null, slug: key } : { project: key.slice(0, split), slug: key.slice(split + 1) };
}

/** Whether two references name the same record: the same slug in the same project. */
export function sameRecord(a: GardenRecordRef, b: GardenRecordRef): boolean {
  return a.slug === b.slug && a.project === b.project;
}

/** The key a list row is selected and tracked by: its project-qualified {@link recordKey} on All, where slugs repeat
 * across projects, and its bare slug under a lens, where the lens is the project. */
export function rowKeyOf(record: GardenProjectOwned & { readonly slug: string }, qualified: boolean): string {
  return qualified ? recordKey(recordRef(record, record.slug)) : record.slug;
}

/** The project a panel's links to other records name: the selected record's own on All, `null` under a lens, where the
 * lens is the project. */
export function qualifierOf(selected: GardenRecordRef | null, qualified: boolean): string | null {
  return qualified ? (selected?.project ?? null) : null;
}

/** Whether `record` is the one `ref` names: its slug, and — when the reference names a project — its project. */
export function recordMatches(ref: GardenRecordRef, record: GardenProjectOwned & { readonly slug: string }): boolean {
  return record.slug === ref.slug && (ref.project === null || ownerOf(record) === ref.project);
}

/** The router commands to a named record's tab page: `/gardening/{tab}/{slug}`, with the project ahead of the slug when
 * the reference names one (`/gardening/{tab}/{project}/{slug}`, the route on All). */
export function recordCommands(tab: 'scopes' | 'routines' | 'cadences', ref: GardenRecordRef): readonly string[] {
  return ref.project === null ? ['/gardening', tab, ref.slug] : ['/gardening', tab, ref.project, ref.slug];
}

/** The commit one repository was swept at. */
export interface RevisionPin {
  readonly repo: string;
  readonly revision: string;
}

/** A sweep's `revisions` map as pins in repository order; empty when it pinned none. */
export function revisionPins(revisions: Readonly<Record<string, string>>): readonly RevisionPin[] {
  return Object.entries(revisions)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([repo, revision]) => ({ repo, revision }));
}

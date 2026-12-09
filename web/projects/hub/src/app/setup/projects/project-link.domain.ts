import type { ProjectRepositoryLink, ProjectSourceLink } from './project-read.domain';

/** A selection is valid only while it names one of the offered eligible records. */
export interface ProjectLinkDraft { name: string }
export interface ProjectLinkChoice { readonly value: string; readonly label: string }
/** What a project links: the work sources it draws from, or the repositories it may land in. */
export type ProjectLinkKind = 'source' | 'repository';

/** Whether a record may take a new link: a retired record takes none from the board, the built-in source is linked
 * already, and a record the project links takes no second link. */
export function takesNewLink(record: { readonly retired: boolean; readonly builtIn: boolean }, linked: boolean): boolean {
  return !record.retired && !record.builtIn && !linked;
}

/** What a project still lacks to take work in, land it and get it done. The built-in source alone draws nothing from
 * a tracker. */
export function missingWiring(
  sourceLinks: readonly ProjectSourceLink[],
  repositoryLinks: readonly ProjectRepositoryLink[],
  served: boolean,
): readonly string[] {
  const missing: string[] = [];
  if (!sourceLinks.some((link) => link.linked && !link.built_in)) missing.push('work source');
  if (!repositoryLinks.some((link) => link.linked)) missing.push('repository');
  if (!served) missing.push('runner');
  return missing;
}

export function projectLinkDraft(choices: readonly ProjectLinkChoice[]): ProjectLinkDraft {
  return { name: choices[0]?.value ?? '' };
}

/** The one of `byKind` that belongs to `kind`, or `none` while no kind is open. */
export function forLinkKind<T>(kind: ProjectLinkKind | null, byKind: Readonly<Record<ProjectLinkKind, T>>, none: T): T {
  return kind === null ? none : byKind[kind];
}

export function projectLinkError(draft: ProjectLinkDraft, choices: readonly ProjectLinkChoice[]): string | null {
  return draft.name !== '' && choices.some((choice) => choice.value === draft.name) ? null : 'Choose an available record.';
}

import { injectProjectFilter } from '../../core/project-filter';

/**
 * Which project a garden list read covers: the lens (the default), the whole tenant, or one explicit project — the
 * record's own, for a read about that record. An explicit project rides the query key exactly as the lens does
 * (`lensedKey`, `bzh:frontend-project-lens-seam`).
 */
export type GardenProjectSelection = 'lens' | 'tenant' | { readonly project: string };

/** The selection of one record's own project — the whole tenant for a record the hub gave no project. */
export function ownProjectSelection(project: string | null): GardenProjectSelection {
  return project === null ? 'tenant' : { project };
}

/** The project a read is narrowed to under `selection`, `null` for the whole tenant — read in an injection context. */
export function injectSelectedProject(selection: () => GardenProjectSelection = () => 'lens'): () => string | null {
  const lens = injectProjectFilter();
  return () => {
    const chosen = selection();
    if (chosen === 'lens') return lens();
    if (chosen === 'tenant') return null;
    return chosen.project;
  };
}

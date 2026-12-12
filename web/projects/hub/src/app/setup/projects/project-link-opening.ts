import type { SaveOutcome } from 'fleet/forms';
import type { ProjectLinkDraft, ProjectLinkKind } from './project-link.domain';

/** One opening of the link dialog: what it links, to which project, from which route. A new opening is a new value,
 * so a submit compares identity to know it still belongs to the dialog on screen. */
export interface LinkOpening {
  readonly kind: ProjectLinkKind;
  readonly projectId: string;
  readonly key: string | null;
  /** Settles `{ ok: true }` once the opening ends. The outcome is discarded only because the submit checks the opening
   * is still current before it acts on success. */
  readonly ended: Promise<SaveOutcome<ProjectLinkDraft>>;
  readonly end: () => void;
}

export function startLinkOpening(kind: ProjectLinkKind, projectId: string, key: string | null): LinkOpening {
  let end!: () => void;
  const ended = new Promise<SaveOutcome<ProjectLinkDraft>>((resolve) => (end = () => resolve({ ok: true })));
  return { kind, projectId, key, ended, end };
}

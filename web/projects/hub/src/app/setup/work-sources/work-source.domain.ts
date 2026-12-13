// The work-source domain: what a configured work source is, and the draft its form edits. No wire and no Angular; the
// translator is the one place the wire is read and written (bzh:frontend-domain-boundary).
import { readWholeNumber } from 'fleet/core';

/** A work source as the board reads it. The built-in `hub` source has no id, revision, or slug. */
export interface WorkSource {
  readonly id: string | null;
  readonly revision: number | null;
  readonly slug: string | null;
  readonly name: string;
  readonly provider: string | null;
  readonly locator: string | null;
  readonly forgeId: string | null;
  readonly forgeSlug: string | null;
  readonly forgeName: string | null;
  readonly credentialId: string | null;
  readonly credentialSlug: string | null;
  readonly annotate: boolean;
  /** How long a read item is reused, in seconds; `null` reads the hub's default. */
  readonly heldForSeconds: number | null;
  /** How long one request to the source may take, in seconds; `null` reads the hub's default. */
  readonly timeoutSeconds: number | null;
  readonly edit: boolean;
  readonly builtIn: boolean;
  readonly retired: boolean;
  readonly createdBy: string | null;
  readonly createdByName: string | null;
}

/** What the work-source form edits: text as typed, the forge and credential as record ids ('' for none). The hold and
 * timeout are text as typed, each beside whether the hub's default is chosen instead. */
export interface WorkSourceDraft {
  slug: string;
  name: string;
  provider: string;
  locator: string;
  forge: string;
  credential: string;
  annotate: boolean;
  heldForDefault: boolean;
  heldForSeconds: string;
  timeoutDefault: boolean;
  timeoutSeconds: string;
}

/** The form's opening draft for a new work source. */
export const EMPTY_WORK_SOURCE_DRAFT: WorkSourceDraft = {
  slug: '',
  name: '',
  provider: '',
  locator: '',
  forge: '',
  credential: '',
  annotate: false,
  heldForDefault: true,
  heldForSeconds: '',
  timeoutDefault: true,
  timeoutSeconds: '',
};

/** What a stated hold that is not one says. */
export const HELD_FOR_MESSAGE = 'Enter whole seconds from 0, or choose the default';

/** What a stated timeout that is not one says. */
export const TIMEOUT_MESSAGE = 'Enter seconds greater than 0, or choose the default';

/** A stated hold's seconds, or `null` when the text is not a whole number of seconds from 0 — the hub's own bound; 0
 * holds nothing. Blank, malformed, and unsafe text are all `null`, never a default. */
export function readHeldForSeconds(text: string): number | null {
  return readWholeNumber(text.trim());
}

/** A stated timeout's seconds, or `null` when the text is not a decimal number greater than 0 — the hub's own bound.
 * Blank and malformed text are both `null`, never a default. */
export function readTimeoutSeconds(text: string): number | null {
  const trimmed = text.trim();
  if (!/^\d+(\.\d+)?$/.test(trimmed)) return null;
  const seconds = Number(trimmed);
  return Number.isFinite(seconds) && seconds > 0 ? seconds : null;
}

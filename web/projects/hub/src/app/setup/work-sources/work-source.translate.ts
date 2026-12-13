// bzh:frontend-domain-boundary — the one place the work-source wire is read and written.
import { type EditBaseline, type RefusalMap } from 'fleet/forms';
import {
  RecordKind,
  type WorkSourceCreateRequest,
  type WorkSourcePatchRequest,
  type WorkSourceSummary,
} from 'fleet/hub-api';

import type { ConfigRecordRef } from '../../core/config-history/config-history.domain';
import {
  HELD_FOR_MESSAGE,
  readHeldForSeconds,
  readTimeoutSeconds,
  TIMEOUT_MESSAGE,
  type WorkSource,
  type WorkSourceDraft,
} from './work-source.domain';

/** A served work source as the domain holds it. */
export function fromWorkSourceSummary(wire: WorkSourceSummary): WorkSource {
  return {
    id: wire.work_source_id,
    revision: wire.revision,
    slug: wire.slug,
    name: wire.name,
    provider: wire.provider,
    locator: wire.locator,
    forgeId: wire.forge_id,
    forgeSlug: wire.forge_slug,
    forgeName: wire.forge_name,
    credentialId: wire.credential_id,
    credentialSlug: wire.credential_slug,
    annotate: wire.annotate,
    heldForSeconds: wire.held_for_seconds ?? null,
    timeoutSeconds: wire.timeout_seconds ?? null,
    edit: wire.edit,
    builtIn: wire.built_in,
    retired: wire.retired,
    createdBy: wire.created_by,
    createdByName: wire.created_by_name,
  };
}

/** The record kind the change history and the CLI change verb name a work source by. */
export const WORK_SOURCE_RECORD_KIND = 'work_source';

/** The link a work source's forge is shown as; only called for a source that names one. */
export function workSourceForgeRef(source: WorkSource): ConfigRecordRef {
  return { kind: RecordKind.FORGE, key: source.forgeId!, label: source.forgeSlug };
}

/** The form's opening draft for `source`: the forge and credential as ids, a missing value as blank. */
export function toDraft(source: WorkSource): WorkSourceDraft {
  return {
    slug: source.slug ?? '',
    name: source.name,
    provider: source.provider ?? '',
    locator: source.locator ?? '',
    forge: source.forgeId ?? '',
    credential: source.credentialId ?? '',
    annotate: source.annotate,
    heldForDefault: source.heldForSeconds === null,
    heldForSeconds: source.heldForSeconds === null ? '' : String(source.heldForSeconds),
    timeoutDefault: source.timeoutSeconds === null,
    timeoutSeconds: source.timeoutSeconds === null ? '' : String(source.timeoutSeconds),
  };
}

/** What an edit of `source` starts from: its id, the revision it was read at, and its draft, all from that one read.
 * `null` for a source that cannot be edited — the built-in one, which has no id or revision. */
export function toEditBaseline(source: WorkSource): EditBaseline<WorkSourceDraft> | null {
  if (source.id === null || source.revision === null) return null;
  return { id: source.id, revision: source.revision, draft: toDraft(source) };
}

const TEXT_FIELDS = ['slug', 'name', 'provider', 'locator'] as const;
const CHOICE_FIELDS = ['forge', 'credential'] as const;

/** A draft as a request, or the field errors that stop it from being one. */
export type WorkSourceRequest<R> =
  | { readonly ok: true; readonly request: R }
  | { readonly ok: false; readonly fields: Partial<Record<keyof WorkSourceDraft, string>> };

const HELD_FOR_REFUSED = { ok: false, fields: { heldForSeconds: HELD_FOR_MESSAGE } } as const;
const TIMEOUT_REFUSED = { ok: false, fields: { timeoutSeconds: TIMEOUT_MESSAGE } } as const;

/** The hold a draft states: `null` for the explicit default, the seconds — 0 among them — or `undefined` when the text
 * is not whole seconds from 0. */
function heldFor(draft: WorkSourceDraft): number | null | undefined {
  if (draft.heldForDefault) return null;
  return readHeldForSeconds(draft.heldForSeconds) ?? undefined;
}

/** The timeout a draft states: `null` for the explicit default, the seconds, or `undefined` when the text is not
 * seconds above 0. */
function timeout(draft: WorkSourceDraft): number | null | undefined {
  if (draft.timeoutDefault) return null;
  return readTimeoutSeconds(draft.timeoutSeconds) ?? undefined;
}

/** The create body a draft states: text trimmed, a blank name or credential left out (the name then takes the slug),
 * and `annotate` always sent. The hold and timeout go only when stated; the default choice sends nothing, and text
 * out of bounds answers a field error and no request. */
export function toCreateRequest(draft: WorkSourceDraft): WorkSourceRequest<WorkSourceCreateRequest> {
  const held = heldFor(draft);
  if (held === undefined) return HELD_FOR_REFUSED;
  const seconds = timeout(draft);
  if (seconds === undefined) return TIMEOUT_REFUSED;
  const name = draft.name.trim();
  const credential = draft.credential.trim();
  return {
    ok: true,
    request: {
      slug: draft.slug.trim(),
      provider: draft.provider.trim(),
      locator: draft.locator.trim(),
      ...(name ? { name } : {}),
      forge: draft.forge.trim(),
      ...(credential ? { credential } : {}),
      annotate: draft.annotate,
      ...(held === null ? {} : { held_for_seconds: held }),
      ...(seconds === null ? {} : { timeout_seconds: seconds }),
    },
  };
}

/** The edit body for `after` against the draft it started from: only fields whose trimmed value changed. A cleared
 * text field goes as `null`; a cleared choice goes as blank. The hold and timeout go when they changed by value — as
 * `null` for a newly chosen default — and text out of bounds answers a field error and no request. */
export function toEditRequest(before: WorkSourceDraft, after: WorkSourceDraft): WorkSourceRequest<WorkSourcePatchRequest> {
  const held = heldFor(after);
  if (held === undefined) return HELD_FOR_REFUSED;
  const seconds = timeout(after);
  if (seconds === undefined) return TIMEOUT_REFUSED;
  const body: WorkSourcePatchRequest = {};
  if (held !== (heldFor(before) ?? null)) body.held_for_seconds = held;
  if (seconds !== (timeout(before) ?? null)) body.timeout_seconds = seconds;
  for (const key of TEXT_FIELDS) {
    const next = after[key].trim();
    if (next !== before[key].trim()) body[key] = next === '' ? null : next;
  }
  for (const key of CHOICE_FIELDS) {
    const next = after[key].trim();
    if (next !== before[key].trim()) body[key] = next;
  }
  if (after.annotate !== before.annotate) body.annotate = after.annotate;
  return { ok: true, request: body };
}

const REFUSAL_FIELDS: Readonly<Record<string, keyof WorkSourceDraft>> = {
  slug: 'slug',
  name: 'name',
  provider: 'provider',
  locator: 'locator',
  forge: 'forge',
  credential: 'credential',
  annotate: 'annotate',
  held_for_seconds: 'heldForSeconds',
  timeout_seconds: 'timeoutSeconds',
};

/** How the hub's work-source refusals reach the draft: a body field to the field of the same name (the deprecated
 * `secret` to none), and a taken slug or locator to its field. A revision conflict falls to the form line. */
export const WORK_SOURCE_REFUSALS: RefusalMap<WorkSourceDraft> = {
  field: (path) => (Object.hasOwn(REFUSAL_FIELDS, path) ? REFUSAL_FIELDS[path] : null),
  kinds: {
    'urn:blizzard:problem:work-source-slug-taken': 'slug',
    'urn:blizzard:problem:work-source-locator-taken': 'locator',
  },
};


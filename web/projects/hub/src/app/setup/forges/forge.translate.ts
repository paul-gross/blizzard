// bzh:frontend-domain-boundary — the one place the forge wire is read and written.
import type { EditBaseline, RefusalMap } from 'fleet/forms';
import type { ForgeCreateRequest, ForgeDetail, ForgePatchRequest, ForgeSummary } from 'fleet/hub-api';

import {
  draftReservePct,
  type Forge,
  type ForgeDraft,
  type ForgeRecord,
  parseAttemptTimeout,
  parseRetryDelays,
  RESERVE_RANGE_MESSAGE,
  retryDelaysText,
} from './forge.domain';

/** A served forge summary as the domain holds it. */
export function fromForgeSummary(wire: ForgeSummary): Forge {
  return {
    id: wire.forge_id,
    slug: wire.slug,
    name: wire.name,
    kind: wire.kind,
    apiBase: wire.api_base,
    webBase: wire.web_base,
    webOrigin: wire.web_origin,
    watchingReservePct: wire.rate_reserve_watching_pct,
    sweepingReservePct: wire.rate_reserve_sweeping_pct,
    attemptTimeoutSeconds: wire.attempt_timeout_seconds,
    retryDelaysSeconds: wire.retry_delays_seconds === null ? null : [...wire.retry_delays_seconds],
    revision: wire.revision,
    retired: wire.retired,
  };
}

/** A served forge detail as the domain holds it. */
export function fromForgeDetail(wire: ForgeDetail): ForgeRecord {
  return {
    ...fromForgeSummary(wire),
    createdBy: wire.created_by,
    createdByName: wire.created_by_name,
    offered: [...wire.offered],
    budgets: wire.budgets.map((budget) => ({
      bucket: budget.bucket,
      secretName: budget.secret_name,
      remaining: budget.remaining,
      limit: budget.limit,
      reset: budget.reset,
    })),
    repositories: wire.repositories.map((ref) => ({ key: ref.key, label: ref.label })),
    workSources: wire.work_sources.map((ref) => ({ key: ref.key, label: ref.label })),
  };
}

/** The form's opening draft for `forge`. */
export function toForgeDraft(forge: Forge): ForgeDraft {
  return {
    slug: forge.slug,
    name: forge.name,
    kind: forge.kind,
    apiBase: forge.apiBase,
    webBase: forge.webBase ?? '',
    watchingReserveDefault: forge.watchingReservePct === null,
    watchingReservePct: forge.watchingReservePct === null ? '' : String(forge.watchingReservePct),
    sweepingReserveDefault: forge.sweepingReservePct === null,
    sweepingReservePct: forge.sweepingReservePct === null ? '' : String(forge.sweepingReservePct),
    attemptTimeout: forge.attemptTimeoutSeconds === null ? '' : String(forge.attemptTimeoutSeconds),
    retryDelays: retryDelaysText(forge.retryDelaysSeconds),
  };
}

/** What an edit of `forge` starts from: its id, the revision it was read at, and its draft, all from that one read. */
export function toForgeEditBaseline(forge: Forge): EditBaseline<ForgeDraft> {
  return { id: forge.id, revision: forge.revision, draft: toForgeDraft(forge) };
}

const REFUSAL_FIELDS: Readonly<Record<string, keyof ForgeDraft>> = {
  slug: 'slug',
  name: 'name',
  kind: 'kind',
  api_base: 'apiBase',
  web_base: 'webBase',
  rate_reserve_watching_pct: 'watchingReservePct',
  rate_reserve_sweeping_pct: 'sweepingReservePct',
  attempt_timeout_seconds: 'attemptTimeout',
  retry_delays_seconds: 'retryDelays',
};

/** How the hub's forge refusals reach the draft: a field path to its field, a slug taken to the slug, and an origin
 * taken to the API base. A revision conflict is not mapped, so it reaches the form line with its message. */
export const FORGE_REFUSALS: RefusalMap<ForgeDraft> = {
  field: (path) => (Object.hasOwn(REFUSAL_FIELDS, path) ? REFUSAL_FIELDS[path] : null),
  kinds: {
    'urn:blizzard:problem:forge-slug-taken': 'slug',
    'urn:blizzard:problem:forge-origin-taken': 'apiBase',
  },
};

/** A draft as a request, or the field errors that stop it from being one. */
export type ForgeRequest<R> =
  | { readonly ok: true; readonly request: R }
  | { readonly ok: false; readonly fields: Partial<Record<keyof ForgeDraft, string>> };

/** A draft's two reserves — `null` for a chosen default — or the field errors of the ones that are no percentage. */
function reserves(draft: ForgeDraft): ForgeRequest<{ watching: number | null; sweeping: number | null }> {
  const watching = draftReservePct(draft.watchingReserveDefault, draft.watchingReservePct);
  const sweeping = draftReservePct(draft.sweepingReserveDefault, draft.sweepingReservePct);
  if (watching !== undefined && sweeping !== undefined) return { ok: true, request: { watching, sweeping } };
  return {
    ok: false,
    fields: {
      ...(watching === undefined ? { watchingReservePct: RESERVE_RANGE_MESSAGE } : {}),
      ...(sweeping === undefined ? { sweepingReservePct: RESERVE_RANGE_MESSAGE } : {}),
    },
  };
}

/** The create request a draft states: text trimmed, a blank name, web base, attempt timeout or retry delays left out,
 * `none` as no retry delays, and a default reserve as `null`. */
export function toForgeCreateRequest(draft: ForgeDraft): ForgeRequest<ForgeCreateRequest> {
  const reserve = reserves(draft);
  if (!reserve.ok) return reserve;
  const name = draft.name.trim();
  const webBase = draft.webBase.trim();
  const timeout = parseAttemptTimeout(draft.attemptTimeout);
  const delays = parseRetryDelays(draft.retryDelays);
  return {
    ok: true,
    request: {
      slug: draft.slug.trim(),
      kind: draft.kind.trim(),
      api_base: draft.apiBase.trim(),
      ...(name ? { name } : {}),
      ...(webBase ? { web_base: webBase } : {}),
      ...(timeout !== null ? { attempt_timeout_seconds: timeout } : {}),
      ...(delays !== null ? { retry_delays_seconds: [...delays] } : {}),
      rate_reserve_watching_pct: reserve.request.watching,
      rate_reserve_sweeping_pct: reserve.request.sweeping,
    },
  };
}

/** The edit body for `after` against the draft it started from: only the fields that changed, text trimmed, a blank one
 * or a newly chosen default reserve as `null` and `none` as no retry delays. The kind is fixed at create and never sent. */
export function toForgeEditRequest(before: ForgeDraft, after: ForgeDraft): ForgeRequest<ForgePatchRequest> {
  const reserve = reserves(after);
  if (!reserve.ok) return reserve;
  const changed = (key: 'slug' | 'name' | 'apiBase' | 'webBase'): string | null | undefined => {
    const next = after[key].trim();
    return next === before[key].trim() ? undefined : next || null;
  };
  const slug = changed('slug');
  const name = changed('name');
  const apiBase = changed('apiBase');
  const webBase = changed('webBase');
  const { watching, sweeping } = reserve.request;
  const timeout = parseAttemptTimeout(after.attemptTimeout);
  const delays = parseRetryDelays(after.retryDelays);
  const timeoutChanged = timeout !== parseAttemptTimeout(before.attemptTimeout);
  const delaysChanged = JSON.stringify(delays) !== JSON.stringify(parseRetryDelays(before.retryDelays));
  return {
    ok: true,
    request: {
      ...(slug !== undefined ? { slug } : {}),
      ...(name !== undefined ? { name } : {}),
      ...(apiBase !== undefined ? { api_base: apiBase } : {}),
      ...(webBase !== undefined ? { web_base: webBase } : {}),
      ...(timeoutChanged ? { attempt_timeout_seconds: timeout } : {}),
      ...(delaysChanged ? { retry_delays_seconds: delays === null ? null : [...delays] } : {}),
      ...(watching !== draftReservePct(before.watchingReserveDefault, before.watchingReservePct)
        ? { rate_reserve_watching_pct: watching }
        : {}),
      ...(sweeping !== draftReservePct(before.sweepingReserveDefault, before.sweepingReservePct)
        ? { rate_reserve_sweeping_pct: sweeping }
        : {}),
    },
  };
}

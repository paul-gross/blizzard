// bzh:frontend-domain-boundary — the forge as the hub reads it and as its forms edit it; no wire, no Angular.
import { readWholeNumber } from 'fleet/core';

/** What a forge's create and edit forms hold: text as typed, blank for none. */
export interface ForgeDraft {
  readonly slug: string;
  readonly name: string;
  readonly kind: string;
  readonly apiBase: string;
  readonly webBase: string;
  /** Whether the hub's default is chosen for the share held from watching callers — never a blank field. */
  readonly watchingReserveDefault: boolean;
  /** Percent as typed; judged only while the default is not chosen. */
  readonly watchingReservePct: string;
  /** Whether the hub's default is chosen for the share held from sweeping callers. */
  readonly sweepingReserveDefault: boolean;
  /** Percent as typed; judged only while the default is not chosen. */
  readonly sweepingReservePct: string;
  /** Seconds one forge call may take; blank for the default. */
  readonly attemptTimeout: string;
  /** Comma-separated seconds waited before each retry; blank for the default, `none` for no retry. */
  readonly retryDelays: string;
}

/** The draft a create opens with: nothing stated but the default reserves. */
export const EMPTY_FORGE_DRAFT: ForgeDraft = {
  slug: '',
  name: '',
  kind: '',
  apiBase: '',
  webBase: '',
  watchingReserveDefault: true,
  watchingReservePct: '',
  sweepingReserveDefault: true,
  sweepingReservePct: '',
  attemptTimeout: '',
  retryDelays: '',
};

/** The percent of its rate limit a forge holds back from each caller when its record states none — the hub's own. */
export const DEFAULT_RATE_RESERVE = { watchingPct: 20, sweepingPct: 40 } as const;

/** What a stated reserve that is not a percentage says. */
export const RESERVE_RANGE_MESSAGE = 'Enter a whole percentage from 0 to 100, or choose the default';

/** A stated reserve's percentage, or `null` when the text is not a whole number from 0 to 100. */
export function readReservePct(text: string): number | null {
  const pct = readWholeNumber(text);
  return pct !== null && pct >= 0 && pct <= 100 ? pct : null;
}

/** A draft's reserve for one caller: `null` for the chosen default, the percentage, or `undefined` when the text is
 * not one. */
export function draftReservePct(isDefault: boolean, text: string): number | null | undefined {
  return isDefault ? null : (readReservePct(text) ?? undefined);
}

/** What is wrong with a draft's pair of reserves as the hub would judge it — a default side at its default — or `null`
 * when they are in order, or either is not a percentage yet. */
export function reservePairMessage(
  draft: Pick<
    ForgeDraft,
    'watchingReserveDefault' | 'watchingReservePct' | 'sweepingReserveDefault' | 'sweepingReservePct'
  >,
): string | null {
  const watching = draftReservePct(draft.watchingReserveDefault, draft.watchingReservePct);
  const sweeping = draftReservePct(draft.sweepingReserveDefault, draft.sweepingReservePct);
  if (watching === undefined || sweeping === undefined) return null;
  const heldFromWatching = watching ?? DEFAULT_RATE_RESERVE.watchingPct;
  const heldFromSweeping = sweeping ?? DEFAULT_RATE_RESERVE.sweepingPct;
  return heldFromSweeping < heldFromWatching
    ? `The sweeping reserve (${heldFromSweeping}%) must not be below the watching reserve (${heldFromWatching}%)`
    : null;
}

/** What the hub uses when a forge states no attempt timeout or retry delays. */
export const DEFAULT_ATTEMPT_TIMEOUT_SECONDS = 30;
export const DEFAULT_RETRY_DELAYS_SECONDS: readonly number[] = [1, 3];
/** The most retry delays a forge may state. */
export const MAX_RETRY_DELAYS = 5;

/** The number spelling every client of the hub accepts: a plain decimal, no digit separators or base prefixes. */
const DECIMAL = /^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$/;

function parseSeconds(text: string): number {
  return DECIMAL.test(text) ? Number(text) : Number.NaN;
}

/** An attempt timeout's text as seconds: `null` when blank, `NaN` when not a number. */
export function parseAttemptTimeout(text: string): number | null {
  const trimmed = text.trim();
  return trimmed === '' ? null : parseSeconds(trimmed);
}

/** Retry delays' text as seconds: `null` when blank, none for `none`, otherwise each comma-separated entry, `NaN`
 * where an entry is not a number. */
export function parseRetryDelays(text: string): readonly number[] | null {
  const trimmed = text.trim();
  if (trimmed === '') return null;
  if (trimmed.toLowerCase() === 'none') return [];
  return trimmed.split(',').map((part) => parseSeconds(part.trim()));
}

/** Retry delays as the draft writes them: blank for the default, `none` for no retry. */
export function retryDelaysText(delays: readonly number[] | null): string {
  if (delays === null) return '';
  return delays.length === 0 ? 'none' : delays.join(', ');
}

/** A forge as the list reads it. */
export interface Forge {
  readonly id: string;
  readonly slug: string;
  readonly name: string;
  readonly kind: string;
  readonly apiBase: string;
  readonly webBase: string | null;
  /** The web origin the hub derives from the forge's bases. */
  readonly webOrigin: string;
  /** Percent held from watching callers; `null` when the hub's default applies. */
  readonly watchingReservePct: number | null;
  /** Percent held from sweeping callers; `null` when the hub's default applies. */
  readonly sweepingReservePct: number | null;
  /** Seconds one forge call may take; `null` for the default. */
  readonly attemptTimeoutSeconds: number | null;
  /** Seconds waited before each retry; `null` for the default, empty for no retry. */
  readonly retryDelaysSeconds: readonly number[] | null;
  readonly revision: number;
  readonly retired: boolean;
}

/** The slice of a forge a select offers. */
export type ForgeChoice = Pick<Forge, 'id' | 'slug' | 'name' | 'kind' | 'retired'>;

/** The forges a form may still pick: the live ones. */
export function liveForges<F extends ForgeChoice>(forges: readonly F[]): readonly F[] {
  return forges.filter((forge) => !forge.retired);
}

/** One rate-limit reading of a forge. */
export interface ForgeBudget {
  readonly bucket: string;
  readonly secretName: string | null;
  readonly remaining: number;
  readonly limit: number;
  readonly reset: string;
}

/** A repository or work source that uses a forge. */
export interface ForgeReferrer {
  readonly key: string;
  readonly label: string | null;
}

/** A forge as its detail reads it. */
export interface ForgeRecord extends Forge {
  readonly createdBy: string;
  readonly createdByName: string | null;
  readonly offered: readonly string[];
  readonly budgets: readonly ForgeBudget[];
  readonly repositories: readonly ForgeReferrer[];
  readonly workSources: readonly ForgeReferrer[];
}

import { openWord } from '../../core/open-vocabulary.domain';
import type { KitAsyncStateValue } from '../../kit/kit-async-state';
import type { KitTabOption } from '../../kit/kit-tabs';
import type { LaneStatus } from '../../core/chunk-lanes';

export function chunkStatusText(status: LaneStatus | undefined): string {
  return status === undefined ? '' : openWord(status);
}

const BASE_TAB_OPTIONS: readonly KitTabOption[] = [
  { value: 'general', label: 'General', testid: 'tab-general' },
  { value: 'node-history', label: 'Node history', testid: 'tab-node-history' },
  { value: 'artifacts', label: 'Artifacts', testid: 'tab-artifacts' },
];

const TRANSCRIPTS_TAB_OPTION: KitTabOption = { value: 'transcripts', label: 'Transcripts', testid: 'tab-transcripts' };

/** The chunk page's tab strip — the Transcripts option shown only when the identity
 * may read transcripts. */
export function chunkTabOptions(canReadTranscripts: boolean): readonly KitTabOption[] {
  return canReadTranscripts ? [...BASE_TAB_OPTIONS, TRANSCRIPTS_TAB_OPTION] : BASE_TAB_OPTIONS;
}

/** What to focus once a mobile list/detail switch settles: the detail's back control, the list row
 * the detail was opened from, or the tab itself when there is no row to return to. */
export type FocusRequest =
  | { kind: 'detail'; testid: string }
  | { kind: 'list'; attribute: string; value: string }
  | { kind: 'tab' };

/** The focus request a selection change earns, and the origin row to remember for the way back.
 * Opening `key` focuses the detail's back control (`backTestId`) and makes `key` the origin;
 * closing (`key` of `null`) returns to the origin row, marked by `listAttribute`, or the tab. */
export function nextFocus(
  key: string | null,
  origin: string | null,
  listAttribute: string,
  backTestId: string,
): { readonly request: FocusRequest; readonly origin: string | null } {
  if (key !== null) return { request: { kind: 'detail', testid: backTestId }, origin: key };
  return {
    request: origin === null ? { kind: 'tab' } : { kind: 'list', attribute: listAttribute, value: origin },
    origin,
  };
}

/** The focus request a standalone sidechain change earns: the sidechain's back control when one
 * opens (`path` set), the segment detail's back control when it closes. */
export function sidechainFocus(path: string | null): FocusRequest {
  return { kind: 'detail', testid: path === null ? 'transcript-segment-back' : 'transcript-sidechain-back' };
}

/** The list row a return to the origin looks for: the one whose `attribute` holds exactly `value`. */
export interface OriginRow {
  readonly attribute: string;
  readonly value: string;
}

/** Where a settled {@link FocusRequest} lands: the detail control's test id, or the origin row to
 * look for, and whether the active tab stands in when that is not rendered — as it does for an
 * origin row that is gone, and for a `tab` request, which names neither. */
export function focusPlan(request: FocusRequest): {
  readonly testid: string | null;
  readonly row: OriginRow | null;
  readonly tabFallback: boolean;
} {
  if (request.kind === 'detail') return { testid: request.testid, row: null, tabFallback: false };
  if (request.kind === 'list') {
    return { testid: null, row: { attribute: request.attribute, value: request.value }, tabFallback: true };
  }
  return { testid: null, row: null, tabFallback: true };
}

/** The first of `rows` that is the origin row. Values are compared as strings, never written into a
 * selector: a row's key may hold characters CSS cannot express. */
export function originRow<T extends { getAttribute(name: string): string | null }>(
  rows: Iterable<T>,
  { attribute, value }: OriginRow,
): T | undefined {
  return Array.from(rows).find((row) => row.getAttribute(attribute) === value);
}

/** Which pre-detail state renders — a failed read is not the same as a slow one. */
export function preDetailState(isError: boolean): KitAsyncStateValue {
  return isError ? 'error' : 'loading';
}

/** The chunk's project color through the daemon's lookup — `null` with no project or no lookup, or when the lookup
 * knows no color. */
export function chunkProjectColor(
  projectId: string | null | undefined,
  lookup: ((projectId: string) => string | null) | undefined,
): string | null {
  return projectId ? (lookup?.(projectId) ?? null) : null;
}

/** Where the chunk page's back link returns: the board with the chunk selected, in the layout and on the node step the
 * page was opened from — `from` (the step's session) or else `fromAt` (the instant it began), returned as the board's
 * `?step` or `?at`. */
export function boardBackParams(
  chunkId: string | null,
  query: { get(name: string): string | null },
): { chunk: string | null; layout: string | null; step: string | null; at: string | null } {
  const step = query.get('from');
  return { chunk: chunkId, layout: query.get('layout'), step, at: step === null ? query.get('fromAt') : null };
}

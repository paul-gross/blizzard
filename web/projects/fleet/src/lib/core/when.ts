/**
 * The fleet-wide time-formatting layer — every absolute and
 * relative timestamp rendering resolves through here, so a "fix formatting"
 * change is one file instead of a scan across both libraries
 * (`bzh:frontend-formatters`).
 *
 * Liveness is always decided where both instants share one clock — the
 * server, via a server-derived state field the caller already renders. Every
 * function below is *decoration* against the *browser's* clock, and a
 * browser's clock must never make a correctness call (`bzh:utc-instants`,
 * `blizzard-context:/standards/wire.md`): a bounded negative delta (up to
 * {@link SKEW_TOLERANCE_MS}) is benign browser-vs-server skew and floors at
 * zero; past that bound the caller renders `—` and lets the server-derived
 * state carry the meaning.
 */

/** Days between `d`'s local date and `now`'s local date, rounded so a small
 * intra-day skew never bumps the boundary — the "how many local midnights
 * back" shared by {@link formatWhen} and {@link formatLocalClockWithDay}, the
 * two callers that need it (`bzh:frontend-formatters`: one derivation, not a
 * copy per caller). */
function localDaysAgo(d: Date, now: Date): number {
  return Math.round(
    (new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime() -
      new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()) /
      86_400_000,
  );
}

/** Compact recency stamp for a board timestamp — the closer the instant, the shorter
 * the text: today reads as bare `HH:MM`, yesterday as `Yesterday HH:MM`, anything
 * older as the date alone (`2026/07/16` — a day-old judgement's minute no longer
 * matters). Local time, 24-hour clock, empty string for an unparseable input.
 *
 * `now` is the caller's clock reading — from `injectNowSignal` for a display
 * that must advance, `FLEET_CLOCK` for a single moment. */
export function formatWhen(iso: string, now: Date): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const pad = (n: number): string => `${n}`.padStart(2, '0');
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  const daysAgo = localDaysAgo(d, now);
  if (daysAgo <= 0) return hm;
  if (daysAgo === 1) return `Yesterday ${hm}`;
  return `${d.getFullYear()}/${pad(d.getMonth() + 1)}/${pad(d.getDate())}`;
}

/** {@link formatWhen}'s stamp split for a two-line display: `day` is empty today, `Yesterday` yesterday, else the
 * `2026/07/16` date; `time` is always the local `HH:MM`. Both empty for an unparseable input. */
export function formatWhenParts(iso: string, now: Date): { day: string; time: string } {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return { day: '', time: '' };
  const pad = (n: number): string => `${n}`.padStart(2, '0');
  const time = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  const daysAgo = localDaysAgo(d, now);
  if (daysAgo <= 0) return { day: '', time };
  if (daysAgo === 1) return { day: 'Yesterday', time };
  return { day: `${d.getFullYear()}/${pad(d.getMonth() + 1)}/${pad(d.getDate())}`, time };
}

/** The local calendar day an instant falls on, as {@link localDay} returns it. */
export interface LocalDay {
  /** The local date as `yyyy-mm-dd` — a stable key to bucket instants by day. */
  key: string;
  /** `Today`, `Yesterday`, else the short weekday and date (`Wed, Nov 25`), with the year when it is not `now`'s. */
  label: string;
}

/** The local day `iso` falls on, labelled against `now` — the day heading a feed groups its entries under.
 * `null` for an unparseable input. `now` is the caller's clock reading (see {@link formatWhen}). */
export function localDay(iso: string, now: Date): LocalDay | null {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  const pad = (n: number): string => `${n}`.padStart(2, '0');
  const key = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const daysAgo = localDaysAgo(d, now);
  if (daysAgo === 0) return { key, label: 'Today' };
  if (daysAgo === 1) return { key, label: 'Yesterday' };
  const label = d.toLocaleDateString(undefined, {
    weekday: 'short', month: 'short', day: 'numeric', ...(d.getFullYear() === now.getFullYear() ? {} : { year: 'numeric' }),
  });
  return { key, label };
}

/** The local midnight starting the day `atMs` falls in — a clock reading that changes once a day, for a display
 * whose day labels must roll over at midnight without recomputing every tick. */
export function localDayStart(atMs: number): number {
  const d = new Date(atMs);
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
}

/** Plain-language distance between an instant and `now`, past or future —
 * `just now` inside a minute either way, then `5 minutes ago` / `in 5 minutes`,
 * hours, `yesterday` / `tomorrow`, days, weeks, months, years. Each unit is the
 * whole count of elapsed units, floored. Empty string for an unparseable input.
 *
 * `now` is the caller's clock reading (see {@link formatWhen}). */
export function formatRelative(iso: string, now: Date): string {
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return '';
  const delta = now.getTime() - ms;
  const future = delta < 0;
  const minutes = Math.floor(Math.abs(delta) / 60_000);
  if (minutes < 1) return 'just now';
  const phrase = (n: number, unit: string): string => {
    const counted = `${n} ${unit}${n === 1 ? '' : 's'}`;
    return future ? `in ${counted}` : `${counted} ago`;
  };
  if (minutes < 60) return phrase(minutes, 'minute');
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return phrase(hours, 'hour');
  const days = Math.floor(hours / 24);
  if (days === 1) return future ? 'tomorrow' : 'yesterday';
  if (days < 7) return phrase(days, 'day');
  if (days < 30) return phrase(Math.floor(days / 7), 'week');
  if (days < 365) return phrase(Math.floor(days / 30), 'month');
  return phrase(Math.floor(days / 365), 'year');
}

/** The full local date + time behind a short {@link formatWhen}/
 * {@link formatLocalClockWithDay} stamp — a hover tooltip's text, so a
 * board reader can always reach the precise instant a short form necessarily drops.
 * Local time, 24-hour clock, empty string for an absent or unparseable input — never
 * a caller-visible `title="Invalid Date"`. */
export function formatAbsolute(iso: string | null | undefined): string {
  if (iso === null || iso === undefined) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const pad = (n: number): string => `${n}`.padStart(2, '0');
  return `${d.getFullYear()}/${pad(d.getMonth() + 1)}/${pad(d.getDate())} ${formatClockTime(d.getTime())}`;
}

/** Local `HH:MM:SS` plus day context, as returned by {@link formatLocalClockWithDay} —
 * `day` is `null` when the instant's local date is today. */
export interface LocalClockWithDay {
  /** `Yesterday`, `yyyy-mm-dd`, or `null` when the instant's local date is today. */
  day: string | null;
  /** Zero-padded local `HH:MM:SS`. */
  time: string;
}

/**
 * Local `HH:MM:SS` plus day context for a log-style read — the runner fact log
 * and transcript's shared instant shape (`bzh:frontend-formatters`).
 * The time is always present; when the instant's local date isn't today, `day`
 * carries `Yesterday` or the `yyyy-mm-dd` date for the caller to render on the
 * line above. Unlike {@link formatWhen} (which drops the time for older dates
 * — a board stamp where only the day still matters), a log entry's time is
 * always the primary read, so it's never dropped.
 *
 * `now` is the caller's clock reading (see {@link formatWhen}). Returns
 * `null` for an absent/unparseable input — the caller supplies its own
 * fallback text (e.g. `—`).
 */
export function formatLocalClockWithDay(iso: string | null | undefined, now: Date): LocalClockWithDay | null {
  if (iso === null || iso === undefined) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  const time = formatClockTime(d.getTime());
  const daysAgo = localDaysAgo(d, now);
  if (daysAgo <= 0) return { day: null, time };
  if (daysAgo === 1) return { day: 'Yesterday', time };
  const pad = (n: number): string => `${n}`.padStart(2, '0');
  return { day: `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`, time };
}

/** Bounded tolerance for benign browser-vs-server clock skew (`bzh:utc-instants`). */
export const SKEW_TOLERANCE_MS = 60_000;

/** `-34s` / `-12m` / `-1h04m` — a heartbeat-style age; negatives floor at `-0s`. */
export function formatAge(deltaMs: number): string {
  const totalSeconds = Math.max(0, Math.floor(deltaMs / 1000));
  if (totalSeconds < 60) return `-${totalSeconds}s`;
  const totalMinutes = Math.floor(totalSeconds / 60);
  if (totalMinutes < 60) return `-${totalMinutes}m`;
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  return `-${hours}h${String(minutes).padStart(2, '0')}m`;
}

/** `42s` / `42m` / `1h04m` / `3d` — an unsigned held-for duration; negatives floor at `0s`. */
export function formatHeldFor(deltaMs: number): string {
  const totalSeconds = Math.max(0, Math.floor(deltaMs / 1000));
  if (totalSeconds < 60) return `${totalSeconds}s`;
  const totalMinutes = Math.floor(totalSeconds / 60);
  if (totalMinutes < 60) return `${totalMinutes}m`;
  const totalHours = Math.floor(totalMinutes / 60);
  if (totalHours < 24) return `${totalHours}h${String(totalMinutes % 60).padStart(2, '0')}m`;
  return `${Math.floor(totalHours / 24)}d`;
}

/**
 * Parses an ISO instant and returns its age in ms against `now`, or `null`
 * when the value is absent, unparsable, or ahead of the browser clock by more
 * than {@link SKEW_TOLERANCE_MS} (the naive-timestamp failure `bzh:utc-instants`
 * exists to catch — render `—`, don't guess). A small negative floors at 0.
 */
export function ageMs(iso: string | null | undefined, now: number): number | null {
  if (!iso) return null;
  const parsed = Date.parse(iso);
  if (Number.isNaN(parsed)) return null;
  const delta = now - parsed;
  if (delta < -SKEW_TOLERANCE_MS) return null;
  return Math.max(0, delta);
}

/** Shared rounded s/m/h age derivation (`bzh:frontend-formatters`) — the one place
 * {@link formatSeenAgo} and {@link formatRefreshedAgo} round a delta down to its
 * unit, so the two "ago" labels can never drift apart on where a boundary falls. */
function agoUnits(deltaMs: number): string {
  const secondsAgo = Math.round(deltaMs / 1000);
  if (secondsAgo < 60) return `${secondsAgo}s`;
  const minutesAgo = Math.round(secondsAgo / 60);
  if (minutesAgo < 60) return `${minutesAgo}m`;
  return `${Math.round(minutesAgo / 60)}h`;
}

/**
 * A compact "seen 12s ago" liveness label from a last-seen instant — the hub
 * runner registry's rendering (`runner-view.ts`). `online` is the
 * server-derived fallback this reads when the instant is absent, unparsable,
 * or beyond {@link SKEW_TOLERANCE_MS} in the future — never a confident `0s`
 * for a stamp that far off.
 */
export function formatSeenAgo(lastSeenAt: string | null | undefined, online: boolean, now: number): string {
  const delta = ageMs(lastSeenAt, now);
  if (delta === null) return online ? 'online' : 'offline';
  return `seen ${agoUnits(delta)} ago`;
}

/** A two-unit age — "42s", "53m 20s", "1h 53m", "1d 4h" — the largest unit (up to days) and the one
 * beneath it, each floored, so the pair always sums to no more than the true age. Under a minute
 * there is no smaller unit to pair, so seconds stand alone. */
export function formatAgeTwoUnit(deltaMs: number): string {
  const seconds = Math.floor(deltaMs / 1000);
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ${seconds % 60}s`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ${minutes % 60}m`;
  return `${Math.floor(hours / 24)}d ${hours % 24}h`;
}

/** "[53m 20s]" — an age tag, bracketed, for a row too dense for the words: {@link formatAgeTwoUnit}'s
 * two units, so every bracketed age on every surface reads the same. "[—]" where the instant is
 * absent or unreadable. */
export function formatSeenTag(lastSeenAt: string | null | undefined, now: number): string {
  const delta = ageMs(lastSeenAt, now);
  return delta === null ? '[—]' : `[${formatAgeTwoUnit(delta)}]`;
}

/** "4s ago" / "12m ago" / "3h ago" — a bare rounded age, for a label that names its own
 * verb ("reported 4s ago", a muted age beside an absolute instant). */
export function formatAgo(deltaMs: number): string {
  return `${agoUnits(deltaMs)} ago`;
}

/**
 * "refreshed 30s ago" / "refreshed 10m ago" / "refreshed 2h ago" — a declared
 * subscription's last-good-sample age label, sharing {@link formatSeenAgo}'s s/m/h
 * derivation rather than a second copy. The caller
 * passes an already-computed `deltaMs` (e.g. from {@link ageMs}) — the freshness
 * tier and this label read the same age, so they can never disagree.
 */
export function formatRefreshedAgo(deltaMs: number): string {
  return `refreshed ${agoUnits(deltaMs)} ago`;
}

/** `YYYYMMDD` from an ISO instant, rendered in UTC — empty string for an absent or
 * unparseable input. The chunk-detail graph label's creation-date suffix
 * (`fact-graph`'s `#<name>-<YYYYMMDD>` form). */
export function formatUtcYmd(iso: string | null | undefined): string {
  if (iso === null || iso === undefined) return '';
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return '';
  return new Date(ms).toISOString().slice(0, 10).replace(/-/g, '');
}

/** Zero-padded local `HH:MM:SS` for an epoch-ms instant — the Activity feed's
 * per-row arrival clock (`activity-panel.ts`), and the time half of
 * {@link formatLocalClockWithDay} above. */
export function formatClockTime(atMs: number): string {
  const d = new Date(atMs);
  const pad = (n: number): string => `${n}`.padStart(2, '0');
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

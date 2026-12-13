import { apply, disabled, required, type SchemaPath, schema, validate } from '@angular/forms/signals';

import {
  type ForgeDraft,
  MAX_RETRY_DELAYS,
  parseAttemptTimeout,
  parseRetryDelays,
  RESERVE_RANGE_MESSAGE,
  readReservePct,
  reservePairMessage,
} from './forge.domain';

const REQUIRED = { message: 'Required' };

/** A value that is only whitespace is blank; the built-in `required` already names the truly empty one. */
function blankText(value: string): boolean {
  return value !== '' && value.trim() === '';
}

function requiredText(p: SchemaPath<string>): void {
  required(p, REQUIRED);
  validate(p, ({ value }) => (blankText(value()) ? { kind: 'required', ...REQUIRED } : null));
}

function rangeError(isDefault: boolean, text: string) {
  return isDefault || readReservePct(text) !== null ? null : { kind: 'percent', message: RESERVE_RANGE_MESSAGE };
}

// A disabled field reports nothing, so the pair is named on the sweeping field while it is stated, and on the watching
// one while the sweeping default is chosen.
const reserveRules = schema<ForgeDraft>((p) => {
  disabled(p.watchingReservePct, ({ valueOf }) => valueOf(p.watchingReserveDefault));
  disabled(p.sweepingReservePct, ({ valueOf }) => valueOf(p.sweepingReserveDefault));
  validate(p.watchingReservePct, ({ value, valueOf }) => {
    const range = rangeError(valueOf(p.watchingReserveDefault), value());
    if (range || !valueOf(p.sweepingReserveDefault)) return range;
    const message = reservePairMessage({
      watchingReserveDefault: valueOf(p.watchingReserveDefault),
      watchingReservePct: value(),
      sweepingReserveDefault: true,
      sweepingReservePct: '',
    });
    return message ? { kind: 'pair', message } : null;
  });
  validate(p.sweepingReservePct, ({ value, valueOf }) => {
    const range = rangeError(valueOf(p.sweepingReserveDefault), value());
    if (range) return range;
    const message = reservePairMessage({
      watchingReserveDefault: valueOf(p.watchingReserveDefault),
      watchingReservePct: valueOf(p.watchingReservePct),
      sweepingReserveDefault: valueOf(p.sweepingReserveDefault),
      sweepingReservePct: value(),
    });
    return message ? { kind: 'pair', message } : null;
  });
});

/** Blank, or a number of seconds above zero. */
function attemptTimeoutError(text: string): string | null {
  const seconds = parseAttemptTimeout(text);
  return seconds === null || (Number.isFinite(seconds) && seconds > 0) ? null : 'A number of seconds above 0, or blank for the default';
}

/** Blank, `none`, or at most five comma-separated numbers of seconds, none below zero. */
function retryDelaysError(text: string): string | null {
  const delays = parseRetryDelays(text);
  if (delays === null) return null;
  if (delays.length > MAX_RETRY_DELAYS) return `At most ${MAX_RETRY_DELAYS} delays`;
  return delays.every((seconds) => Number.isFinite(seconds) && seconds >= 0)
    ? null
    : 'Comma-separated seconds of 0 or more, none, or blank for the default';
}

// The frontend's own rules for a forge (`decision:ui-toolkit/validate-both`). The hub also enforces them, and refuses
// a blank name on an edit; the origin and slug grammar and what is already taken are left to the hub.
const sharedRules = schema<ForgeDraft>((p) => {
  requiredText(p.slug);
  requiredText(p.apiBase);
  apply(p, reserveRules);
  validate(p.attemptTimeout, ({ value }) => {
    const message = attemptTimeoutError(value());
    return message === null ? null : { kind: 'attemptTimeout', message };
  });
  validate(p.retryDelays, ({ value }) => {
    const message = retryDelaysError(value());
    return message === null ? null : { kind: 'retryDelays', message };
  });
});

/** A forge create's rules: a slug, a kind, and an API base. */
export const forgeCreateRules = schema<ForgeDraft>((p) => {
  apply(p, sharedRules);
  requiredText(p.kind);
});

/** A forge edit's rules: a slug, a name, and an API base. The kind is fixed, so it is not judged. */
export const forgeEditRules = schema<ForgeDraft>((p) => {
  apply(p, sharedRules);
  requiredText(p.name);
});

import { describe, expect, it } from 'vitest';

import {
  type BrowserConnection,
  browserConnection,
  browserConnectionLabel,
  type PrimaryReadState,
  primaryReadState,
} from './browser-connection.domain';
import type { SseStatus } from './sse.service';

/** Every stream status × refusal × read state, including pairs the transport never produces. */
const TABLE: readonly (readonly [SseStatus, boolean, PrimaryReadState, BrowserConnection])[] = [
  ['idle', false, 'pending', 'connecting'],
  ['idle', false, 'error', 'offline'],
  ['idle', false, 'ok', 'connecting'],
  ['idle', true, 'pending', 'refused'],
  ['idle', true, 'error', 'refused'],
  ['idle', true, 'ok', 'refused'],
  ['open', false, 'pending', 'connecting'],
  ['open', false, 'error', 'offline'],
  ['open', false, 'ok', 'ok'],
  ['open', true, 'pending', 'refused'],
  ['open', true, 'error', 'refused'],
  ['open', true, 'ok', 'refused'],
  ['reconnecting', false, 'pending', 'reconnecting'],
  ['reconnecting', false, 'error', 'offline'],
  ['reconnecting', false, 'ok', 'reconnecting'],
  ['reconnecting', true, 'pending', 'refused'],
  ['reconnecting', true, 'error', 'refused'],
  ['reconnecting', true, 'ok', 'refused'],
  ['closed', false, 'pending', 'offline'],
  ['closed', false, 'error', 'offline'],
  ['closed', false, 'ok', 'offline'],
  ['closed', true, 'pending', 'refused'],
  ['closed', true, 'error', 'refused'],
  ['closed', true, 'ok', 'refused'],
];

describe('browserConnection', () => {
  it.each(TABLE)('reads a %s stream, authFailed %s, with a %s primary read as %s', (stream, authFailed, read, verdict) => {
    expect(browserConnection(stream, authFailed, read)).toBe(verdict);
  });
});

describe('primaryReadState', () => {
  it('reads a failure first, then pending, then ok', () => {
    expect(primaryReadState(false, true, 1)).toBe('error');
    expect(primaryReadState(true, false, 0)).toBe('pending');
    expect(primaryReadState(false, false, 0)).toBe('ok');
  });

  it('keeps a read that has only ever failed as error while it refetches', () => {
    expect(primaryReadState(true, false, 1)).toBe('error');
  });

  it('reads a success after earlier failures as ok', () => {
    expect(primaryReadState(false, false, 2)).toBe('ok');
  });
});

describe('browserConnectionLabel', () => {
  it.each([
    ['refused', 'unauthorized'],
    ['offline', 'offline'],
    ['reconnecting', 'reconnecting…'],
    ['connecting', 'connecting…'],
    ['ok', 'ok'],
  ] as const)('labels %s as %s', (verdict, label) => {
    expect(browserConnectionLabel(verdict)).toBe(label);
  });
});

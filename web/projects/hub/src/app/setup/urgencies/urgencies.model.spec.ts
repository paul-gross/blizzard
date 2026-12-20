import type { Urgency } from 'fleet/core';
import { overlayUrgencies, urgencyListCliHints, urgencyOptions, visibleUrgencies } from './urgencies.model';

const first = { id: 'first', retired: false } as Urgency;
const second = { id: 'second', retired: false } as Urgency;
const retired = { id: 'retired', retired: true } as Urgency;

describe('visibleUrgencies', () => {
  it('filters lifecycle without changing the hub order', () => {
    expect(visibleUrgencies([second, first, retired], 'active')).toEqual([second, first]);
    expect(visibleUrgencies([second, first, retired], 'retired')).toEqual([retired]);
    expect(visibleUrgencies([second, first, retired], 'all')).toEqual([second, first, retired]);
  });
});

import { urgencyPosition } from './urgencies.model';

describe('urgency moves', () => {
  it('resolves one move to the new predecessor', () => {
    expect(urgencyPosition([first, second, retired], 0, 2)).toEqual({ urgency: 'first', after: 'retired' });
    expect(urgencyPosition([first, second, retired], 2, 0)).toEqual({ urgency: 'retired', after: null });
    expect(urgencyPosition([first, second], 1, 1)).toBeNull();
  });
});

describe('urgency choices', () => {
  it('derives labelled options in order', () => {
    const a = { ...first, name: 'First' };
    const b = { ...second, name: 'Second' };
    expect(urgencyOptions([b, a])).toEqual([
      { value: 'second', label: 'Second' }, { value: 'first', label: 'First' },
    ]);
    expect(urgencyOptions([])).toEqual([]);
  });
});

describe('pending overlays', () => {
  it('shows the pending position and default without changing the server records', () => {
    const a = { ...first, default: true };
    const b = { ...second, default: false };
    const rows = overlayUrgencies([a, b, retired], [{ urgency: 'second', after: null }], [{ key: 'second' }]);
    expect(rows.map((row) => row.id)).toEqual(['second', 'first', 'retired']);
    expect(rows.map((row) => row.default)).toEqual([true, false, false]);
    expect(a.default).toBe(true);
    expect(b.default).toBe(false);
  });
});

describe('urgencyListCliHints', () => {
  it('names each change a phone cannot make, at the board\'s hub and tenant', () => {
    const AT = '--tenant ten_a --hub-url https://hub.example.invalid';
    expect(urgencyListCliHints({ hubUrl: 'https://hub.example.invalid', tenantId: 'ten_a' }).map((hint) => hint.command)).toEqual([
      `winter hub urgency create <slug> ${AT}`,
      `winter hub settings set default_urgency <slug> ${AT}`,
      `winter hub urgency position <slug> --first ${AT}`,
    ]);
  });
});

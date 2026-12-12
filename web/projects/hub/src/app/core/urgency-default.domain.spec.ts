import type { Urgency } from 'fleet/core';
import { activeDefaultUrgency } from './urgency-default.domain';

describe('activeDefaultUrgency', () => {
  it('selects the active default even after a retired default', () => {
    const retired = { id: 'old', default: true, retired: true } as Urgency;
    const active = { id: 'active', default: true, retired: false } as Urgency;
    expect(activeDefaultUrgency([retired, active])).toBe(active);
  });

  it('returns null without an active default', () => {
    expect(activeDefaultUrgency([{ default: true, retired: true } as Urgency])).toBeNull();
    expect(activeDefaultUrgency([])).toBeNull();
    expect(activeDefaultUrgency(undefined)).toBeNull();
  });
});

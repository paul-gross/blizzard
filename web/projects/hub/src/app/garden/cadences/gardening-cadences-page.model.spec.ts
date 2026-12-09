import { describe, expect, it } from 'vitest';

import { gardenCadence, gardenCadenceAttention, gardenChore } from '../core/cadence.builders';
import {
  cadenceRows,
  presentCadenceKey,
  rhythmText,
  spacingText,
} from './gardening-cadences-page.model';

describe('spacingText', () => {
  it('names the largest whole unit', () => {
    expect(spacingText(10 * 1440)).toBe('10 days');
    expect(spacingText(1440)).toBe('1 day');
    expect(spacingText(360)).toBe('6 hours');
    expect(spacingText(90)).toBe('90 minutes');
    expect(spacingText(1)).toBe('1 minute');
  });
});

describe('rhythmText', () => {
  it('states the schedule then the spacing and its anchor', () => {
    expect(rhythmText(gardenCadence({ slug: 'evening' }))).toBe('0 20 * * * America/Chicago, at least 10 days apart from started');
  });

  it('names every anchor the read carries, an unknown one raw, and none when the read carries none', () => {
    expect(rhythmText({ schedule: null, spacingMinutes: 60, anchor: 'started' })).toBe('at least 1 hour apart from started');
    expect(rhythmText({ schedule: null, spacingMinutes: 60, anchor: 'finished' })).toBe('at least 1 hour apart from finished');
    expect(rhythmText({ schedule: null, spacingMinutes: 60, anchor: 'scheduled' })).toBe('at least 1 hour apart from scheduled');
    expect(rhythmText({ schedule: null, spacingMinutes: 60, anchor: { kind: 'unknown', raw: 'sideways' } })).toBe(
      'at least 1 hour apart from sideways',
    );
    expect(rhythmText({ schedule: null, spacingMinutes: 60, anchor: null })).toBe('at least 1 hour apart');
  });

  it('states a schedule alone, and says when there is no rhythm', () => {
    expect(rhythmText({ schedule: { cron: '0 3 * * 1', zone: 'UTC' }, spacingMinutes: null, anchor: null })).toBe('0 3 * * 1 UTC');
    expect(rhythmText({ schedule: null, spacingMinutes: null, anchor: null })).toBe('no rhythm');
  });
});

describe('cadenceRows', () => {
  it('carries the id, slug, name, lifecycle, and attention count of each cadence', () => {
    const cadence = gardenCadence({
      slug: 'evening',
      name: 'Evening sweep',
      chores: [gardenChore(), gardenChore({ id: 'chr_2', key: 'weekly' })],
      attention: [gardenCadenceAttention()],
    });
    expect(cadenceRows([cadence], false, () => null)).toEqual([
      { key: 'evening', id: cadence.id, slug: 'evening', name: 'Evening sweep', retired: false, attentionCount: 1, project: null },
    ]);
  });

  it("carries each cadence's project marker", () => {
    const marker = { color: 'blue', name: 'Alpha' };
    const [row] = cadenceRows([gardenCadence({ slug: 'evening', projectId: 'p1' })], false, (id) => (id === 'p1' ? marker : null));
    expect(row.project).toEqual(marker);
  });

  it('marks a retired cadence', () => {
    const [row] = cadenceRows([gardenCadence({ slug: 'off', retired: true })], false, () => null);
    expect(row.retired).toBe(true);
  });
});

describe('presentCadenceKey', () => {
  it('keeps a slug the list holds, and drops one it does not', () => {
    const cadences = [gardenCadence({ slug: 'evening' })];
    expect(presentCadenceKey('evening', cadences, false)).toBe('evening');
    expect(presentCadenceKey('gone', cadences, false)).toBeNull();
    expect(presentCadenceKey(null, cadences, false)).toBeNull();
  });
});

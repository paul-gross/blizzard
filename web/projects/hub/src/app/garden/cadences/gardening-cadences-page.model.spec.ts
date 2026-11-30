import { describe, expect, it } from 'vitest';

import { gardenCadence, gardenCadenceAttention, gardenChore } from '../core/cadence.builders';
import {
  cadenceRows,
  presentCadenceSlug,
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
  it('states the schedule then the spacing', () => {
    expect(rhythmText(gardenCadence({ slug: 'evening' }))).toBe('0 20 * * * America/Chicago, at least 10 days apart');
  });

  it('names an anchor other than the start', () => {
    expect(rhythmText({ schedule: null, spacingMinutes: 60, anchor: 'finished' })).toBe('at least 1 hour apart from finished');
    expect(rhythmText({ schedule: null, spacingMinutes: 60, anchor: 'started' })).toBe('at least 1 hour apart');
    expect(rhythmText({ schedule: null, spacingMinutes: 60, anchor: null })).toBe('at least 1 hour apart');
    expect(rhythmText({ schedule: null, spacingMinutes: 60, anchor: 'scheduled' })).toBe('at least 1 hour apart from scheduled');
    expect(rhythmText({ schedule: null, spacingMinutes: 60, anchor: { kind: 'unknown', raw: 'sideways' } })).toBe(
      'at least 1 hour apart from sideways',
    );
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
    expect(cadenceRows([cadence])).toEqual([
      { id: cadence.id, slug: 'evening', name: 'Evening sweep', retired: false, attentionCount: 1 },
    ]);
  });

  it('marks a retired cadence', () => {
    const [row] = cadenceRows([gardenCadence({ slug: 'off', retired: true })]);
    expect(row.retired).toBe(true);
  });
});

describe('presentCadenceSlug', () => {
  it('keeps a slug the list holds, and drops one it does not', () => {
    const cadences = [gardenCadence({ slug: 'evening' })];
    expect(presentCadenceSlug('evening', cadences)).toBe('evening');
    expect(presentCadenceSlug('gone', cadences)).toBeNull();
    expect(presentCadenceSlug(null, cadences)).toBeNull();
  });
});

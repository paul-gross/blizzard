import {
  formatAbsolute,
  formatAge,
  formatAgo,
  formatClockTime,
  formatHeldFor,
  formatLocalClockWithDay,
  formatRefreshedAgo,
  formatRelative,
  formatSeenAgo,
  formatAgeTwoUnit,
  formatSeenTag,
  formatUtcYmd,
  formatWhen,
  formatWhenParts,
  ageMs,
  localDay,
  localDayStart,
} from './when';

// A fixed local "now" — mid-afternoon so same-day boundaries sit inside one date.
const NOW = new Date(2026, 6, 18, 15, 30);

describe('formatAbsolute', () => {
  it('renders the full local date + time, zero-padded', () => {
    expect(formatAbsolute(new Date(2026, 6, 18, 9, 5, 3).toISOString())).toBe('2026/07/18 09:05:03');
  });

  it('renders a date further back the same way as today — nothing is dropped', () => {
    expect(formatAbsolute(new Date(2026, 6, 16, 0, 0, 0).toISOString())).toBe('2026/07/16 00:00:00');
  });

  it('returns an empty string for an absent or unparseable input', () => {
    expect(formatAbsolute(null)).toBe('');
    expect(formatAbsolute(undefined)).toBe('');
    expect(formatAbsolute('not-a-date')).toBe('');
    expect(formatAbsolute('')).toBe('');
  });
});

describe('formatWhen', () => {
  it('renders a same-day instant as the bare local HH:MM, zero-padded', () => {
    expect(formatWhen(new Date(2026, 6, 18, 9, 5).toISOString(), NOW)).toBe('09:05');
    expect(formatWhen(new Date(2026, 6, 18, 0, 0).toISOString(), NOW)).toBe('00:00');
  });

  it('renders yesterday with the Yesterday prefix', () => {
    expect(formatWhen(new Date(2026, 6, 17, 23, 59).toISOString(), NOW)).toBe('Yesterday 23:59');
  });

  it('renders anything older as the date alone', () => {
    expect(formatWhen(new Date(2026, 6, 16, 12, 0).toISOString(), NOW)).toBe('2026/07/16');
    expect(formatWhen(new Date(2025, 11, 31, 12, 0).toISOString(), NOW)).toBe('2025/12/31');
  });

  it('treats a slightly-future stamp (clock skew) as today, not a date', () => {
    expect(formatWhen(new Date(2026, 6, 18, 23, 1).toISOString(), NOW)).toBe('23:01');
    expect(formatWhen(new Date(2026, 6, 19, 0, 30).toISOString(), NOW)).toBe('00:30');
  });

  it('returns an empty string for an unparseable input', () => {
    expect(formatWhen('not-a-date', NOW)).toBe('');
    expect(formatWhen('', NOW)).toBe('');
  });
});

describe('formatLocalClockWithDay', () => {
  it('renders a same-day instant as the time alone, with no day context', () => {
    expect(formatLocalClockWithDay(new Date(2026, 6, 18, 9, 5, 3).toISOString(), NOW)).toEqual({
      day: null,
      time: '09:05:03',
    });
    expect(formatLocalClockWithDay(new Date(2026, 6, 18, 0, 0, 0).toISOString(), NOW)).toEqual({
      day: null,
      time: '00:00:00',
    });
  });

  it('renders yesterday as "Yesterday" above the time, time always present', () => {
    expect(formatLocalClockWithDay(new Date(2026, 6, 17, 23, 59, 1).toISOString(), NOW)).toEqual({
      day: 'Yesterday',
      time: '23:59:01',
    });
  });

  it('renders anything older as the yyyy-mm-dd date above the time', () => {
    expect(formatLocalClockWithDay(new Date(2026, 6, 16, 12, 0, 30).toISOString(), NOW)).toEqual({
      day: '2026-07-16',
      time: '12:00:30',
    });
    expect(formatLocalClockWithDay(new Date(2025, 11, 31, 12, 0, 0).toISOString(), NOW)).toEqual({
      day: '2025-12-31',
      time: '12:00:00',
    });
  });

  it('treats a slightly-future stamp (clock skew) as today, not a date', () => {
    expect(formatLocalClockWithDay(new Date(2026, 6, 18, 23, 1, 0).toISOString(), NOW)).toEqual({
      day: null,
      time: '23:01:00',
    });
  });

  it('returns null for an absent or unparseable input', () => {
    expect(formatLocalClockWithDay(null, NOW)).toBeNull();
    expect(formatLocalClockWithDay(undefined, NOW)).toBeNull();
    expect(formatLocalClockWithDay('not-a-date', NOW)).toBeNull();
    expect(formatLocalClockWithDay('', NOW)).toBeNull();
  });
});

describe('formatAge', () => {
  it('renders sub-minute deltas as -Ns', () => {
    expect(formatAge(0)).toBe('-0s');
    expect(formatAge(34_000)).toBe('-34s');
  });

  it('renders sub-hour deltas as -Nm', () => {
    expect(formatAge(12 * 60_000)).toBe('-12m');
  });

  it('renders hour-scale deltas as -HhMMm', () => {
    expect(formatAge((60 + 4) * 60_000)).toBe('-1h04m');
  });

  it('floors a negative delta at -0s rather than going negative', () => {
    expect(formatAge(-5_000)).toBe('-0s');
  });
});

describe('formatHeldFor', () => {
  it('renders sub-minute/sub-hour/hour-scale/day-scale deltas', () => {
    expect(formatHeldFor(42_000)).toBe('42s');
    expect(formatHeldFor(42 * 60_000)).toBe('42m');
    expect(formatHeldFor((60 + 4) * 60_000)).toBe('1h04m');
    expect(formatHeldFor(3 * 86_400_000)).toBe('3d');
  });

  it('floors a negative delta at 0s', () => {
    expect(formatHeldFor(-5_000)).toBe('0s');
  });
});

describe('ageMs (bzh:utc-instants)', () => {
  const REF = Date.parse('2026-07-16T12:00:00.000Z');

  it('returns null for an absent or unparseable instant', () => {
    expect(ageMs(null, REF)).toBeNull();
    expect(ageMs(undefined, REF)).toBeNull();
    expect(ageMs('not-a-date', REF)).toBeNull();
  });

  it('floors a small negative delta (benign skew) at zero', () => {
    expect(ageMs('2026-07-16T12:00:30.000Z', REF)).toBe(0);
  });

  it('returns null past the skew tolerance rather than a confident age', () => {
    expect(ageMs('2026-07-16T15:00:00.000Z', REF)).toBeNull();
  });

  it('returns the raw positive delta for a past instant', () => {
    expect(ageMs('2026-07-16T11:59:26.000Z', REF)).toBe(34_000);
  });
});

describe('formatSeenAgo (bzh:utc-instants)', () => {
  const REF = Date.parse('2026-07-16T12:00:00.000Z');

  it('reads a fresh heartbeat as "seen Ns ago"', () => {
    expect(formatSeenAgo('2026-07-16T11:59:55.000Z', true, REF)).toBe('seen 5s ago');
  });

  it('reads minute- and hour-scale deltas', () => {
    expect(formatSeenAgo('2026-07-16T11:30:00.000Z', true, REF)).toBe('seen 30m ago');
    expect(formatSeenAgo('2026-07-16T09:00:00.000Z', true, REF)).toBe('seen 3h ago');
  });

  it('falls through to online/offline for a stamp beyond skew tolerance, never a confident 0s', () => {
    expect(formatSeenAgo('2026-07-16T17:00:00.000Z', false, REF)).toBe('offline');
    expect(formatSeenAgo('2026-07-16T17:00:00.000Z', true, REF)).toBe('online');
  });
});

describe('formatSeenTag (bzh:utc-instants)', () => {
  const REF = Date.parse('2026-07-16T12:00:00.000Z');

  it('brackets the two-unit age', () => {
    expect(formatSeenTag('2026-07-16T11:59:30.000Z', REF)).toBe('[30s]');
    expect(formatSeenTag('2026-07-16T11:06:40.000Z', REF)).toBe('[53m 20s]');
    expect(formatSeenTag('2026-07-16T10:07:00.000Z', REF)).toBe('[1h 53m]');
    expect(formatSeenTag('2026-07-15T08:00:00.000Z', REF)).toBe('[1d 4h]');
  });

  it('keeps a zero lower unit rather than dropping to one unit', () => {
    expect(formatSeenTag('2026-07-16T11:30:00.000Z', REF)).toBe('[30m 0s]');
    expect(formatSeenTag('2026-07-16T09:00:00.000Z', REF)).toBe('[3h 0m]');
  });

  it('reads an absent or skewed stamp as a dash, never a confident 0s', () => {
    expect(formatSeenTag(null, REF)).toBe('[—]');
    expect(formatSeenTag('2026-07-16T17:00:00.000Z', REF)).toBe('[—]');
  });
});

describe('formatAgo', () => {
  it('reads a bare delta on the same s/m/h derivation', () => {
    expect(formatAgo(5_000)).toBe('5s ago');
    expect(formatAgo(30 * 60_000)).toBe('30m ago');
    expect(formatAgo(3 * 60 * 60_000)).toBe('3h ago');
  });
});

describe('formatRefreshedAgo', () => {
  it('shares formatSeenAgo\'s s/m/h derivation', () => {
    expect(formatRefreshedAgo(5_000)).toBe('refreshed 5s ago');
    expect(formatRefreshedAgo(30 * 60_000)).toBe('refreshed 30m ago');
    expect(formatRefreshedAgo(3 * 60 * 60_000)).toBe('refreshed 3h ago');
  });
});

describe('formatUtcYmd', () => {
  it('renders YYYYMMDD in UTC from an ISO instant', () => {
    expect(formatUtcYmd('2026-07-19T10:00:00Z')).toBe('20260719');
  });

  it('returns empty for an absent or unparseable input', () => {
    expect(formatUtcYmd(null)).toBe('');
    expect(formatUtcYmd(undefined)).toBe('');
    expect(formatUtcYmd('not-a-date')).toBe('');
  });
});

describe('formatClockTime', () => {
  it('renders zero-padded local HH:MM:SS from an epoch-ms instant', () => {
    expect(formatClockTime(new Date(2026, 6, 18, 9, 5, 3).getTime())).toBe('09:05:03');
  });
});

describe('formatRelative', () => {
  const at = (deltaMs: number): string => new Date(NOW.getTime() + deltaMs).toISOString();
  const MIN = 60_000;
  const HOUR = 60 * MIN;
  const DAY = 24 * HOUR;

  it('reads anything inside a minute, either way, as "just now"', () => {
    expect(formatRelative(at(0), NOW)).toBe('just now');
    expect(formatRelative(at(-59_999), NOW)).toBe('just now');
    expect(formatRelative(at(59_999), NOW)).toBe('just now');
  });

  it('reads past minutes, hours, days, weeks, months, and years at their boundaries', () => {
    expect(formatRelative(at(-MIN), NOW)).toBe('1 minute ago');
    expect(formatRelative(at(-59 * MIN), NOW)).toBe('59 minutes ago');
    expect(formatRelative(at(-HOUR), NOW)).toBe('1 hour ago');
    expect(formatRelative(at(-(DAY - 1)), NOW)).toBe('23 hours ago');
    expect(formatRelative(at(-DAY), NOW)).toBe('yesterday');
    expect(formatRelative(at(-2 * DAY), NOW)).toBe('2 days ago');
    expect(formatRelative(at(-(7 * DAY - 1)), NOW)).toBe('6 days ago');
    expect(formatRelative(at(-7 * DAY), NOW)).toBe('1 week ago');
    expect(formatRelative(at(-29 * DAY), NOW)).toBe('4 weeks ago');
    expect(formatRelative(at(-30 * DAY), NOW)).toBe('1 month ago');
    expect(formatRelative(at(-365 * DAY), NOW)).toBe('1 year ago');
  });

  it('reads future instants with "in", mirroring the past boundaries', () => {
    expect(formatRelative(at(MIN), NOW)).toBe('in 1 minute');
    expect(formatRelative(at(5 * MIN), NOW)).toBe('in 5 minutes');
    expect(formatRelative(at(2 * HOUR), NOW)).toBe('in 2 hours');
    expect(formatRelative(at(DAY), NOW)).toBe('tomorrow');
    expect(formatRelative(at(3 * DAY), NOW)).toBe('in 3 days');
    expect(formatRelative(at(14 * DAY), NOW)).toBe('in 2 weeks');
    expect(formatRelative(at(60 * DAY), NOW)).toBe('in 2 months');
  });

  it('returns an empty string for an unparseable input', () => {
    expect(formatRelative('not-a-date', NOW)).toBe('');
    expect(formatRelative('', NOW)).toBe('');
  });
});

describe('formatAgeTwoUnit', () => {
  const S = 1000;

  it('stands seconds alone under a minute', () => {
    expect(formatAgeTwoUnit(0)).toBe('0s');
    expect(formatAgeTwoUnit(59 * S)).toBe('59s');
    expect(formatAgeTwoUnit(59 * S + 999)).toBe('59s');
  });

  it('pairs minutes with seconds from a minute up to an hour', () => {
    expect(formatAgeTwoUnit(60 * S)).toBe('1m 0s');
    expect(formatAgeTwoUnit(3599 * S)).toBe('59m 59s');
  });

  it('pairs hours with minutes from an hour up to a day', () => {
    expect(formatAgeTwoUnit(3600 * S)).toBe('1h 0m');
    expect(formatAgeTwoUnit(86_399 * S)).toBe('23h 59m');
  });

  it('pairs days with hours from a day on', () => {
    expect(formatAgeTwoUnit(86_400 * S)).toBe('1d 0h');
    expect(formatAgeTwoUnit((30 * 86_400 + 5 * 3600) * S)).toBe('30d 5h');
  });
});

describe('formatWhenParts', () => {
  it('leaves the day empty for a same-day instant, the time zero-padded', () => {
    expect(formatWhenParts(new Date(2026, 6, 18, 9, 5).toISOString(), NOW)).toEqual({ day: '', time: '09:05' });
  });

  it('reads `Yesterday` over the time for the previous local day', () => {
    expect(formatWhenParts(new Date(2026, 6, 17, 23, 59).toISOString(), NOW)).toEqual({ day: 'Yesterday', time: '23:59' });
  });

  it('reads the full local date over the time further back', () => {
    expect(formatWhenParts(new Date(2026, 6, 16, 8, 0).toISOString(), NOW)).toEqual({ day: '2026/07/16', time: '08:00' });
  });

  it('leaves the day empty for a future instant', () => {
    expect(formatWhenParts(new Date(2026, 6, 19, 1, 0).toISOString(), NOW).day).toBe('');
  });

  it('returns both parts empty for an unparseable input', () => {
    expect(formatWhenParts('not-a-date', NOW)).toEqual({ day: '', time: '' });
  });
});

describe('localDay', () => {
  it('keys an instant by its local date and labels today and yesterday', () => {
    expect(localDay(new Date(2026, 6, 18, 0, 0).toISOString(), NOW)).toEqual({ key: '2026-07-18', label: 'Today' });
    expect(localDay(new Date(2026, 6, 17, 23, 59).toISOString(), NOW)).toEqual({ key: '2026-07-17', label: 'Yesterday' });
  });

  it('reads yesterday across a month boundary', () => {
    expect(localDay(new Date(2026, 1, 28, 9).toISOString(), new Date(2026, 2, 1, 9))?.label).toBe('Yesterday');
  });

  it('labels an older day by its date, adding the year only outside now\'s year', () => {
    const older = localDay(new Date(2026, 6, 10, 9).toISOString(), NOW)!;
    expect(older.key).toBe('2026-07-10');
    expect(older.label).not.toContain('2026');
    expect(localDay(new Date(2025, 11, 31, 9).toISOString(), NOW)!.label).toContain('2025');
  });

  it('is null for an unparseable input', () => {
    expect(localDay('not a date', NOW)).toBeNull();
  });
});

describe('localDayStart', () => {
  it('is the local midnight of the instant\'s day', () => {
    expect(localDayStart(new Date(2026, 6, 18, 15, 30).getTime())).toBe(new Date(2026, 6, 18).getTime());
  });
});

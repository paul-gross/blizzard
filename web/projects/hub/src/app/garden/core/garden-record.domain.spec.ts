import { ownerOf, parseRecordKey, recordCommands, recordKey, recordMatches, recordProject, recordRef, rowKeyOf, sameRecord } from './garden-record.domain';

describe('garden record references', () => {
  it('addresses a record by its project’s slug, else its id', () => {
    expect(recordRef({ projectId: 'p_w', projectSlug: 'winter' }, 'web')).toEqual({ project: 'winter', slug: 'web' });
    expect(recordRef({ projectId: 'p_w', projectSlug: null }, 'web')).toEqual({ project: 'p_w', slug: 'web' });
    expect(ownerOf({ projectId: null, projectSlug: null })).toBeNull();
  });

  it('refuses a by-name call for a record that names no project', () => {
    expect(recordProject({ project: 'winter', slug: 'web' })).toBe('winter');
    expect(() => recordProject({ project: null, slug: 'web' })).toThrow(/names no project/);
  });

  it('keeps two projects’ same-slug records apart', () => {
    const a = { project: 'blizzard', slug: 'web' };
    const b = { project: 'winter', slug: 'web' };
    expect(recordKey(a)).not.toBe(recordKey(b));
    expect(sameRecord(a, b)).toBe(false);
    expect(sameRecord(a, { ...a })).toBe(true);
  });

  it('round-trips a key, a record with no project keying by its slug alone', () => {
    expect(parseRecordKey(recordKey({ project: 'winter', slug: 'web' }))).toEqual({ project: 'winter', slug: 'web' });
    expect(parseRecordKey(recordKey({ project: null, slug: 'web' }))).toEqual({ project: null, slug: 'web' });
    expect(parseRecordKey(null)).toBeNull();
  });
});

describe('garden record routing', () => {
  const blizzard = { projectId: 'p_b', projectSlug: 'blizzard', slug: 'web' };
  const winter = { projectId: 'p_w', projectSlug: 'winter', slug: 'web' };

  it('keys a row by its slug under a lens and by its project plus slug on All', () => {
    expect(rowKeyOf(blizzard, false)).toBe('web');
    expect(rowKeyOf(blizzard, true)).toBe('blizzard/web');
    expect(rowKeyOf(blizzard, true)).not.toBe(rowKeyOf(winter, true));
  });

  it('matches a reference on its slug alone when it names no project, else on its project too', () => {
    expect(recordMatches({ project: null, slug: 'web' }, winter)).toBe(true);
    expect(recordMatches({ project: 'winter', slug: 'web' }, winter)).toBe(true);
    expect(recordMatches({ project: 'blizzard', slug: 'web' }, winter)).toBe(false);
  });

  it('routes a record under its project on All and by its slug alone under a lens', () => {
    expect(recordCommands('scopes', { project: 'winter', slug: 'web' })).toEqual(['/gardening', 'scopes', 'winter', 'web']);
    expect(recordCommands('routines', { project: null, slug: 'web' })).toEqual(['/gardening', 'routines', 'web']);
  });
});

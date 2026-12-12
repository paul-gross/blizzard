import type { Scope, ScopeRoutine } from '../core/scope.domain';
import { describe, expect, it } from 'vitest';

import { relatedRoutineRows, sameSlugProjects, scopeByRef, scopeEditBaseline, scopeIdentity, scopeLifecycleCapture, scopeOverrideRetired, scopePanelVm } from './gardening-scope-detail.model';

const BLIZZARD: Scope = { slug: 'blizzard', description: 'The whole repo', retired: false, revision: 1, projectId: null, projectSlug: null, projectName: null };
const DOCS: Scope = { slug: 'docs', description: 'Docs only', retired: false, revision: 1, projectId: null, projectSlug: null, projectName: null };

const NIGHTLY: ScopeRoutine = { routineId: 'rtn_1', slug: 'nightly', name: 'Nightly sweep', defaultScopeSlug: 'blizzard' };
const WEEKLY: ScopeRoutine = { routineId: 'rtn_2', slug: 'weekly', name: 'Weekly sweep', defaultScopeSlug: 'docs' };

describe('scopeByRef', () => {
  it('answers null on the bare child route', () => {
    expect(scopeByRef(null, [BLIZZARD])).toBeNull();
  });

  it('finds the scope the slug names', () => {
    expect(scopeByRef({ project: null, slug: 'docs' }, [BLIZZARD, DOCS])).toBe(DOCS);
  });

  it('finds the same-slug scope of the project the reference names, on All', () => {
    const a = { ...DOCS, projectId: 'proj_a', projectSlug: 'alpha' };
    const b = { ...DOCS, projectId: 'proj_b', projectSlug: 'beta' };
    expect(scopeByRef({ project: 'beta', slug: 'docs' }, [a, b])).toBe(b);
    expect(scopeByRef({ project: 'gamma', slug: 'docs' }, [a, b])).toBeNull();
  });

  it('answers null for a slug no loaded scope carries', () => {
    expect(scopeByRef({ project: null, slug: 'gone' }, [BLIZZARD])).toBeNull();
  });
});

describe('scopeIdentity', () => {
  it('tells same-slug scopes of two projects apart', () => {
    expect(scopeIdentity({ ...DOCS, projectId: 'proj_a' })).not.toBe(scopeIdentity({ ...DOCS, projectId: 'proj_b' }));
  });

  it('answers null with no scope', () => {
    expect(scopeIdentity(null)).toBeNull();
  });
});

describe('relatedRoutineRows', () => {
  it('answers null until the related-routines read resolves', () => {
    expect(relatedRoutineRows(undefined, BLIZZARD, [NIGHTLY])).toBeNull();
  });

  it('answers null with no scope', () => {
    expect(relatedRoutineRows(['rtn_1'], null, [NIGHTLY])).toBeNull();
  });

  it('answers null until the routine read resolves', () => {
    expect(relatedRoutineRows(['rtn_1'], BLIZZARD, undefined)).toBeNull();
  });

  it("resolves each id to its routine's slug and display name and marks this scope's own defaults", () => {
    expect(relatedRoutineRows(['rtn_1', 'rtn_2'], BLIZZARD, [NIGHTLY, WEEKLY])).toEqual([
      { slug: 'nightly', name: 'Nightly sweep', isDefault: true },
      { slug: 'weekly', name: 'Weekly sweep', isDefault: false },
    ]);
  });

  it('falls back to the raw id for a routine the routine read does not carry', () => {
    expect(relatedRoutineRows(['rtn_9'], BLIZZARD, [NIGHTLY])).toEqual([{ slug: 'rtn_9', name: 'rtn_9', isDefault: false }]);
  });
});

describe('scopeOverrideRetired', () => {
  it('answers null with no scope', () => {
    expect(scopeOverrideRetired(null, [{ scope: { project: null, slug: 'blizzard' }, revision: 1, retired: true }])).toBeNull();
  });

  it('answers null when nothing is pending for the scope', () => {
    expect(scopeOverrideRetired(BLIZZARD, [{ scope: { project: null, slug: 'docs' }, revision: 1, retired: true }])).toBeNull();
  });

  it("answers the pending mutation's retired flag", () => {
    expect(scopeOverrideRetired(BLIZZARD, [{ scope: { project: null, slug: 'blizzard' }, revision: 1, retired: true }])).toBe(true);
    expect(scopeOverrideRetired(BLIZZARD, [{ scope: { project: null, slug: 'blizzard' }, revision: 1, retired: false }])).toBe(false);
  });
});

describe('scopePanelVm', () => {
  it('answers null with no scope selected', () => {
    expect(scopePanelVm(null, null, null, null)).toBeNull();
  });

  it('renders the real retired flag with nothing pending', () => {
    const related = [{ slug: 'nightly', name: 'Nightly sweep', isDefault: true }];
    const swept = { at: null, notSwept: 'not in 28 days' };
    expect(scopePanelVm({ ...BLIZZARD, retired: true }, null, related, swept)).toEqual({
      slug: 'blizzard',
      description: 'The whole repo',
      retired: true,
      renderedRetired: true,
      relatedRoutines: related,
      swept,
    });
  });

  it('renders a pending override over the real retired flag', () => {
    const vm = scopePanelVm(BLIZZARD, true, null, null);
    expect(vm?.retired).toBe(false);
    expect(vm?.renderedRetired).toBe(true);
  });
});

describe('sameSlugProjects', () => {
  const scope = (slug: string, projectId: string | null, projectName: string | null): Scope => ({
    slug,
    description: '',
    retired: false,
    revision: 1,
    projectId,
    projectSlug: projectName,
    projectName,
  });
  const HUB_API = scope('hub-api', 'p_b', 'blizzard');

  it('names every other project holding a scope of the same slug, by name', () => {
    const tenant = [HUB_API, scope('hub-api', 'p_w', 'winter'), scope('cli', 'p_w', 'winter'), scope('hub-api', 'p_a', 'alpha')];
    expect(sameSlugProjects(HUB_API, tenant)).toEqual(['alpha', 'winter']);
  });

  it('names none when only this project holds the slug, or before the scope is known, or for a scope that names no project', () => {
    expect(sameSlugProjects(HUB_API, [HUB_API, scope('cli', 'p_w', 'winter')])).toEqual([]);
    expect(sameSlugProjects(null, [HUB_API])).toEqual([]);
    expect(sameSlugProjects(scope('hub-api', null, null), [HUB_API, scope('hub-api', 'p_w', 'winter')])).toEqual([]);
  });
});

describe('scopeLifecycleCapture', () => {
  it("captures the scope's own project and slug with its revision, and nothing with no scope", () => {
    const winter: Scope = { ...BLIZZARD, projectId: 'p_w', projectSlug: 'winter', revision: null };
    expect(scopeLifecycleCapture(winter)).toEqual({ scope: { project: 'winter', slug: 'blizzard' }, revision: null });
    expect(scopeLifecycleCapture(BLIZZARD)).toEqual({ scope: { project: null, slug: 'blizzard' }, revision: 1 });
    expect(scopeLifecycleCapture(null)).toBeNull();
  });
});

describe('scopeEditBaseline', () => {
  it('is the scope’s baseline, and none with no scope or no revision', () => {
    expect(scopeEditBaseline(BLIZZARD)?.revision).toBe(1);
    expect(scopeEditBaseline(null)).toBeNull();
    expect(scopeEditBaseline({ ...BLIZZARD, revision: null })).toBeNull();
  });
});

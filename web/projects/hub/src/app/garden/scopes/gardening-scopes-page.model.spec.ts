import type { Scope, ScopeSweep } from '../core/scope.domain';
import { describe, expect, it } from 'vitest';

import { defaultRoutineWindow } from '../core/routine-window';
import { notSweptLabel, presentScopeKey, scopeRows, scopeSwept } from './gardening-scopes-page.model';

const BLIZZARD: Scope = { slug: 'blizzard', description: 'The whole repo', retired: false, revision: 1, projectId: null, projectSlug: null, projectName: null };
const DOCS: Scope = { slug: 'docs', description: 'Docs only', retired: true, revision: 1, projectId: null, projectSlug: null, projectName: null };

describe('presentScopeKey', () => {
  it('answers null on the bare child route', () => {
    expect(presentScopeKey(null, [BLIZZARD], false)).toBeNull();
  });

  it('answers the slug while it names a loaded scope', () => {
    expect(presentScopeKey('docs', [BLIZZARD, DOCS], false)).toBe('docs');
  });

  it('keys a scope by its project plus slug on All, so same-slug scopes stay apart', () => {
    const a = { ...DOCS, projectId: 'proj_a', projectSlug: 'alpha' };
    const b = { ...DOCS, projectId: 'proj_b', projectSlug: 'beta' };
    expect(presentScopeKey('beta/docs', [a, b], true)).toBe('beta/docs');
    expect(presentScopeKey('docs', [a, b], true)).toBeNull();
    expect(scopeRows([a, b], [], WINDOW, true, () => null).map((row) => row.key)).toEqual(['alpha/docs', 'beta/docs']);
  });

  it('answers null for a slug no loaded scope carries', () => {
    expect(presentScopeKey('gone', [BLIZZARD], false)).toBeNull();
  });
});

function run(scopeSlug: string, mintedAt: string): ScopeSweep {
  return { scopeSlug, projectId: null, projectSlug: null, mintedAt };
}

const WINDOW = defaultRoutineWindow(Date.parse('2026-03-10T00:00:00Z'));

describe('scopeRows', () => {
  it('maps each scope', () => {
    expect(scopeRows([BLIZZARD, DOCS], [], WINDOW, false, () => null)).toEqual([
      { key: 'blizzard', slug: 'blizzard', description: 'The whole repo', retired: false, swept: { at: null, notSwept: 'not in 28 days' }, project: null },
      { key: 'docs', slug: 'docs', description: 'Docs only', retired: true, swept: { at: null, notSwept: 'not in 28 days' }, project: null },
    ]);
  });

  it("carries each scope's project marker", () => {
    const marker = { color: 'blue', name: 'Alpha' };
    const [row] = scopeRows([{ ...BLIZZARD, projectId: 'p1' }], [], WINDOW, true, (id) => (id === 'p1' ? marker : null));
    expect(row.project).toEqual(marker);
  });

  it('dates each scope by the newest run that swept it, and says the window holds none for the rest', () => {
    const runs = [
      run('blizzard', '2026-03-01T00:00:00Z'),
      run('blizzard', '2026-03-05T00:00:00Z'),
      run('blizzard', '2026-03-03T00:00:00Z'),
      run('other', '2026-03-09T00:00:00Z'),
    ];
    expect(scopeRows([BLIZZARD, DOCS], runs, WINDOW, false, () => null).map((row) => row.swept)).toEqual([
      { at: '2026-03-05T00:00:00Z', notSwept: 'not in 28 days' },
      { at: null, notSwept: 'not in 28 days' },
    ]);
  });

  it('says nothing of a sweep until the runs read answers', () => {
    expect(scopeRows([BLIZZARD], undefined, WINDOW, false, () => null).map((row) => row.swept)).toEqual([null]);
  });
});

describe('scopeSwept', () => {
  it('reads the newest run naming the scope, bounded by the window rather than ever saying never', () => {
    const runs = [run('blizzard', '2026-03-01T00:00:00Z'), run('blizzard', '2026-03-04T00:00:00Z')];
    expect(scopeSwept({ project: null, slug: 'blizzard' }, runs, WINDOW)).toEqual({ at: '2026-03-04T00:00:00Z', notSwept: 'not in 28 days' });
    expect(scopeSwept({ project: null, slug: 'docs' }, runs, WINDOW)).toEqual({ at: null, notSwept: 'not in 28 days' });
    expect(scopeSwept({ project: null, slug: 'blizzard' }, undefined, WINDOW)).toBeNull();
  });

  it("keeps two projects' same-slug scopes apart", () => {
    const runs: ScopeSweep[] = [
      { scopeSlug: 'blizzard', projectId: 'p_acme', projectSlug: 'acme', mintedAt: '2026-03-01T00:00:00Z' },
      { scopeSlug: 'blizzard', projectId: 'p_winter', projectSlug: 'winter', mintedAt: '2026-03-04T00:00:00Z' },
    ];
    expect(scopeSwept({ project: 'acme', slug: 'blizzard' }, runs, WINDOW)?.at).toBe('2026-03-01T00:00:00Z');
    expect(scopeSwept({ project: 'winter', slug: 'blizzard' }, runs, WINDOW)?.at).toBe('2026-03-04T00:00:00Z');
    expect(scopeSwept({ project: 'other', slug: 'blizzard' }, runs, WINDOW)?.at).toBeNull();
  });

  it('names the window\'s own reach', () => {
    expect(notSweptLabel(WINDOW)).toBe('not in 28 days');
  });
});

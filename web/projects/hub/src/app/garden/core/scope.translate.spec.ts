import { gardenRoutineView, gardenScopeView, runRowView } from 'fleet/testing';

import { SCOPE_DESCRIPTION_REFUSALS, fromRoutineView, fromScopeView, toScopeDescriptionRequest, scopeDescriptionBaseline, toScopeSweep } from './scope.translate';

describe('fromScopeView', () => {
  it('reads a scope, naming its project by name and falling back to its slug', () => {
    expect(fromScopeView(gardenScopeView({ slug: 'web', description: 'Web', retired: true, revision: 3, project_id: 'p_1', project_slug: 'blizzard', project_name: 'Blizzard' }))).toEqual({
      slug: 'web',
      description: 'Web',
      retired: true,
      revision: 3,
      projectId: 'p_1',
      projectSlug: 'blizzard',
      projectName: 'Blizzard',
    });
    expect(fromScopeView(gardenScopeView({ slug: 'web', project_id: 'p_1', project_name: null, project_slug: 'blizzard' })).projectName).toBe('blizzard');
  });

  it('reads an unset retired flag and absent project as not retired and none', () => {
    const scope = fromScopeView({ ...gardenScopeView({ slug: 'web' }), retired: undefined, project_id: null, project_name: null, project_slug: null } as never);
    expect(scope).toMatchObject({ retired: false, projectId: null, projectSlug: null, projectName: null });
  });
});

describe('fromRoutineView', () => {
  it('reads the routine as the scope panel names it', () => {
    expect(fromRoutineView(gardenRoutineView({ routine_id: 'rtn_1', slug: 'nightly', name: 'Nightly', default_scope_slug: 'web' }))).toEqual({
      routineId: 'rtn_1',
      slug: 'nightly',
      name: 'Nightly',
      defaultScopeSlug: 'web',
    });
  });
});

describe('toScopeSweep', () => {
  it("reads a run as the sweep of its scope, keeping the run's project", () => {
    const run = runRowView({ chunk_id: 'ch_1', scope_slug: 'web', project_id: 'p_1', project_slug: 'blizzard', minted_at: '2026-01-02T00:00:00Z' });
    expect(toScopeSweep(run)).toEqual({ scopeSlug: 'web', projectId: 'p_1', projectSlug: 'blizzard', mintedAt: '2026-01-02T00:00:00Z' });
  });
});

describe('scopeDescriptionBaseline', () => {
  const scope = fromScopeView(gardenScopeView({ slug: 'web', description: 'Web', revision: 3, project_id: 'p_1', project_slug: 'blizzard' }));

  it("carries the read's reference, revision and a detached draft", () => {
    const baseline = scopeDescriptionBaseline(scope);

    expect(baseline).toEqual({ id: 'blizzard/web', scope: { project: 'blizzard', slug: 'web' }, revision: 3, draft: { description: 'Web' } });
    expect(baseline?.draft).not.toBe(scope);
  });

  it('is none for a scope with no revision', () => {
    expect(scopeDescriptionBaseline({ ...scope, revision: null })).toBeNull();
  });
});

describe('toScopeDescriptionRequest', () => {
  it('sends the trimmed description', () => {
    expect(toScopeDescriptionRequest({ description: '  new words  ' })).toEqual({ description: 'new words' });
  });
});

describe('SCOPE_DESCRIPTION_REFUSALS', () => {
  it('lands the description path on its field and any other on none', () => {
    expect(SCOPE_DESCRIPTION_REFUSALS.field('description')).toBe('description');
    expect(SCOPE_DESCRIPTION_REFUSALS.field('slug')).toBeNull();
  });
});

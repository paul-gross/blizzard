import { lensFollowsRename, projectDraftErrors } from './project.domain';

describe('project draft rules', () => {
  const valid = { slug: 'a-b', name: '', description: '', color: '' };
  it('allows blank names only on create', () => {
    expect(projectDraftErrors(valid, true)).toEqual({});
    expect(projectDraftErrors(valid, false)).toHaveProperty('name');
  });
  it.each(['', 'A', 'a--b', '-a', 'a-', 'a'.repeat(65)])('rejects slug %s', (slug) => {
    expect(projectDraftErrors({ ...valid, slug }, true)).toHaveProperty('slug');
  });
  it('rejects long names', () => {
    expect(projectDraftErrors({ ...valid, name: 'a'.repeat(129) }, true)).toHaveProperty('name');
  });
});

describe('lensFollowsRename', () => {
  it('follows a rename of the viewed project the lens carries', () => {
    expect(lensFollowsRename('p1', 'old', 'p1', 'old', 'new')).toBe(true);
  });
  it('stays put when the slug did not change', () => {
    expect(lensFollowsRename('p1', 'old', 'p1', 'old', 'old')).toBe(false);
  });
  it('stays put when another project is viewed or none is', () => {
    expect(lensFollowsRename('p2', 'old', 'p1', 'old', 'new')).toBe(false);
    expect(lensFollowsRename(null, 'old', 'p1', 'old', 'new')).toBe(false);
  });
  it('stays put when the lens carries another slug or none', () => {
    expect(lensFollowsRename('p1', 'other', 'p1', 'old', 'new')).toBe(false);
    expect(lensFollowsRename('p1', null, 'p1', 'old', 'new')).toBe(false);
  });
});

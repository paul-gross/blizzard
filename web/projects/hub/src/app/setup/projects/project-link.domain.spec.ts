import { missingWiring, takesNewLink } from './project-link.domain';
import type { ProjectRepositoryLink, ProjectSourceLink } from './project-read.domain';

function sourceLink(link: Pick<ProjectSourceLink, 'name' | 'linked'> & Partial<ProjectSourceLink>): ProjectSourceLink {
  return { project_id: 'proj_b', built_in: false, revision: null, slug: null, ...link };
}

const REPOSITORY_LINK: ProjectRepositoryLink = {
  project_id: 'proj_b',
  repository_id: 'repo_b',
  slug: 'blizzard',
  name: 'Blizzard',
  linked: true,
  revision: 1,
  position: null,
  base_branch: null,
  effective_base_branch: 'main',
};

describe('takesNewLink', () => {
  it('lets only a live, tenant-made record the project does not link take a new link', () => {
    expect(takesNewLink({ retired: false, builtIn: false }, false)).toBe(true);
    expect(takesNewLink({ retired: true, builtIn: false }, false)).toBe(false);
    expect(takesNewLink({ retired: false, builtIn: true }, false)).toBe(false);
    expect(takesNewLink({ retired: false, builtIn: false }, true)).toBe(false);
  });
});

describe('missingWiring', () => {
  it('counts the built-in source alone as no work source', () => {
    const builtInOnly = [sourceLink({ name: 'hub', linked: true, built_in: true })];
    expect(missingWiring(builtInOnly, [], false)).toEqual(['work source', 'repository', 'runner']);
  });

  it('counts only links in force', () => {
    const unlinked = [sourceLink({ name: 'jira', linked: false, revision: 2 })];
    expect(missingWiring(unlinked, [{ ...REPOSITORY_LINK, linked: false }], true)).toEqual(['work source', 'repository']);
  });

  it('finds nothing missing for a project with a source, a repository and a runner', () => {
    expect(missingWiring([sourceLink({ name: 'jira', linked: true, revision: 1 })], [REPOSITORY_LINK], true)).toEqual([]);
  });
});

import type { Forge } from '../../forge/forge.domain';
import type { Credential } from '../credentials/credential.domain';
import type { Repository } from '../repositories/repository.domain';
import type { Secret } from '../secrets/secret.domain';
import type { WorkSource } from '../work-sources/work-source.domain';
import { recordCard, type RecordCardCatalogues, repositoryCard, workSourceCard } from './record-cards.model';

const REPOSITORY = {
  id: 'repo_b',
  slug: 'blizzard',
  owner: 'acme',
  repo: 'blizzard',
  baseBranch: 'main',
  forge: { id: 'forge_g', slug: 'github' },
  retired: false,
} as unknown as Repository;

const SOURCE = {
  id: 'wsrc_j',
  name: 'jira',
  provider: 'jira',
  locator: 'acme.atlassian.net',
  forgeSlug: null,
  annotate: true,
  edit: false,
  builtIn: false,
  retired: true,
} as unknown as WorkSource;

const FORGE = { id: 'forge_g', kind: 'github', apiBase: 'https://api.github.com', webBase: 'https://github.com', retired: false } as unknown as Forge;

const CREDENTIAL = { id: 'cred_a', binding: 'app', forgeSlug: 'github', retired: false } as unknown as Credential;

const SECRET = { name: 'token', retired: false, references: [{}, {}] } as unknown as Secret;

const CATALOGUES: RecordCardCatalogues = {
  repositories: [REPOSITORY],
  workSources: [SOURCE],
  forges: [FORGE],
  credentials: [CREDENTIAL],
  secrets: [SECRET],
};

const ROUTE = ['/setup', 'x', 'key'];

describe('recordCard', () => {
  it('resolves each typed kind against its catalogue by key', () => {
    expect(recordCard('repository', 'repo_b', 'blizzard', ROUTE, CATALOGUES)).toEqual({
      type: 'repository',
      name: 'blizzard',
      route: ROUTE,
      retired: false,
      locator: 'acme/blizzard',
      forge: 'github',
      branch: { name: 'main', marker: 'base' },
    });
    expect(recordCard('work_source', 'wsrc_j', 'jira', ROUTE, CATALOGUES)).toMatchObject({
      type: 'work_source',
      provider: 'jira',
      locator: 'acme.atlassian.net',
      flags: ['annotates'],
      builtIn: false,
      retired: true,
    });
    expect(recordCard('forge', 'forge_g', 'github', ROUTE, CATALOGUES)).toMatchObject({ type: 'forge', kind: 'github', host: 'github.com' });
    expect(recordCard('credential', 'cred_a', 'app', ROUTE, CATALOGUES)).toMatchObject({ type: 'credential', binding: 'app', forge: 'github' });
    expect(recordCard('secret', 'token', 'token', ROUTE, CATALOGUES)).toMatchObject({ type: 'secret', references: 2 });
  });

  it('falls back to a name-only card while the record is unresolved', () => {
    expect(recordCard('repository', 'repo_x', 'gone', null, {})).toEqual({
      type: 'repository',
      name: 'gone',
      route: null,
      retired: false,
      locator: null,
      forge: null,
      branch: null,
    });
    expect(recordCard('work_source', 'wsrc_x', 'gone', null, CATALOGUES)).toMatchObject({
      provider: null,
      locator: null,
      forge: null,
      flags: [],
      retired: false,
    });
    expect(recordCard('forge', 'forge_x', 'gone', null, CATALOGUES)).toMatchObject({ kind: null, host: null });
    expect(recordCard('credential', 'cred_x', 'gone', null, CATALOGUES)).toMatchObject({ binding: null, forge: null });
    expect(recordCard('secret', 'nope', 'gone', null, CATALOGUES)).toMatchObject({ references: null });
  });

  it('renders a kind with no typed card as a plain card carrying its detail', () => {
    expect(recordCard('project', 'proj_b', 'blizzard', ROUTE, CATALOGUES, 'the platform')).toEqual({
      type: 'plain',
      name: 'blizzard',
      route: ROUTE,
      retired: false,
      detail: 'the platform',
    });
  });

  it("parses a forge's host from its web base, else its API base, and keeps unparseable text as given", () => {
    const host = (forge: Partial<Forge>) => recordCard('forge', 'f', 'f', null, { forges: [{ ...FORGE, id: 'f', ...forge }] });
    expect(host({ webBase: null, apiBase: 'https://ghe.acme.test/api/v3' })).toMatchObject({ host: 'ghe.acme.test' });
    expect(host({ webBase: 'not a url' })).toMatchObject({ host: 'not a url' });
  });
});

describe('workSourceCard', () => {
  it('marks the built-in source built-in even with no record behind it', () => {
    expect(workSourceCard('hub', null, undefined, true)).toMatchObject({ type: 'work_source', name: 'hub', builtIn: true, provider: null });
  });

  it('takes built-in from the record when not told', () => {
    expect(workSourceCard('hub', null, { ...SOURCE, builtIn: true })).toMatchObject({ builtIn: true });
  });
});

describe('repositoryCard', () => {
  it("shows the repository's own base branch, marked base", () => {
    expect(repositoryCard('blizzard', null, REPOSITORY).branch).toEqual({ name: 'main', marker: 'base' });
  });

  it("replaces it with a link's effective branch and marker", () => {
    expect(repositoryCard('blizzard', null, REPOSITORY, { name: 'rust', marker: 'override' }).branch).toEqual({ name: 'rust', marker: 'override' });
    expect(repositoryCard('blizzard', null, undefined, { name: 'main', marker: 'inherited' }).branch).toEqual({ name: 'main', marker: 'inherited' });
  });
});

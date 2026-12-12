import type { Project } from '../../core/project.domain';
import type { ProjectRunner } from '../../core/runners.domain';
import type { ConfigChange, ConfigFieldChange } from '../../core/config-history/config-history.domain';
import { repository } from '../repositories/repository.builders';
import { builtInWorkSource, workSource } from '../work-sources/work-source.builders';
import type { ProjectChunkCounts, ProjectRepositoryLink, ProjectSourceLink } from './project-read.domain';

import {
  failureFor,
  formerSlugs,
  lensedListState,
  listedProjects,
  linkChoices,
  linkDialogState,
  linkBranch,
  linkedKeys,
  pendingUnlinkNames,
  projectLightTone,
  projectIdForSlug,
  projectRows,
  repositoryChoices,
  repositoryLinkFor,
  repositoryLinkRows,
  servedProjectIds,
  sourceChoices,
  sourceLinkRows,
  wiringCallout,
} from './projects.model';
import { linkCount, projectTabs, queueText } from './project-overview.model';

function project(id: string, slug: string, name: string): Project {
  return { project_id: id, slug, name, description: '', color: 'teal', revision: 1, created_at: '2026-10-01T00:00:00Z' };
}

const BLIZZARD = project('proj_b', 'blizzard', 'Blizzard');
const WINTER = project('proj_w', 'winter', 'Winter');

describe('projectIdForSlug', () => {
  it('resolves a lens only from a matching loaded project', () => {
    expect(projectIdForSlug([BLIZZARD, WINTER], 'winter')).toBe('proj_w');
    expect(projectIdForSlug([BLIZZARD], 'winter')).toBeNull();
    expect(projectIdForSlug(undefined, 'winter')).toBeNull();
    expect(projectIdForSlug([BLIZZARD], null)).toBeNull();
  });
});

function runner(id: string, served: string[], online = true): ProjectRunner {
  return {
    runner_id: id,
    runner_name: id,
    connection: 'online',
    online,
    projects: served.map((projectId) => ({ project_id: projectId, claimable: true })),
  };
}

function change(id: number, diff: ConfigFieldChange[]): ConfigChange {
  return {
    id,
    actor: 'ada',
    actor_name: null,
    apply_id: null,
    door: 'board',
    op: 'edit',
    recorded_at: '2026-10-01T00:00:00Z',
    record_kind: 'project',
    record_key: 'winter',
    record_label: null,
    revision: id,
    diff,
  };
}

function counts(ready: number, running: number, done: number): ProjectChunkCounts {
  return {
    ready,
    running,
    done,
    delivering: 0,
    needs_human: 0,
    not_ready: 0,
    paused: 0,
    stopped: 0,
    terminal: done,
    total: ready + running + done,
    done_since: null,
    waiting_on_human: 0,
  };
}

function sourceLink(link: Pick<ProjectSourceLink, 'name' | 'linked'> & Partial<ProjectSourceLink>): ProjectSourceLink {
  return { project_id: 'proj_b', built_in: false, revision: null, slug: null, ...link };
}

const JIRA_LINK = sourceLink({ name: 'jira', linked: true, revision: 1 });
const HUB_LINK = sourceLink({ name: 'hub', linked: true, built_in: true });
const REPO_LINK = {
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
const GONE_LINK = sourceLink({ name: 'old', linked: false, revision: 2 });

describe('projects model', () => {
  it('lists every project by name', () => {
    expect(projectRows([WINTER, BLIZZARD], new Map(), null).map((row) => row.key)).toEqual(['proj_b', 'proj_w']);
  });

  it("carries each row's project id for its short id", () => {
    expect(projectRows([BLIZZARD, WINTER], new Map(), null).map((row) => row.projectId)).toEqual([
      'proj_b',
      'proj_w',
    ]);
  });

  it('marks a wired project, names what a wanting one needs, and judges neither before its reads answer', () => {
    const served = servedProjectIds([BLIZZARD, WINTER], [runner('r1', ['proj_b']), runner('r2', ['proj_w'], false)]);
    const figures = new Map([
      ['proj_b', { sourceLinks: [HUB_LINK, JIRA_LINK], repositoryLinks: [REPO_LINK] }],
      ['proj_w', { sourceLinks: [HUB_LINK], repositoryLinks: [] }],
    ]);
    const rows = projectRows([BLIZZARD, WINTER], figures, served);
    expect(rows.map((row) => [row.key, row.wired, row.needs])).toEqual([
      ['proj_b', true, null],
      ['proj_w', false, 'needs a work source, a repository, a runner'],
    ]);
    const unread = projectRows([BLIZZARD], figures, null)[0];
    expect([unread.wired, unread.needs]).toEqual([false, null]);
    expect(projectRows([BLIZZARD], new Map(), served)[0].needs).toBeNull();
    expect(servedProjectIds([WINTER], undefined)).toBeNull();
  });

  it('reads a project whose only server the hub judges cannot claim it as served by no one', () => {
    const paused = { ...runner('r1', ['proj_b']), projects: [{ project_id: 'proj_b', claimable: false }] };

    expect(servedProjectIds([BLIZZARD], [paused])).toEqual(new Set());
  });

  it('lists every project, and counts only links in force', () => {
    expect(listedProjects([BLIZZARD, WINTER])).toEqual([BLIZZARD, WINTER]);
    expect(listedProjects(undefined)).toEqual([]);
    expect(linkCount([JIRA_LINK, GONE_LINK])).toBe(1);
    expect(linkCount(undefined)).toBeNull();
    expect(projectTabs(2, null).map((tab) => [tab.label, tab.count ?? null])).toEqual([
      ['Overview', null],
      ['Linked sources', 2],
      ['Linked repositories', null],
      ['Revisions', null],
    ]);
  });

  it('carries its project color on a row', () => {
    expect(projectRows([BLIZZARD], new Map(), null)[0].color).toBe('teal');
  });

  it("reads the queue with today's done from the read's done_since, not its all-time done", () => {
    expect(queueText({ ...counts(1, 2, 40), done_since: 3 })).toBe('1 ready · 2 running · 3 done today');
    expect(queueText({ ...counts(0, 0, 40), done_since: 0 })).toBe('0 ready · 0 running · 0 done today');
    expect(queueText({ ...counts(0, 2, 40), done_since: null })).toBe('0 ready · 2 running');
  });

  it('reads former slugs from the history, newest first, without the current one', () => {
    const history = [
      change(1, [{ field: 'slug', old: 'default', new: 'core', old_label: null, new_label: null }]),
      change(2, [{ field: 'name', old: 'Default', new: 'Core', old_label: null, new_label: null }]),
      change(3, [{ field: 'slug', old: 'core', new: 'blizzard', old_label: null, new_label: null }]),
      change(4, [{ field: 'slug', old: 'blizzard', new: 'default', old_label: null, new_label: null }]),
    ];
    expect(formerSlugs(history, project('proj_b', 'default', 'Default'))).toEqual(['blizzard', 'core']);
    expect(formerSlugs(undefined, BLIZZARD)).toEqual([]);
  });

  it('lists the links in force — the built-in source first — and drops unlinked ones', () => {
    const rows = sourceLinkRows(
      [
        sourceLink({ name: 'wsrc_o', slug: 'old', linked: false, revision: 2 }),
        sourceLink({ name: 'wsrc_j', slug: 'jira', linked: true, revision: 1 }),
        sourceLink({ name: 'hub', slug: 'hub', linked: true, built_in: true }),
      ],
    );
    expect(rows.map((row) => [row.key, row.name, row.builtIn, row.card.type, row.card.route])).toEqual([
      ['hub', 'hub', true, 'work_source', ['/setup', 'work-sources', 'hub']],
      ['wsrc_j', 'jira', false, 'work_source', ['/setup', 'work-sources', 'wsrc_j']],
    ]);
    const repositories = [repository({ id: 'repo_b', slug: 'blizzard', name: 'Blizzard', owner: 'acme', baseBranch: 'main' })];
    expect(
      repositoryLinkRows(
        [{ project_id: 'proj_b', repository_id: 'repo_b', slug: 'blizzard', name: 'Blizzard', linked: true, revision: 3, position: null, base_branch: null, effective_base_branch: 'main' }],
        repositories,
      ),
    ).toEqual([
      {
        key: 'repo_b',
        name: 'blizzard',
        checkNames: 'None',
        builtIn: false,
        revision: 3,
        branch: { name: 'main', marker: 'inherited', override: null, inherits: 'main' },
        card: {
          type: 'repository',
          name: 'blizzard',
          route: ['/setup', 'repositories', 'repo_b'],
          retired: false,
          locator: 'acme/blizzard',
          forge: 'github',
          branch: { name: 'main', marker: 'inherited' },
        },
      },
    ]);
  });

  it('finds the repository link a row stands for', () => {
    const link = (repository_id: string): ProjectRepositoryLink => ({
      project_id: 'proj_b', repository_id, slug: repository_id, name: repository_id, linked: true, revision: 1,
      position: null, base_branch: null, effective_base_branch: 'main',
    });
    const links = [link('repo_a'), link('repo_b')];
    expect(repositoryLinkFor(links, 'repo_b')).toBe(links[1]);
    expect(repositoryLinkFor(links, 'repo_x')).toBeUndefined();
    expect(repositoryLinkFor(undefined, 'repo_a')).toBeUndefined();
  });

  it("marks a repository link's own branch as an override over the branch it would inherit", () => {
    const link: ProjectRepositoryLink = {
      project_id: 'proj_b',
      repository_id: 'repo_b',
      slug: 'blizzard',
      name: 'Blizzard',
      linked: true,
      revision: 4,
      position: null,
      base_branch: 'rust-rewrite',
      effective_base_branch: 'rust-rewrite',
    };
    expect(linkBranch(link, repository({ id: 'repo_b', baseBranch: 'main' }))).toEqual({
      name: 'rust-rewrite',
      marker: 'override',
      override: 'rust-rewrite',
      inherits: 'main',
    });
    expect(linkBranch({ ...link, base_branch: null, effective_base_branch: 'main' }, undefined)).toEqual({
      name: 'main',
      marker: 'inherited',
      override: null,
      inherits: null,
    });
  });

  it.each([null, 'custom'])('uses the effective branch for the row and card with override %s, even without a catalogue record', (override) => {
    const link = { ...REPO_LINK, base_branch: override, effective_base_branch: 'effective', revision: 7 };
    for (const records of [[], [repository({ id: 'repo_b', baseBranch: 'catalogue' })]]) {
      const [row] = repositoryLinkRows([link], records);
      const marker = override === null ? 'inherited' : 'override';
      expect(row.revision).toBe(7);
      expect(row.branch).toEqual({ name: 'effective', marker, override, inherits: records.length ? 'catalogue' : null });
      expect(row.card).toMatchObject({ branch: { name: 'effective', marker } });
    }
  });

  it('keeps the repository links in the landing order the hub lists them in', () => {
    const link = (repository_id: string, slug: string, position: number | null): ProjectRepositoryLink => ({
      project_id: 'proj_b',
      repository_id,
      slug,
      name: slug,
      linked: true,
      revision: 1,
      position,
      base_branch: null,
      effective_base_branch: 'main',
    });
    const rows = repositoryLinkRows([link('repo_w', 'web', 1), link('repo_a', 'api', 2), link('repo_c', 'cli', null)], []);
    expect(rows.map((row) => row.name)).toEqual(['web', 'api', 'cli']);
  });

  it('labels the records that take a new link and orders them by key', () => {
    const choices = linkChoices(
      [
        { key: 'jira', name: 'jira', retired: false, builtIn: false },
        { key: 'gh', name: 'gh', retired: false, builtIn: false },
        { key: 'retired', name: 'retired', retired: true, builtIn: false },
      ],
      linkedKeys([sourceLink({ name: 'jira', linked: false, revision: 2 })]),
      (name) => (name === 'gh' ? 'github' : ''),
    );
    expect(choices).toEqual([
      { value: 'gh', label: 'gh — github' },
      { value: 'jira', label: 'jira' },
    ]);
  });

  it('judges a link dialog by its reads, empty only once they answer with nothing to offer', () => {
    const read = (pending: boolean, error = false) => ({ isPending: () => pending, isError: () => error });
    const choice = [{ value: 'gh', label: 'gh' }];
    expect(linkDialogState([read(false), read(true)], [])).toBe('loading');
    expect(linkDialogState([read(false), read(false, true)], [])).toBe('error');
    expect(linkDialogState([read(false), read(false)], [])).toBe('empty');
    expect(linkDialogState([read(false), read(false)], choice)).toBe('ready');
  });

  it('labels the work sources a project may link, never the built-in source', () => {
    const sources = [
      builtInWorkSource(),
      workSource({ id: 'wsrc_j', slug: 'jira', name: 'Jira board', provider: 'jira', locator: 'ACME' }),
      workSource({ id: 'wsrc_g', slug: 'gh', name: 'gh', provider: 'github', locator: null }),
      workSource({ id: 'wsrc_l', slug: 'linked', name: 'linked' }),
    ];
    expect(sourceChoices(sources, [sourceLink({ name: 'wsrc_l', linked: true, revision: 1 })])).toEqual([
      { value: 'wsrc_g', label: 'gh — github' },
      { value: 'wsrc_j', label: 'jira — Jira board · jira · ACME' },
    ]);
  });

  it('labels the repositories a project may link with the branch a new link inherits', () => {
    const repositories = [
      repository({ id: 'repo_b', slug: 'blizzard', name: 'Blizzard', owner: 'acme', repo: 'blizzard', baseBranch: 'main' }),
      repository({ id: 'repo_r', slug: 'old', retired: true }),
    ];
    expect(repositoryChoices(repositories, [])).toEqual([{ value: 'repo_b', label: 'blizzard — Blizzard · acme/blizzard · main' }]);
  });

  it('holds a failure against its own panel only', () => {
    const failure = { kind: 'source' as const, message: 'Unlink failed.' };
    expect(failureFor(failure, 'source')).toBe('Unlink failed.');
    expect(failureFor(failure, 'repository')).toBeNull();
    expect(failureFor(null, 'source')).toBeNull();
  });

  it("waits for a lensed list's links before showing it", () => {
    expect(lensedListState(false, true, 'ready')).toBe('loading');
    expect(lensedListState(true, false, 'ready')).toBe('error');
    expect(lensedListState(false, false, 'empty')).toBe('empty');
  });

  it('calls out what a project lacks, and nothing for a wired one', () => {
    expect(wiringCallout(['work source', 'repository', 'runner'])).toBe(
      'This project has no work source and no repository and no runner yet. Its ready work waits in the queue until a runner serves it.',
    );
    expect(wiringCallout(['runner'], 2)).toBe(
      'This project has no runner yet. Its 2 ready chunks wait in the queue until a runner serves it.',
    );
    expect(wiringCallout(['runner'], 1)).toBe(
      'This project has no runner yet. Its 1 ready chunk waits in the queue until a runner serves it.',
    );
    expect(wiringCallout(['repository'], 4)).toBe('This project has no repository yet.');
    expect(wiringCallout([])).toBeNull();
  });

  it("tones a project's light by its wiring", () => {
    expect(projectLightTone({ wired: true, needs: null })).toBe('done');
    expect(projectLightTone({ wired: false, needs: 'needs a runner' })).toBe('needs');
    expect(projectLightTone({ wired: false, needs: null })).toBe('idle');
  });

  it("names the links of one project and kind an unlink is in flight for", () => {
    const vars = (projectId: string, kind: 'source' | 'repository', name: string, linked: boolean) => ({
      projectId,
      kind,
      name,
      linked,
      revision: linked ? null : 1,
    });
    const pending = [
      vars('proj_b', 'source', 'wsrc_j', false),
      vars('proj_b', 'source', 'wsrc_g', false),
      vars('proj_b', 'source', 'wsrc_n', true),
      vars('proj_b', 'repository', 'repo_c', false),
      vars('proj_w', 'source', 'wsrc_x', false),
    ];
    expect(pendingUnlinkNames(pending, 'proj_b', 'source')).toEqual(new Set(['wsrc_j', 'wsrc_g']));
    expect(pendingUnlinkNames(pending, 'proj_b', 'repository')).toEqual(new Set(['repo_c']));
    expect(pendingUnlinkNames([], 'proj_b', 'source').size).toBe(0);
    expect(pendingUnlinkNames(pending, null, 'source').size).toBe(0);
  });
});

import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter, Router } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import type { InAppLink } from 'fleet/shell';
import {
  chunkCountsView,
  configChangesPage,
  configChangeView,
  OPERATOR_ME_RESPONSE,
  type RequestClientStub,
  repositoryLinkView,
  repositorySummary,
  runnerRegistryView,
  settle,
  sourceLinkView,
  type StubDetailBody,
  type StubHttpError,
  stubError,
  stubHubClient,
  workSourceSummary,
} from 'fleet/testing';

import { hubProjectKey } from '../../core/query-keys';
import { ProjectLens, lensLink } from '../../core/project-lens';
import type { Project } from '../../core/project.domain';
import { ProjectDetail } from './project-detail';

type Routes = Parameters<typeof stubHubClient>[0];

const BLIZZARD: Project = {
  project_id: 'proj_b',
  slug: 'blizzard',
  name: 'Blizzard',
  description: 'The platform',
  color: 'teal',
  revision: 3,
  created_at: '2026-10-01T00:00:00Z',
};
const SOURCES = {
  sources: [
    workSourceSummary({
      name: 'hub',
      slug: 'hub',
      work_source_id: null,
      provider: null,
      built_in: true,
      annotate: false,
      edit: false,
      revision: null,
      created_at: null,
      created_by: null,
    }),
    workSourceSummary({
      work_source_id: 'wsrc_j',
      slug: 'jira',
      name: 'jira',
      provider: 'jira',
      locator: 'acme.atlassian.net',
      annotate: false,
      edit: true,
      revision: 1,
    }),
    workSourceSummary({
      work_source_id: 'wsrc_g',
      slug: 'gh',
      name: 'gh',
      provider: 'github',
      locator: 'acme/blizzard',
      annotate: false,
      edit: true,
      revision: 1,
    }),
  ],
};
const REPOSITORIES = {
  repositories: [
    repositorySummary({
      repository_id: 'repo_c',
      slug: 'core',
      name: 'Core',
      owner: 'acme',
      repo: 'core',
      base_branch: 'main',
      revision: 1,
    }),
  ],
};
const SOURCE_LINKS = {
  source_links: [
    sourceLinkView({ project_id: 'proj_b', name: 'hub', slug: 'hub', linked: true, built_in: true, revision: null }),
    sourceLinkView({ project_id: 'proj_b', name: 'wsrc_j', slug: 'jira', linked: true, revision: 2 }),
  ],
};
const HISTORY = configChangesPage({
  changes: [
    configChangeView({
      id: 7,
      actor: 'ada',
      actor_name: 'Ada Lovelace',
      door: 'board',
      op: 'edit',
      record_key: 'proj_b',
      record_kind: 'project',
      recorded_at: '2026-10-02T00:00:00Z',
      revision: 2,
      diff: [{ field: 'slug', old: 'default', new: 'blizzard', old_label: null, new_label: null }],
    }),
  ],
});

/** An operator who may change configuration and read the members. */
const EDITOR = {
  ...OPERATOR_ME_RESPONSE,
  permissions: [...OPERATOR_ME_RESPONSE.permissions, 'config:edit' as const, 'user:manage' as const],
};

function lensOn(project: Project | null) {
  const slug = project?.slug ?? null;
  return {
    slug: signal(slug).asReadonly(),
    lensed: signal(slug !== null).asReadonly(),
    link: (link: InAppLink) => lensLink(link, slug),
  };
}

/** Render what has arrived without waiting for the app to be stable, for a read held open on purpose. */
async function pump(fixture: { detectChanges: () => void }): Promise<void> {
  for (let i = 0; i < 8; i += 1) {
    fixture.detectChanges();
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
}

describe('ProjectDetail', () => {
  let stub: RequestClientStub;
  afterEach(() => {
    stub?.restore();
    document.querySelectorAll('dialog').forEach((d) => d.remove());
  });

  async function open(url: string, runners: ReturnType<typeof runnerRegistryView>[] = [], overrides: Routes = {}, holding = false) {
    stub = stubHubClient({
      'GET /api/me': () => EDITOR,
      'GET /api/projects/{project}': () => BLIZZARD,
      'PATCH /api/projects/{project}': () => ({ ...BLIZZARD, slug: 'blizzard-hub', revision: 4 }),
      'GET /api/projects/{project}/source-links': () => SOURCE_LINKS,
      'GET /api/projects/{project}/repository-links': () => ({ repository_links: [] }),
      'PUT /api/projects/{project}/source-links/{source}': (_request, { source }) => sourceLinkView({ name: source }),
      'POST /api/projects/{project}/source-links/{source}/retire': (_request, { source }) =>
        sourceLinkView({ name: source, linked: false, revision: 3 }),
      'GET /api/work-sources': () => SOURCES,
      'GET /api/repositories': () => REPOSITORIES,
      'GET /api/runners': () => ({ runners }),
      'GET /api/config/changes': () => HISTORY,
      'GET /api/chunk-counts': () => chunkCountsView({ ready: 2, running: 1, done: 40, done_since: 4 }),
      ...overrides,
    });
    TestBed.configureTestingModule({
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        provideRouter([
          { path: 'setup/projects/:key', component: ProjectDetail },
          { path: 'p/:projectSlug/gardening', children: [] },
        ]),
        { provide: ProjectLens, useValue: lensOn(null) },
      ],
    });
    const harness = await RouterTestingHarness.create();
    if (holding) {
      // A read held open keeps the app unstable, so stability can never be awaited.
      void harness.navigateByUrl(url);
      await pump(harness.fixture);
    } else {
      await harness.navigateByUrl(url);
      await settle(harness.fixture);
    }
    return { harness, el: harness.routeNativeElement as HTMLElement, router: TestBed.inject(Router) };
  }

  const text = (el: HTMLElement, testid: string) => el.querySelector(`[data-testid="${testid}"]`)?.textContent ?? '';

  async function click(harness: RouterTestingHarness, el: HTMLElement, testid: string) {
    el.querySelector<HTMLElement>(`[data-testid="${testid}"]`)!.click();
    await settle(harness.fixture);
  }

  it('overviews the project: its facts, who serves it, and what it lacks', async () => {
    const { el } = await open('/setup/projects/proj_b');
    expect(text(el, 'admin-projects-detail')).toContain('Blizzard');
    expect(text(el, 'admin-projects-description')).toContain('The platform');
    expect(text(el, 'admin-projects-former-slugs')).toContain('default');
    expect(text(el, 'admin-projects-queue')).toContain('2 ready · 1 running · 4 done today');
    expect(el.querySelector('[data-testid="admin-projects-draws"]')).toBeNull();
    expect(el.querySelector('[data-testid="admin-projects-lands"]')).toBeNull();
    expect(text(el, 'admin-projects-served-by')).toContain('No runner serves this project.');
    expect(text(el, 'admin-projects-callout')).toContain('no repository and no runner');
    expect(text(el, 'admin-projects-callout')).toContain('Its 2 ready chunks wait in the queue');
    expect(text(el, 'admin-projects-tab-sources')).toContain('2');
    expect(text(el, 'admin-projects-tab-repositories')).toContain('0');
  });

  it("names who made each revision by the hub's name for them", async () => {
    const { harness, el } = await open('/setup/projects/proj_b');
    expect(text(el, 'admin-projects-last-change')).toContain('by Ada Lovelace via board');
    await click(harness, el, 'admin-projects-tab-revisions');
    expect(text(el, 'admin-projects-revisions')).toContain('Ada Lovelace via board');
    expect(text(el, 'admin-projects-revisions')).not.toContain('ada via');
    expect(stub.forRoute('/api/members')).toHaveLength(0);
  });

  it("asks for today's done from the browser's local midnight", async () => {
    await open('/setup/projects/proj_b');
    const now = new Date();
    const midnight = new Date(now.getFullYear(), now.getMonth(), now.getDate()).toISOString();
    const reads = stub.forRoute('/api/chunk-counts');
    const search = new URLSearchParams(reads.at(-1)?.search ?? '');
    expect(search.get('project')).toBe('blizzard');
    expect(search.get('done_since')).toBe(midnight);
  });

  it('lists the linked sources as cards on their tab, where the links are edited', async () => {
    const { harness, el } = await open('/setup/projects/proj_b');
    expect(el.querySelector('[data-testid="admin-projects-sources-rows"]')).toBeNull();
    await click(harness, el, 'admin-projects-tab-sources');
    expect(text(el, 'admin-projects-sources-card-hub')).toContain('built-in');
    expect(text(el, 'admin-projects-sources-card-jira')).toContain('jira · acme.atlassian.net');
    expect(el.querySelector('[data-testid="admin-projects-sources-unlink-hub"]')).toBeNull();
    expect(el.querySelector('[data-testid="admin-projects-sources-unlink-jira"]')).not.toBeNull();
    expect(el.querySelector('[data-testid="admin-projects-served-by-open"]')).toBeNull();
    await click(harness, el, 'admin-projects-tab-repositories');
    expect(text(el, 'admin-projects-repositories-empty')).toContain('No repository is linked');
  });

  it('names the runners that serve it and drops the runner from the callout', async () => {
    const serving = runnerRegistryView({
      runner_id: 'rnr_1',
      runner_name: 'desk',
      added_at: '2026-10-01T00:00:00Z',
      connection: 'online',
      hub_paused: false,
      online: true,
      projects: [{ entry: 'blizzard', project_id: 'proj_b', claimable: true, color: null, name: null, slug: null }],
    });
    const { el } = await open('/setup/projects/proj_b', [serving]);
    expect(text(el, 'admin-projects-served-by')).toContain('desk');
    expect(text(el, 'admin-projects-served-by')).toContain('online');
    expect(text(el, 'admin-projects-callout')).not.toContain('runner');
  });

  it('opens a project named by a former slug and rewrites the URL to its id', async () => {
    const { router } = await open('/setup/projects/default');
    expect(router.url).toBe('/setup/projects/proj_b');
  });

  it('changes the slug by id at the shown revision, showing the slug it leaves', async () => {
    const { harness, el } = await open('/setup/projects/proj_b');
    el.querySelector<HTMLElement>('[data-testid="admin-projects-edit"]')!.click();
    await settle(harness.fixture);
    const input = document.querySelector<HTMLInputElement>('[data-testid="admin-projects-edit-field-slug"]')!;
    input.value = 'blizzard-hub';
    input.dispatchEvent(new Event('input'));
    await settle(harness.fixture);
    const diff = document.querySelector('[data-testid="admin-projects-edit-diff"]')!.textContent!;
    expect(diff).toContain('blizzard');
    expect(diff).toContain('blizzard-hub');
    document.querySelector<HTMLElement>('[data-testid="kit-form-save"]')!.click();
    await settle(harness.fixture);

    const patch = stub.forRoute('/api/projects/proj_b', 'PATCH');
    expect(patch).toHaveLength(1);
    expect(patch[0].body).toEqual({ slug: 'blizzard-hub' });
    expect(patch[0].headers['if-match']).toBe('3');
  });

  it('keeps the opening revision and draft through a refresh and stale refusal', async () => {
    const { harness, el } = await open('/setup/projects/proj_b', [], {
      'PATCH /api/projects/{project}': () => stubError(409, { detail: 'stale revision' }),
    });
    await click(harness, el, 'admin-projects-edit');
    const input = document.querySelector<HTMLInputElement>('[data-testid="admin-projects-edit-field-description"]')!;
    input.value = 'My draft';
    input.dispatchEvent(new Event('input'));
    TestBed.inject(QueryClient).setQueryData(hubProjectKey('proj_b'), { ...BLIZZARD, revision: 9, description: 'Other edit' });
    await settle(harness.fixture);
    expect(input.value).toBe('My draft');
    document.querySelector<HTMLElement>('[data-testid="kit-form-save"]')!.click();
    await settle(harness.fixture);
    const patch = stub.forRoute('/api/projects/proj_b', 'PATCH');
    expect(patch[0].headers['if-match']).toBe('3');
    expect(patch[0].body).toEqual({ description: 'My draft' });
    expect(input.value).toBe('My draft');
    expect(document.querySelector('[data-testid="kit-form-line"]')?.textContent).toContain('stale revision');
  });

  it('focuses an invalid slug without sending a patch', async () => {
    const { harness, el } = await open('/setup/projects/proj_b');
    await click(harness, el, 'admin-projects-edit');
    const input = document.querySelector<HTMLInputElement>('[data-testid="admin-projects-edit-field-slug"]')!;
    input.value = 'Bad slug';
    input.dispatchEvent(new Event('input'));
    await settle(harness.fixture);
    document.querySelector<HTMLElement>('[data-testid="kit-form-save"]')!.click();
    await settle(harness.fixture);
    expect(stub.forRoute('/api/projects/proj_b', 'PATCH')).toHaveLength(0);
    expect(document.activeElement).toBe(input);
  });

  it('binds a hub slug refusal and focuses the field', async () => {
    const refusal = stubError(422, {
      detail: [{ loc: ['body', 'slug'], msg: 'Slug is unavailable', type: 'value_error' }],
    });
    const { harness, el } = await open('/setup/projects/proj_b', [], {
      'PATCH /api/projects/{project}': () => refusal,
    });
    await click(harness, el, 'admin-projects-edit');
    const input = document.querySelector<HTMLInputElement>('[data-testid="admin-projects-edit-field-slug"]')!;
    input.value = 'taken';
    input.dispatchEvent(new Event('input'));
    await settle(harness.fixture);
    document.querySelector<HTMLElement>('[data-testid="kit-form-save"]')!.click();
    await settle(harness.fixture);
    expect(document.querySelector('[data-testid="admin-projects-edit-dialog"]')?.textContent).toContain('Slug is unavailable');
    expect(document.activeElement).toBe(input);
  });

  /** Open the Edit dialog, pick a palette color in it, and save. */
  async function saveColor(harness: RouterTestingHarness, el: HTMLElement, pick: () => Promise<void>) {
    await click(harness, el, 'admin-projects-edit');
    await pick();
    document.querySelector<HTMLElement>('[data-testid="kit-form-save"]')!.click();
    await settle(harness.fixture);
  }

  it('states the color, and saves one picked in the Edit dialog by id at the shown revision', async () => {
    const { harness, el } = await open('/setup/projects/proj_b');
    expect(text(el, 'admin-projects-color')).toContain('teal');
    expect(el.querySelector('[data-testid="admin-projects-color-open"]')).toBeNull();
    await saveColor(harness, el, async () => {
      document.querySelector<HTMLElement>('[data-testid="project-color-pink"]')!.click();
      await settle(harness.fixture);
    });

    const patch = stub.forRoute('/api/projects/proj_b', 'PATCH');
    expect(patch).toHaveLength(1);
    expect(patch[0].body).toEqual({ color: 'pink' });
    expect(patch[0].headers['if-match']).toBe('3');
  });

  it('saves a committed custom hex as the color', async () => {
    const { harness, el } = await open('/setup/projects/proj_b');
    await saveColor(harness, el, async () => {
      document.querySelector<HTMLElement>('[data-testid="project-color-custom"]')!.click();
      await settle(harness.fixture);
      const field = document.querySelector<HTMLInputElement>('[data-testid="project-color-custom-input"]')!;
      field.value = '#FF8800';
      field.dispatchEvent(new Event('input'));
      await settle(harness.fixture);
    });

    const patch = stub.forRoute('/api/projects/proj_b', 'PATCH');
    expect(patch).toHaveLength(1);
    expect(patch[0].body).toEqual({ color: '#ff8800' });
  });

  it("shows the hub's refusal of a color in the Edit dialog", async () => {
    const refusal = stubError(422, {
      detail: [{ loc: ['body', 'color'], msg: 'must be one of red, or a #rrggbb hex color', type: 'value_error' }],
    });
    const { harness, el } = await open('/setup/projects/proj_b', [], { 'PATCH /api/projects/{project}': () => refusal });
    await saveColor(harness, el, async () => {
      document.querySelector<HTMLElement>('[data-testid="project-color-pink"]')!.click();
      await settle(harness.fixture);
    });
    expect(document.querySelector('[data-testid="admin-projects-edit-field-slug"]')).not.toBeNull();
    expect(document.body.textContent).toContain('#rrggbb');
  });

  it('links a source the project does not link yet, and unlinks one at its revision', async () => {
    const { harness, el } = await open('/setup/projects/proj_b');
    await click(harness, el, 'admin-projects-tab-sources');
    el.querySelector<HTMLElement>('[data-testid="admin-projects-sources-link"]')!.click();
    await settle(harness.fixture);
    const dialog = document.querySelector('[data-testid="admin-projects-link-source-dialog"]')!;
    expect(dialog.textContent).toContain('gh — github · acme/blizzard');
    expect(dialog.textContent).not.toContain('Narrow');
    document.querySelector<HTMLElement>('[data-testid="admin-projects-link-source-save"]')!.click();
    await settle(harness.fixture);
    expect(stub.forRoute('/api/projects/proj_b/source-links/wsrc_g', 'PUT')).toHaveLength(1);
    expect(document.querySelector('[data-testid="admin-projects-link-source-dialog"]')).toBeNull();

    el.querySelector<HTMLElement>('[data-testid="admin-projects-sources-unlink-jira"]')!.click();
    await settle(harness.fixture);
    const retire = stub.forRoute('/api/projects/proj_b/source-links/wsrc_j/retire', 'POST');
    expect(retire).toHaveLength(1);
    expect(retire[0].headers['if-match']).toBe('2');
  });

  it('offers no write when every eligible source is linked', async () => {
    const { harness, el } = await open('/setup/projects/proj_b', [], {
      'GET /api/projects/{project}/source-links': () => ({
        source_links: [...SOURCE_LINKS.source_links, sourceLinkView({ project_id: 'proj_b', name: 'wsrc_g', linked: true })],
      }),
    });
    await click(harness, el, 'admin-projects-tab-sources');
    await click(harness, el, 'admin-projects-sources-link');
    expect(document.querySelector('[data-testid="admin-projects-link-source-none"]')).not.toBeNull();
    const button = document.querySelector<HTMLButtonElement>('[data-testid="admin-projects-link-source-save"]')!;
    expect(button.disabled).toBe(true);
    button.click();
    await settle(harness.fixture);
    expect(stub.forRoute('/api/projects/proj_b/source-links/wsrc_g', 'PUT')).toHaveLength(0);
  });

  it('selects the first choice when the catalogue arrives after opening', async () => {
    let release!: (value: typeof SOURCES) => void;
    const delayed = new Promise<typeof SOURCES>((resolve) => { release = resolve; });
    const { harness, el } = await open('/setup/projects/proj_b', [], { 'GET /api/work-sources': () => delayed }, true);
    await pump(harness.fixture);
    el.querySelector<HTMLElement>('[data-testid="admin-projects-tab-sources"]')?.click();
    await pump(harness.fixture);
    el.querySelector<HTMLElement>('[data-testid="admin-projects-sources-link"]')!.click();
    await pump(harness.fixture);
    release(SOURCES);
    await settle(harness.fixture);
    document.querySelector<HTMLElement>('[data-testid="admin-projects-link-source-save"]')!.click();
    await settle(harness.fixture);
    expect(stub.forRoute('/api/projects/proj_b/source-links/wsrc_g', 'PUT')).toHaveLength(1);
  });

  it('closes an open link dialog when the route changes to another project', async () => {
    const { harness, el, router } = await open('/setup/projects/proj_b', [], {
      'GET /api/projects/{project}': (_request, { project }) => project === 'proj_b' ? BLIZZARD : { ...BLIZZARD, project_id: 'proj_other', name: 'Other' },
    });
    await click(harness, el, 'admin-projects-tab-sources');
    await click(harness, el, 'admin-projects-sources-link');
    expect(document.querySelector('[data-testid="admin-projects-link-source-dialog"]')).not.toBeNull();
    await router.navigateByUrl('/setup/projects/proj_other');
    await settle(harness.fixture);
    expect(document.querySelector('[data-testid="admin-projects-link-source-dialog"]')).toBeNull();
  });

  it.each([false, true])('keeps a newly opened link dialog after an earlier link succeeds (return to original: %s)', async (returnToOriginal) => {
    let release!: (value: ReturnType<typeof sourceLinkView>) => void;
    const delayed = new Promise<ReturnType<typeof sourceLinkView>>((resolve) => { release = resolve; });
    const { harness, el, router } = await open('/setup/projects/proj_b', [], {
      'GET /api/projects/{project}': (_request, { project }) => project === 'proj_b' ? BLIZZARD : { ...BLIZZARD, project_id: 'proj_other', name: 'Other' },
      'PUT /api/projects/{project}/source-links/{source}': () => delayed,
    });
    await click(harness, el, 'admin-projects-tab-sources');
    await click(harness, el, 'admin-projects-sources-link');
    document.querySelector<HTMLElement>('[data-testid="admin-projects-link-source-save"]')!.click();
    await pump(harness.fixture);
    expect(document.querySelector<HTMLButtonElement>('[data-testid="admin-projects-link-source-save"]')!.disabled).toBe(true);
    await router.navigateByUrl('/setup/projects/proj_other');
    await pump(harness.fixture);
    if (returnToOriginal) {
      await router.navigateByUrl('/setup/projects/proj_b');
      await pump(harness.fixture);
    }
    el.querySelector<HTMLElement>('[data-testid="admin-projects-tab-sources"]')!.click();
    await pump(harness.fixture);
    el.querySelector<HTMLElement>('[data-testid="admin-projects-sources-link"]')!.click();
    await pump(harness.fixture);
    expect(document.querySelector<HTMLButtonElement>('[data-testid="admin-projects-link-source-save"]')!.disabled).toBe(false);
    const cancel = document.querySelector<HTMLButtonElement>('[data-testid="admin-projects-link-source-cancel"]')!;
    expect(cancel.disabled).toBe(false);
    cancel.click();
    await pump(harness.fixture);
    expect(document.querySelector('[data-testid="admin-projects-link-source-dialog"]')).toBeNull();
    el.querySelector<HTMLElement>('[data-testid="admin-projects-sources-link"]')!.click();
    await pump(harness.fixture);
    const choice = document.querySelector<HTMLElement>('[data-testid="admin-projects-link-source-choice"]')!;
    const selection = choice.textContent;
    expect(selection).toContain('gh');
    release(sourceLinkView({ name: 'wsrc_g' }));
    await settle(harness.fixture);
    expect(document.querySelector('[data-testid="admin-projects-link-source-dialog"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="admin-projects-link-source-choice"]')!.textContent).toBe(selection);
  });

  it.each([false, true])('discards a delayed link refusal after navigation and reopening (return to original: %s)', async (returnToOriginal) => {
    let release!: (value: StubHttpError<number, StubDetailBody>) => void;
    const delayed = new Promise<StubHttpError<number, StubDetailBody>>((resolve) => { release = resolve; });
    const { harness, el, router } = await open('/setup/projects/proj_b', [], {
      'GET /api/projects/{project}': (_request, { project }) => project === 'proj_b' ? BLIZZARD : { ...BLIZZARD, project_id: 'proj_other', name: 'Other' },
      'PUT /api/projects/{project}/source-links/{source}': () => delayed,
    });
    await click(harness, el, 'admin-projects-tab-sources');
    await click(harness, el, 'admin-projects-sources-link');
    document.querySelector<HTMLElement>('[data-testid="admin-projects-link-source-save"]')!.click();
    await pump(harness.fixture);
    await router.navigateByUrl('/setup/projects/proj_other');
    await pump(harness.fixture);
    if (returnToOriginal) {
      await router.navigateByUrl('/setup/projects/proj_b');
      await pump(harness.fixture);
    }
    el.querySelector<HTMLElement>('[data-testid="admin-projects-tab-sources"]')!.click();
    await pump(harness.fixture);
    el.querySelector<HTMLElement>('[data-testid="admin-projects-sources-link"]')!.click();
    await pump(harness.fixture);
    expect(document.querySelector<HTMLButtonElement>('[data-testid="admin-projects-link-source-save"]')!.disabled).toBe(false);
    expect(document.querySelector<HTMLButtonElement>('[data-testid="admin-projects-link-source-cancel"]')!.disabled).toBe(false);
    const active = document.activeElement;
    release(stubError(409, { detail: 'old link failed' }));
    await settle(harness.fixture);
    expect(document.querySelector('[data-testid="admin-projects-link-source-dialog"]')).not.toBeNull();
    expect(document.body.textContent).not.toContain('old link failed');
    expect(document.activeElement).toBe(active);
  });

  it.each([
    ['links', 'GET /api/projects/{project}/source-links'],
    ['catalogue', 'GET /api/work-sources'],
  ] as const)('says nothing is left to link only once the %s read answers', async (_read, route) => {
    let fail!: () => void;
    const failed = new Promise<StubHttpError<number, StubDetailBody>>((resolve) => { fail = () => resolve(stubError(500, { detail: 'down' })); });
    const { harness, el } = await open('/setup/projects/proj_b', [], { [route]: () => failed }, true);
    el.querySelector<HTMLElement>('[data-testid="admin-projects-tab-sources"]')!.click();
    await pump(harness.fixture);
    el.querySelector<HTMLElement>('[data-testid="admin-projects-sources-link"]')!.click();
    await pump(harness.fixture);
    expect(document.querySelector('[data-testid="admin-projects-link-source-loading"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="admin-projects-link-source-none"]')).toBeNull();
    expect(document.querySelector<HTMLButtonElement>('[data-testid="admin-projects-link-source-save"]')!.disabled).toBe(true);
    fail();
    await settle(harness.fixture);
    expect(document.querySelector('[data-testid="admin-projects-link-source-error"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="admin-projects-link-source-none"]')).toBeNull();
    expect(document.querySelector<HTMLButtonElement>('[data-testid="admin-projects-link-source-save"]')!.disabled).toBe(true);
  });

  it('never seeds a linked record when the catalogue arrives before the links', async () => {
    let release!: (value: typeof SOURCE_LINKS) => void;
    const delayed = new Promise<typeof SOURCE_LINKS>((resolve) => { release = resolve; });
    const { harness, el } = await open('/setup/projects/proj_b', [], { 'GET /api/projects/{project}/source-links': () => delayed }, true);
    el.querySelector<HTMLElement>('[data-testid="admin-projects-tab-sources"]')!.click();
    await pump(harness.fixture);
    el.querySelector<HTMLElement>('[data-testid="admin-projects-sources-link"]')!.click();
    await pump(harness.fixture);
    release({
      source_links: [
        SOURCE_LINKS.source_links[0],
        sourceLinkView({ project_id: 'proj_b', name: 'wsrc_g', slug: 'gh', linked: true, revision: 2 }),
      ],
    });
    await settle(harness.fixture);
    document.querySelector<HTMLElement>('[data-testid="admin-projects-link-source-save"]')!.click();
    await settle(harness.fixture);
    expect(stub.forRoute('/api/projects/proj_b/source-links/wsrc_g', 'PUT')).toHaveLength(0);
    expect(stub.forRoute('/api/projects/proj_b/source-links/wsrc_j', 'PUT')).toHaveLength(1);
  });

  it('shows loading, not the empty copy, while the link and runner reads are pending', async () => {
    const never = new Promise<never>(() => undefined);
    const { el } = await open(
      '/setup/projects/proj_b',
      [],
      {
        'GET /api/projects/{project}/source-links': () => never,
        'GET /api/projects/{project}/repository-links': () => never,
        'GET /api/runners': () => never,
      },
      true,
    );
    expect(text(el, 'admin-projects-served-by')).toContain('Loading…');
    expect(el.textContent).not.toContain('No work source is linked.');
    expect(el.textContent).not.toContain('No runner serves this project.');
    expect(el.textContent).not.toContain('No repository is linked');
  });

  it('keeps every row with an unlink in flight disabled, and shows the first failure after a second unlink starts', async () => {
    const retires = new Map<string, { resolve: () => void; reject: () => void }>();
    const links = {
      source_links: [
        ...SOURCE_LINKS.source_links,
        sourceLinkView({ project_id: 'proj_b', name: 'wsrc_g', slug: 'gh', linked: true, revision: 5 }),
      ],
    };
    const { harness, el } = await open('/setup/projects/proj_b', [], {
      'GET /api/projects/{project}/source-links': () => links,
      'POST /api/projects/{project}/source-links/{source}/retire': (_request, { source }) =>
        new Promise<ReturnType<typeof sourceLinkView> | StubHttpError<number, StubDetailBody>>((resolve) => {
          retires.set(source, {
            resolve: () => resolve(sourceLinkView({ name: source, linked: false })),
            reject: () => resolve(stubError(409, { detail: 'stale revision' })),
          });
        }),
    });
    await click(harness, el, 'admin-projects-tab-sources');
    const unlink = (name: string) => el.querySelector<HTMLButtonElement>(`[data-testid="admin-projects-sources-unlink-${name}"]`)!;

    el.querySelector<HTMLElement>('[data-testid="admin-projects-sources-unlink-jira"]')!.click();
    await pump(harness.fixture);
    expect(unlink('jira').disabled).toBe(true);
    expect(unlink('gh').disabled).toBe(false);
    el.querySelector<HTMLElement>('[data-testid="admin-projects-sources-unlink-gh"]')!.click();
    await pump(harness.fixture);
    expect(unlink('jira').disabled).toBe(true);
    expect(unlink('gh').disabled).toBe(true);

    retires.get('wsrc_j')!.reject();
    await pump(harness.fixture);
    expect(text(el, 'admin-projects-sources-error')).toContain('stale revision');
    expect(unlink('gh').disabled).toBe(true);
  });

  describe("a repository link's branch", () => {
    const CORE_LINK = repositoryLinkView({
      project_id: 'proj_b',
      repository_id: 'repo_c',
      slug: 'core',
      name: 'Core',
      linked: true,
      revision: 2,
      position: null,
      base_branch: null,
      effective_base_branch: 'main',
    });

    /** The links read follows each PATCH, so a saved branch renders on the refetch. */
    function linkRoutes(): Routes {
      let link: ReturnType<typeof repositoryLinkView> = CORE_LINK;
      return {
        'GET /api/projects/{project}/repository-links': () => ({ repository_links: [link] }),
        'PATCH /api/projects/{project}/repository-links/{repository}': (request) => {
          const branch = (request.body as { base_branch: string | null }).base_branch;
          link = {
            ...link,
            base_branch: branch,
            effective_base_branch: branch ?? 'main',
            revision: link.revision + 1,
          };
          return link;
        },
      };
    }

    async function openBranchDialog(harness: RouterTestingHarness, el: HTMLElement) {
      await click(harness, el, 'admin-projects-tab-repositories');
      await click(harness, el, 'admin-projects-repositories-edit-branch-core');
    }

    function type(value: string) {
      const input = document.querySelector<HTMLInputElement>('[data-testid="admin-projects-branch-input"]')!;
      input.value = value;
      input.dispatchEvent(new Event('input'));
    }

    it('shows the effective branch, marked inherited, and saves an override that renders on the refresh', async () => {
      const { harness, el } = await open('/setup/projects/proj_b', [], linkRoutes());
      await click(harness, el, 'admin-projects-tab-repositories');
      expect(text(el, 'admin-projects-repositories-branch-core')).toContain('main');
      expect(text(el, 'admin-projects-repositories-branch-core')).toContain('inherited');
      expect(text(el, 'admin-projects-repositories-card-core')).toContain('acme/core');

      await click(harness, el, 'admin-projects-repositories-edit-branch-core');
      expect(document.querySelector('[data-testid="admin-projects-branch-inherit"]')).toBeNull();
      type('rust-rewrite');
      await settle(harness.fixture);
      document.querySelector<HTMLElement>('[data-testid="admin-projects-branch-save"]')!.click();
      await settle(harness.fixture);

      const patch = stub.forRoute('/api/projects/proj_b/repository-links/repo_c', 'PATCH');
      expect(patch).toHaveLength(1);
      expect(patch[0].body).toEqual({ base_branch: 'rust-rewrite' });
      expect(patch[0].headers['if-match']).toBe('2');
      expect(document.querySelector('[data-testid="admin-projects-branch-dialog"]')).toBeNull();
      expect(text(el, 'admin-projects-repositories-branch-core')).toContain('rust-rewrite');
      expect(text(el, 'admin-projects-repositories-branch-core')).toContain('override');
    });

    it('clears an override with Inherit, so the row inherits the repository branch again', async () => {
      const { harness, el } = await open('/setup/projects/proj_b', [], linkRoutes());
      await openBranchDialog(harness, el);
      type('rust-rewrite');
      await settle(harness.fixture);
      document.querySelector<HTMLElement>('[data-testid="admin-projects-branch-save"]')!.click();
      await settle(harness.fixture);

      await click(harness, el, 'admin-projects-repositories-edit-branch-core');
      expect(document.querySelector<HTMLInputElement>('[data-testid="admin-projects-branch-input"]')!.value).toBe(
        'rust-rewrite',
      );
      document.querySelector<HTMLElement>('[data-testid="admin-projects-branch-inherit"]')!.click();
      await settle(harness.fixture);

      const patch = stub.forRoute('/api/projects/proj_b/repository-links/repo_c', 'PATCH');
      expect(patch.map((call) => call.body)).toEqual([{ base_branch: 'rust-rewrite' }, { base_branch: null }]);
      expect(patch[1].headers['if-match']).toBe('3');
      expect(text(el, 'admin-projects-repositories-branch-core')).toContain('main');
      expect(text(el, 'admin-projects-repositories-branch-core')).toContain('inherited');
    });

    it("shows the hub's refusal of a branch name in the dialog", async () => {
      const refusal = stubError(422, {
        detail: [{ loc: ['body', 'base_branch'], msg: 'is not a valid git branch name', type: 'value_error' }],
      });
      const { harness, el } = await open('/setup/projects/proj_b', [], {
        ...linkRoutes(),
        'PATCH /api/projects/{project}/repository-links/{repository}': () => refusal,
      });
      await openBranchDialog(harness, el);
      type('valid-branch');
      await settle(harness.fixture);
      document.querySelector<HTMLElement>('[data-testid="admin-projects-branch-save"]')!.click();
      await settle(harness.fixture);
      expect(document.querySelector('[data-testid="admin-projects-branch-dialog"]')?.textContent).toContain('not a valid git branch name');
      expect(document.activeElement).toBe(document.querySelector('[data-testid="admin-projects-branch-input"]'));
      expect(document.querySelector<HTMLInputElement>('[data-testid="admin-projects-branch-input"]')!.value).toBe('valid-branch');
    });

    it('allows explicit inheritance after a branch refusal', async () => {
      const { harness, el } = await open('/setup/projects/proj_b', [], {
        ...linkRoutes(),
        'GET /api/projects/{project}/repository-links': () => ({ repository_links: [{ ...CORE_LINK, base_branch: 'old' }] }),
        'PATCH /api/projects/{project}/repository-links/{repository}': (request) =>
          (request.body as { base_branch: string | null }).base_branch === null
            ? { ...CORE_LINK, revision: 3 }
            : stubError(422, { detail: [{ loc: ['body', 'base_branch'], msg: 'refused', type: 'value_error' }] }),
      });
      await openBranchDialog(harness, el);
      type('valid-branch');
      await settle(harness.fixture);
      document.querySelector<HTMLElement>('[data-testid="admin-projects-branch-save"]')!.click();
      await settle(harness.fixture);
      expect(document.querySelector('[data-testid="admin-projects-branch-dialog"]')?.textContent).toContain('refused');
      document.querySelector<HTMLElement>('[data-testid="admin-projects-branch-inherit"]')!.click();
      await settle(harness.fixture);
      const patch = stub.forRoute('/api/projects/proj_b/repository-links/repo_c', 'PATCH');
      expect(patch.map((call) => call.body)).toEqual([{ base_branch: 'valid-branch' }, { base_branch: null }]);
      expect(patch[1].headers['if-match']).toBe('2');
    });

    it('rejects an invalid branch locally and focuses it', async () => {
      const { harness, el } = await open('/setup/projects/proj_b', [], linkRoutes());
      await openBranchDialog(harness, el);
      type('bad..name');
      await settle(harness.fixture);
      document.querySelector<HTMLElement>('[data-testid="admin-projects-branch-save"]')!.click();
      await settle(harness.fixture);
      expect(stub.forRoute('/api/projects/proj_b/repository-links/repo_c', 'PATCH')).toHaveLength(0);
      expect(document.activeElement).toBe(document.querySelector('[data-testid="admin-projects-branch-input"]'));
    });

    it('retains the opening link revision and draft after refresh and conflict', async () => {
      const { harness, el } = await open('/setup/projects/proj_b', [], {
        ...linkRoutes(),
        'PATCH /api/projects/{project}/repository-links/{repository}': () => stubError(409, { detail: 'stale revision' }),
      });
      await openBranchDialog(harness, el);
      type('my-branch');
      const { hubProjectLinksKey } = await import('../../core/query-keys');
      TestBed.inject(QueryClient).setQueryData(hubProjectLinksKey('proj_b', 'repository'), [{ ...CORE_LINK, revision: 9 }]);
      await settle(harness.fixture);
      document.querySelector<HTMLElement>('[data-testid="admin-projects-branch-save"]')!.click();
      await settle(harness.fixture);
      const patch = stub.forRoute('/api/projects/proj_b/repository-links/repo_c', 'PATCH');
      expect(patch[0].headers['if-match']).toBe('2');
      expect(patch[0].body).toEqual({ base_branch: 'my-branch' });
      expect(document.querySelector<HTMLInputElement>('[data-testid="admin-projects-branch-input"]')!.value).toBe('my-branch');
      expect(document.querySelector('[data-testid="admin-projects-branch-dialog"]')?.textContent).toContain('stale revision');
    });

    it('saves the opening branch identity and revision after the route changes', async () => {
      const { harness, el, router } = await open('/setup/projects/proj_b', [], {
        ...linkRoutes(),
        'GET /api/projects/{project}': (_request, { project }) => project === 'proj_b' ? BLIZZARD : { ...BLIZZARD, project_id: 'proj_other', name: 'Other' },
      });
      await click(harness, el, 'admin-projects-tab-repositories');
      await click(harness, el, 'admin-projects-repositories-edit-branch-core');
      type('my-branch');
      await router.navigateByUrl('/setup/projects/proj_other');
      await settle(harness.fixture);
      expect(document.querySelector('[data-testid="admin-projects-branch-dialog"]')?.textContent).toContain('core in Blizzard');
      expect(document.querySelector<HTMLInputElement>('[data-testid="admin-projects-branch-input"]')!.value).toBe('my-branch');
      document.querySelector<HTMLElement>('[data-testid="admin-projects-branch-save"]')!.click();
      await settle(harness.fixture);
      const patch = stub.forRoute('/api/projects/proj_b/repository-links/repo_c', 'PATCH');
      expect(patch).toHaveLength(1);
      expect(patch[0].headers['if-match']).toBe('2');
      expect(patch[0].body).toEqual({ base_branch: 'my-branch' });
      expect(stub.forRoute('/api/projects/proj_other/repository-links/repo_c', 'PATCH')).toHaveLength(0);
    });

    it('shows a viewer without config:edit the branch but no edit control', async () => {
      const { harness, el } = await open('/setup/projects/proj_b', [], {
        ...linkRoutes(),
        'GET /api/me': () => OPERATOR_ME_RESPONSE,
      });
      await click(harness, el, 'admin-projects-tab-repositories');
      expect(text(el, 'admin-projects-repositories-branch-core')).toContain('inherited');
      expect(el.querySelector('[data-testid="admin-projects-repositories-edit-branch-core"]')).toBeNull();
    });
  });
});

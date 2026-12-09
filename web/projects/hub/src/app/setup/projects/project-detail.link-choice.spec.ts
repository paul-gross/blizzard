import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import {
  chunkCountsView,
  configChangesPage,
  OPERATOR_ME_RESPONSE,
  type RequestClientStub,
  settle,
  sourceLinkView,
  type StubDetailBody,
  type StubHttpError,
  stubError,
  stubHubClient,
  workSourceSummary,
} from 'fleet/testing';

import { ProjectLens } from '../../core/project-lens';
import type { Project } from '../../core/project.domain';
import { ProjectDetail } from './project-detail';

type Routes = Parameters<typeof stubHubClient>[0];

const BLIZZARD: Project = {
  project_id: 'proj_b',
  slug: 'blizzard',
  name: 'Blizzard',
  description: '',
  color: 'teal',
  revision: 3,
  created_at: '2026-10-01T00:00:00Z',
};
const tracker = (id: string, slug: string, provider: string) =>
  workSourceSummary({ work_source_id: id, slug, name: slug, provider, locator: 'acme', annotate: false, edit: true, revision: 1 });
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
    tracker('wsrc_j', 'jira', 'jira'),
    tracker('wsrc_g', 'gh', 'github'),
  ],
};
const SOURCE_LINKS = {
  source_links: [
    sourceLinkView({ project_id: 'proj_b', name: 'hub', slug: 'hub', linked: true, built_in: true, revision: null }),
    sourceLinkView({ project_id: 'proj_b', name: 'wsrc_j', slug: 'jira', linked: true, revision: 2 }),
  ],
};
const EDITOR = { ...OPERATOR_ME_RESPONSE, permissions: [...OPERATOR_ME_RESPONSE.permissions, 'config:edit' as const] };

/** Render what has arrived without waiting for the app to be stable, for a read held open on purpose. */
async function pump(fixture: { detectChanges: () => void }): Promise<void> {
  for (let i = 0; i < 8; i += 1) {
    fixture.detectChanges();
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
}

describe('ProjectDetail link choice', () => {
  let stub: RequestClientStub;
  afterEach(() => {
    stub?.restore();
    document.querySelectorAll('dialog').forEach((d) => d.remove());
  });

  async function open(url: string, overrides: Routes = {}, holding = false) {
    stub = stubHubClient({
      'GET /api/me': () => EDITOR,
      'GET /api/projects/{project}': () => BLIZZARD,
      'GET /api/projects/{project}/source-links': () => SOURCE_LINKS,
      'GET /api/projects/{project}/repository-links': () => ({ repository_links: [] }),
      'PUT /api/projects/{project}/source-links/{source}': (_request, { source }) => sourceLinkView({ name: source }),
      'GET /api/work-sources': () => SOURCES,
      'GET /api/repositories': () => ({ repositories: [] }),
      'GET /api/runners': () => ({ runners: [] }),
      'GET /api/config/changes': () => configChangesPage(),
      'GET /api/chunk-counts': () => chunkCountsView(),
      ...overrides,
    });
    TestBed.configureTestingModule({
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        provideRouter([{ path: 'setup/projects/:key', component: ProjectDetail }]),
        { provide: ProjectLens, useValue: { slug: signal(null), lensed: signal(false), link: (l: unknown) => l } },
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
    return { harness, el: harness.routeNativeElement as HTMLElement };
  }

  async function click(harness: RouterTestingHarness, el: HTMLElement, testid: string) {
    el.querySelector<HTMLElement>(`[data-testid="${testid}"]`)!.click();
    await settle(harness.fixture);
  }

  it('selects the first choice when the catalogue arrives after opening', async () => {
    let release!: (value: typeof SOURCES) => void;
    const delayed = new Promise<typeof SOURCES>((resolve) => { release = resolve; });
    const { harness, el } = await open('/setup/projects/proj_b', { 'GET /api/work-sources': () => delayed }, true);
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

  // With the links read held, the other row's catalogue offers only the built-in source, so nothing is left to link
  // the moment the links gate is lost.
  it.each([
    ['links', 'GET /api/projects/{project}/source-links', { 'GET /api/work-sources': () => ({ sources: [SOURCES.sources[0]] }) }],
    ['catalogue', 'GET /api/work-sources', {}],
  ] as const)('says nothing is left to link only once the %s read answers', async (_read, route, routes: Routes) => {
    let fail!: () => void;
    const failed = new Promise<StubHttpError<number, StubDetailBody>>((resolve) => { fail = () => resolve(stubError(500, { detail: 'down' })); });
    const { harness, el } = await open('/setup/projects/proj_b', { ...routes, [route]: () => failed }, true);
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
    const { harness, el } = await open('/setup/projects/proj_b', { 'GET /api/projects/{project}/source-links': () => delayed }, true);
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

  it('replaces the chosen record once a refetch shows it linked', async () => {
    let links = { source_links: [SOURCE_LINKS.source_links[0]] };
    const { harness, el } = await open('/setup/projects/proj_b', { 'GET /api/projects/{project}/source-links': () => links });
    await click(harness, el, 'admin-projects-tab-sources');
    await click(harness, el, 'admin-projects-sources-link');
    expect(document.querySelector('[data-testid="admin-projects-link-source-choice"]')!.textContent).toContain('gh');
    links = {
      source_links: [
        SOURCE_LINKS.source_links[0],
        sourceLinkView({ project_id: 'proj_b', name: 'wsrc_g', slug: 'gh', linked: true, revision: 2 }),
      ],
    };
    await TestBed.inject(QueryClient).invalidateQueries();
    await settle(harness.fixture);
    const save = document.querySelector<HTMLButtonElement>('[data-testid="admin-projects-link-source-save"]')!;
    expect(save.disabled).toBe(false);
    save.click();
    await settle(harness.fixture);
    expect(stub.forRoute('/api/projects/proj_b/source-links/wsrc_g', 'PUT')).toHaveLength(0);
    expect(stub.forRoute('/api/projects/proj_b/source-links/wsrc_j', 'PUT')).toHaveLength(1);
  });
});

import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { Router, RouterOutlet, provideRouter } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import {
  OPERATOR_ME_RESPONSE,
  type RequestClientStub,
  gardenFindingDetailView,
  gardenProjectView,
  gardenProposalView,
  runDeltaView,
  settle,
  stubHubClient,
} from 'fleet/testing';

import { ProjectLens, provideProjectLens } from '../core/project-lens';
import { gardenPathOf } from './garden-lens.guard';
import { GARDENING_ROUTES } from './gardening.routes';

@Component({
  selector: 'app-test-garden-lens-host',
  imports: [RouterOutlet],
  template: '<router-outlet />',
})
class TestGardenLensHost {}

function project(slug: string, name: string) {
  return gardenProjectView({ project_id: `proj_${slug}`, slug, name });
}

const SOLO = [project('solo', 'Solo')];
const SEVERAL = [project('blizzard', 'Blizzard'), project('winter', 'Winter')];

/**
 * The gardening routes on All (`gardening.routes.ts`, `garden-lens.guard.ts`), through the real router mounted as the
 * app mounts it — at the root and under `p/:projectSlug`: a bare `/gardening` opens Proposals, a run, finding or
 * proposal opens in place, and a named record's slug is qualified by the one project there is and never matched across
 * several.
 */
describe('the gardening guards on All', () => {
  let stub: RequestClientStub;

  async function boot(
    projects: readonly ReturnType<typeof project>[],
    records: Parameters<typeof stubHubClient>[0] = {},
  ) {
    stub = stubHubClient({
      'GET /api/projects': () => ({ projects: [...projects] }),
      'GET /api/me': () => OPERATOR_ME_RESPONSE,
      'GET /api/garden-proposals': () => ({ proposals: [], next_cursor: null }),
      'GET /api/projects/{project}/garden-proposals': () => ({ proposals: [], next_cursor: null }),
      'GET /api/findings': () => ({ findings: [], next_cursor: null }),
      'GET /api/findings/classes': () => [],
      'GET /api/projects/{project}/findings/classes': () => [],
      'GET /api/graphs': () => [],
      'GET /api/flags': () => ({ flags: {}, overridden: [] }),
      'GET /api/projects/{project}/scopes': () => [],
      'GET /api/projects/{project}/cadences': () => [],
      'GET /api/projects/{project}/routines': () => [],
      'GET /api/projects/{project}/runs': () => [],
      'GET /api/runs/{chunk_id}': () => runDeltaView({ chunk_id: 'ch_1' }),
      'GET /api/findings/{finding_id}': () => gardenFindingDetailView({ finding_id: 'fnd_1' }),
      'GET /api/garden-proposals/{proposal_id}': () => gardenProposalView({ proposal_id: 'gprop_1' }),
      'GET /api/projects/{project}/findings': () => ({ findings: [], next_cursor: null }),
      'GET /api/runners': () => ({ runners: [] }),
      'GET /api/scopes': () => [],
      'GET /api/cadences': () => [],
      'GET /api/routines': () => [],
      'GET /api/runs': () => [],
      ...records,
    });
    TestBed.configureTestingModule({
      imports: [TestGardenLensHost],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        provideRouter([
          { path: 'gardening', children: GARDENING_ROUTES },
          { path: 'p/:projectSlug', children: [{ path: 'gardening', children: GARDENING_ROUTES }] },
        ]),
        provideProjectLens(),
      ],
    });
    const fixture = TestBed.createComponent(TestGardenLensHost);
    const lens = TestBed.inject(ProjectLens);
    lens.settle(true);
    return { fixture, lens, router: TestBed.inject(Router) };
  }

  afterEach(() => stub?.restore());

  it('opens a bare /gardening on All at Proposals, on a tenant of several projects', async () => {
    const { fixture, router } = await boot(SEVERAL);

    await router.navigateByUrl('/gardening');
    await settle(fixture, 8);

    expect(router.url).toBe('/gardening/proposals');
  });

  it('keeps a one-project tenant on All', async () => {
    const { fixture, router } = await boot(SOLO);

    await router.navigateByUrl('/gardening');
    await settle(fixture, 8);

    expect(router.url).toBe('/gardening/proposals');
  });

  it('opens a bare tab on All as it is, with no notice', async () => {
    const { fixture, router, lens } = await boot(SEVERAL);

    await router.navigateByUrl('/gardening/findings');
    await settle(fixture, 8);

    expect(router.url).toBe('/gardening/findings');
    expect(lens.notice()).toBeNull();
    expect((fixture.nativeElement as HTMLElement).querySelector('[data-testid="gardening-subnav"]')).toBeTruthy();
  });

  it('opens a run, a finding and a proposal in place on All, reading no owner to decide', async () => {
    const { fixture, router, lens } = await boot(SEVERAL, {
      'GET /api/garden-proposals': () => ({ proposals: [gardenProposalView({ proposal_id: 'gprop_1' })], next_cursor: null }),
    });

    for (const url of ['/gardening/runs/ch_1', '/gardening/findings/fnd_1', '/gardening/proposals/gprop_1']) {
      await router.navigateByUrl(url);
      await settle(fixture, 8);
      expect(router.url).toBe(url);
    }
    expect(lens.notice()).toBeNull();
  });

  it('qualifies the only project\'s unqualified named-record link, keeping its query', async () => {
    const { fixture, router } = await boot(SOLO);

    await router.navigateByUrl('/gardening/scopes/hub-api?x=1');
    await settle(fixture, 8);

    expect(router.url).toBe('/gardening/scopes/solo/hub-api?x=1');
  });

  it('keeps the query and fragment when a several-project tenant\'s unqualified link falls back to its tab', async () => {
    const { fixture, router } = await boot(SEVERAL);

    await router.navigateByUrl('/gardening/scopes/hub-api?x=1#top');
    await settle(fixture, 8);

    expect(router.url).toBe('/gardening/scopes?x=1#top');
  });

  it('opens a project-qualified record link as it is', async () => {
    const { fixture, router, lens } = await boot(SEVERAL);

    await router.navigateByUrl('/gardening/routines/winter/nightly');
    await settle(fixture, 8);

    expect(router.url).toBe('/gardening/routines/winter/nightly');
    expect(lens.notice()).toBeNull();
  });

  for (const [tab, noun] of [
    ['scopes', 'scope'],
    ['routines', 'routine'],
    ['cadences', 'cadence'],
  ] as const) {
    it(`never matches a ${noun}'s name across projects: its tab opens unselected with a notice`, async () => {
      const { fixture, router, lens } = await boot(SEVERAL);

      await router.navigateByUrl(`/gardening/${tab}/nightly`);
      await settle(fixture, 8);

      expect(router.url).toBe(`/gardening/${tab}`);
      expect(lens.notice()).toContain('“nightly”');
      const lookups = stub.requests.filter((request) => request.path.includes('/nightly'));
      expect(lookups).toEqual([]);
    });
  }

  it('opens a lensed bare gardening path on Proposals', async () => {
    const { fixture, router } = await boot(SEVERAL);

    await router.navigateByUrl('/p/winter/gardening');
    await settle(fixture, 8);

    expect(router.url).toBe('/p/winter/gardening/proposals');
  });

  it('leaves a lensed slug link alone', async () => {
    const { fixture, router } = await boot(SEVERAL);

    await router.navigateByUrl('/p/winter/gardening/scopes/web');
    await settle(fixture, 8);

    expect(router.url).toBe('/p/winter/gardening/scopes/web');
  });
});

describe('gardenPathOf', () => {
  it('reads the tab and the record of a gardening URL, lensed or not', () => {
    expect(gardenPathOf('/gardening')).toEqual({ tab: null, record: null });
    expect(gardenPathOf('/gardening/runs?since=x')).toEqual({ tab: 'runs', record: null });
    expect(gardenPathOf('/p/blizzard/gardening/scopes/hub%20api#top')).toEqual({ tab: 'scopes', record: 'hub api' });
  });
});

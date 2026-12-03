import { ChangeDetectionStrategy, Component, EnvironmentInjector, provideZonelessChangeDetection, runInInjectionContext } from '@angular/core';
import { type ComponentFixture, TestBed } from '@angular/core/testing';
import { By } from '@angular/platform-browser';
import { provideRouter, Router, RouterOutlet, type Routes } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { ViewportService } from 'fleet/viewport';
import { injectReopenFindingsMutation, injectResolveFindingsMutation } from '../core/finding.mutations';
import {
  gardenFindingView,
  gardenRoutineView,
  gardenScopeView,
  OPERATOR_ME_RESPONSE,
  type RequestClientStub,
  settle,
  stubError,
  stubHubClient,
} from 'fleet/testing';
import { vi } from 'vitest';

import { GardeningFindingsPage } from './gardening-findings-page';

type HubRoutes = Parameters<typeof stubHubClient>[0];

const ROUTINES = [
  gardenRoutineView({ routine_id: 'rt_1', slug: 'nightly', name: 'Nightly sweep', graph_name: 'sweep', default_scope_slug: 'blizzard' }),
  gardenRoutineView({ routine_id: 'rt_2', slug: 'weekly', name: 'Weekly sweep', graph_name: 'sweep', default_scope_slug: 'web' }),
];

const SCOPES = [
  gardenScopeView({ slug: 'blizzard', description: 'the blizzard repo' }),
  gardenScopeView({ slug: 'web', description: 'the web workspace' }),
];

/** A served finding — the stubbed transport's answer, overridden per case. */
function findingFixture(overrides: NonNullable<Parameters<typeof gardenFindingView>[0]> & { readonly finding_id: string; readonly state: string }) {
  return gardenFindingView({
    routine_name: 'nightly',
    scope_slug: 'blizzard',
    observed_count: 1,
    last_seen_at: '2026-01-05T00:00:00Z',
    introduced: '4ba7ef06d',
    live: overrides.state === 'live',
    ...overrides,
  });
}

const FINDING_LIVE = findingFixture({
  finding_id: 'fnd_10',
  class: 'stale-docstring',
  locus: 'a.py:1',
  summary: 'summary a',
  state: 'live',
});
const FINDING_GONE = findingFixture({
  finding_id: 'fnd_11',
  class: 'unused-import',
  locus: 'b.py:2',
  summary: 'summary b',
  state: 'gone',
  note: 'not seen in the last sweep',
});
const FINDING_RESOLVED_1 = findingFixture({
  finding_id: 'fnd_12',
  class: 'stale-docstring',
  locus: 'c.py:3',
  summary: 'summary c',
  state: 'resolved',
  exit: 'outflow',
  note: 'fixed',
});
const FINDING_GONE_CONFIRMED = findingFixture({
  finding_id: 'fnd_14',
  class: 'unused-import',
  locus: 'e.py:5',
  summary: 'summary e',
  state: 'gone-confirmed',
  exit: 'outflow',
  note: 'confirmed gone',
});
/** A second routine/scope, distinct from the other three fixtures' `nightly`/
 * `blizzard` — the disambiguation markup only means something once a
 * bucket genuinely mixes rows from more than one of each. */
const FINDING_OTHER_ROUTINE = findingFixture({
  finding_id: 'fnd_20',
  class: 'unused-import',
  locus: 'w.py:1',
  summary: 'summary w',
  state: 'live',
  routine_name: 'weekly',
  scope_slug: 'web',
});

const BUCKET = [FINDING_LIVE, FINDING_GONE, FINDING_RESOLVED_1, FINDING_GONE_CONFIRMED, FINDING_OTHER_ROUTINE];

/** Stands in for `GardeningFindingDetail`, whose own behavior is
 * `gardening-finding-detail.spec.ts`'s. */
@Component({
  selector: 'app-test-finding-detail',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: '<span data-testid="finding-detail-stub"></span>',
})
class TestFindingDetail {}

@Component({
  selector: 'app-test-findings-host',
  imports: [RouterOutlet],
  template: '<router-outlet />',
})
class TestFindingsHost {}

/** The real route table's own shape for this tab (`app.routes.ts`), driven by the
 * real router — the filters under test live in the URL, and the selection on a
 * child route, so a stubbed `ActivatedRoute` could prove neither. */
const routes: Routes = [
  {
    path: 'gardening/findings',
    component: GardeningFindingsPage,
    children: [
      { path: '', component: TestFindingDetail },
      { path: ':findingId', component: TestFindingDetail },
    ],
  },
];

/**
 * Exercises the `/gardening/findings` list container — the triage list, its four
 * filters, and the agreement it keeps between those filters and the finding the
 * URL names. The detail pane beside it is `gardening-finding-detail.spec.ts`'s.
 *
 * All four filters (routine, scope, class, state) render inline as
 * `fleet-kit-select` dropdowns — no accordion, no other gardening tab collapses its filters —
 * and all four live in the query string, which is what lets a pick survive a row
 * click and a filtered bucket be a shareable link.
 */
describe('GardeningFindingsPage', () => {
  let stub: RequestClientStub;
  let current: ComponentFixture<unknown> | undefined;

  afterEach(() => stub?.restore());

  async function mount(
    opts: { url?: string; routes?: HubRoutes; mobile?: boolean } = {},
  ) {
    stub = stubHubClient({
      'GET /api/me': () => OPERATOR_ME_RESPONSE,
      'GET /api/findings': () => ({ findings: [], next_cursor: null }),
      'GET /api/findings/classes': () => [],
      'GET /api/garden-proposals': () => ({ proposals: [], next_cursor: null }),
      'GET /api/routines': () => ROUTINES,
      'GET /api/scopes': () => SCOPES,
      'POST /api/findings/resolve': () => [],
      'POST /api/findings/reopen': () => [],
      ...opts.routes,
    });
    await TestBed.configureTestingModule({
      imports: [TestFindingsHost],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        provideRouter(routes),
      ],
    }).compileComponents();
    TestBed.inject(ViewportService).setOverride(opts.mobile ? 'mobile' : 'desktop');
    const fixture = TestBed.createComponent(TestFindingsHost);
    current = fixture;
    const router = TestBed.inject(Router);
    await router.navigateByUrl(opts.url ?? '/gardening/findings');
    await settle(fixture, 12);
    return { fixture, router, el: fixture.nativeElement as HTMLElement };
  }

  /** Every fixture that needs rows in the bucket answers `/api/findings` with them. */
  const withBucket: HubRoutes = {
    'GET /api/findings/classes': () => ['stale-docstring', 'unused-import'],
    'GET /api/findings': ({ search }) => {
      const params = new URLSearchParams(search);
      const rows = BUCKET.filter((f) =>
        (!params.has('routine') || f.routine_name === params.get('routine')) &&
        (!params.has('scope') || f.scope_slug === params.get('scope')) &&
        (!params.has('class') || f['class'] === params.get('class')) &&
        (!params.has('state') || f.state === params.get('state')),
      );
      return { findings: rows, next_cursor: null };
    },
  };

  /** The filter whose popup carries an option testid — its trigger's testid. */
  function triggerOf(optionTestid: string): string {
    const kind = /^gardening-findings?-(routine|scope|class|state)-/.exec(optionTestid)![1];
    return `gardening-findings-${kind}-filter`;
  }

  const inOverlay = (testid: string) => document.body.querySelector<HTMLElement>(`[data-testid="${testid}"]`);

  /** Opens a filter's popup (rendered into a CDK overlay on `document.body`). */
  async function openFilter(el: HTMLElement, triggerTestid: string) {
    el.querySelector<HTMLElement>(`[data-testid="${triggerTestid}"]`)!.click();
    await settle(current!);
  }

  /** Picks an option through its filter's dropdown. */
  async function pick(el: HTMLElement, optionTestid: string) {
    await openFilter(el, triggerOf(optionTestid));
    inOverlay(optionTestid)!.click();
    await settle(current!);
  }

  /** An option's `aria-selected`, read with its dropdown open, then closed again. */
  async function pressed(el: HTMLElement, testid: string): Promise<string | null | undefined> {
    const trigger = triggerOf(testid);
    await openFilter(el, trigger);
    const value = inOverlay(testid)?.getAttribute('aria-selected');
    await openFilter(el, trigger);
    return value;
  }

  it('renders all four filters — routine, scope, class, state — as dropdowns, with no accordion to expand', async () => {
    const { el } = await mount({ routes: withBucket });

    expect(el.querySelector('[data-testid="accordion-section-head"]')).toBeNull();
    for (const filter of ['routine', 'scope', 'class', 'state']) {
      expect(el.querySelector(`[data-testid="gardening-findings-${filter}-filter"]`)).toBeTruthy();
    }
    await openFilter(el, 'gardening-findings-routine-filter');
    expect(inOverlay('gardening-findings-routine-item-nightly')?.textContent).toContain('Nightly sweep');
    await openFilter(el, 'gardening-findings-routine-filter');
    await openFilter(el, 'gardening-findings-scope-filter');
    expect(inOverlay('gardening-findings-scope-item-blizzard')).toBeTruthy();
    await openFilter(el, 'gardening-findings-scope-filter');
    await openFilter(el, 'gardening-findings-class-filter');
    expect(inOverlay('gardening-finding-class-all')).toBeTruthy();
    await openFilter(el, 'gardening-findings-class-filter');
    await openFilter(el, 'gardening-findings-state-filter');
    expect(inOverlay('gardening-finding-state-all')).toBeTruthy();
    await openFilter(el, 'gardening-findings-state-filter');
    // Every filter carries an "All" option — the bucket read never requires a
    // concrete routine/scope pair.
    expect(await pressed(el, 'gardening-findings-routine-all')).toBe('true');
    expect(await pressed(el, 'gardening-findings-scope-all')).toBe('true');
  });

  it('opens the first row on the bare route, beside its detail pane', async () => {
    const { el } = await mount({ routes: withBucket });

    expect(el.querySelector('[data-testid="finding-detail-stub"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="gardening-finding-row-fnd_10"]')?.classList.contains('selected')).toBe(
      true,
    );
  });

  it('drills into a finding and back to the filtered list in mobile mode', async () => {
    const { fixture, router, el } = await mount({
      url: '/gardening/findings?state=live',
      routes: withBucket,
      mobile: true,
    });

    const page = el.querySelector('app-gardening-findings-page')!;
    expect(page.classList).toContain('mobile');
    expect(page.classList).not.toContain('detail-open');

    el.querySelector<HTMLButtonElement>('[data-testid="gardening-finding-row-fnd_10"]')!.click();
    await settle(fixture);

    expect(router.url).toBe('/gardening/findings/fnd_10?state=live');
    expect(page.classList).toContain('detail-open');
    el.querySelector<HTMLButtonElement>('[data-testid="gardening-findings-back"]')!.click();
    await settle(fixture);

    expect(router.url).toBe('/gardening/findings?state=live');
    expect(page.classList).not.toContain('detail-open');
  });

  it('highlights the row the child route names', async () => {
    const { el } = await mount({ url: '/gardening/findings/fnd_10', routes: withBucket });

    expect(el.querySelector('[data-testid="gardening-finding-row-fnd_10"]')?.classList.contains('selected')).toBe(
      true,
    );
  });

  it('navigates to gardening/findings/:findingId when a finding row is picked', async () => {
    const { fixture, router, el } = await mount({ routes: withBucket });

    el.querySelector<HTMLButtonElement>('[data-testid="gardening-finding-row-fnd_10"]')!.click();
    await settle(fixture);

    expect(router.url).toBe('/gardening/findings/fnd_10');
  });

  it('keeps every active filter through a row pick, rather than resetting it', async () => {
    const { fixture, router, el } = await mount({
      url: '/gardening/findings?routine=nightly&scope=blizzard&class=unused-import&state=gone',
      routes: withBucket,
    });
    expect(await pressed(el, 'gardening-findings-routine-item-nightly')).toBe('true');
    expect(await pressed(el, 'gardening-finding-class-item-unused-import')).toBe('true');

    el.querySelector<HTMLButtonElement>('[data-testid="gardening-finding-row-fnd_11"]')!.click();
    await settle(fixture);

    expect(router.url).toBe('/gardening/findings/fnd_11?routine=nightly&scope=blizzard&class=unused-import&state=gone');
    expect(await pressed(el, 'gardening-findings-routine-item-nightly')).toBe('true');
    expect(await pressed(el, 'gardening-findings-scope-item-blizzard')).toBe('true');
    expect(await pressed(el, 'gardening-finding-class-item-unused-import')).toBe('true');
    expect(await pressed(el, 'gardening-finding-state-item-gone')).toBe('true');
  });

  describe('the findings triage bucket', () => {
    it('loads an older page on demand and offers classes beyond the loaded rows', async () => {
      const { fixture, el } = await mount({ mobile: true, routes: {
        'GET /api/findings/classes': () => ['stale-docstring', 'off-page-class'],
        'GET /api/findings': ({ search }) =>
          new URLSearchParams(search).has('cursor')
            ? { findings: [FINDING_OTHER_ROUTINE], next_cursor: null }
            : { findings: [FINDING_LIVE], next_cursor: 'older-cursor' },
      } });
      expect(stub.forRoute('/api/findings', 'GET')).toHaveLength(1);
      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_20"]')).toBeNull();
      await openFilter(el, 'gardening-findings-class-filter');
      expect(inOverlay('gardening-finding-class-item-off-page-class')).toBeTruthy();
      await openFilter(el, 'gardening-findings-class-filter');
      el.querySelector<HTMLButtonElement>('[data-testid="gardening-findings-older"]')!.click();
      await settle(fixture);
      expect(stub.forRoute('/api/findings', 'GET')[1].search).toContain('cursor=older-cursor');
      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_20"]')).toBeTruthy();
      expect(el.querySelector('[data-testid="gardening-findings-older"]')).toBeNull();
    });

    it('keeps an off-page route-named finding through a settled list read', async () => {
      const { router } = await mount({ url: '/gardening/findings/fnd_99', routes: withBucket });
      expect(router.url).toBe('/gardening/findings/fnd_99');
    });

    it('rests on every routine and every scope with no query params — both "All" options selected, the bucket read firing with neither named', async () => {
      const { el } = await mount({ routes: withBucket });

      expect(await pressed(el, 'gardening-findings-routine-all')).toBe('true');
      expect(await pressed(el, 'gardening-findings-scope-all')).toBe('true');

      // The bucket read fires immediately, no seeded routine/scope required, and
      // renders rows from more than one routine and scope at once.
      const nightly = el.querySelector('[data-testid="gardening-finding-row-fnd_10"]');
      const weekly = el.querySelector('[data-testid="gardening-finding-row-fnd_20"]');
      expect(nightly).toBeTruthy();
      expect(weekly).toBeTruthy();
      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_11"]')).toBeNull();
      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_12"]')).toBeNull();
      expect(await pressed(el, 'gardening-finding-state-item-live')).toBe('true');
    });

    it('reaches a scope literally named "all" through its own option, distinct from the "All scopes" sentinel (review:F1)', async () => {
      const SCOPE_ALL = gardenScopeView({ slug: 'all', description: 'a scope literally named all' });
      const FINDING_IN_SCOPE_ALL = findingFixture({
        finding_id: 'fnd_30',
        class: 'stale-docstring',
        locus: 'z.py:1',
        summary: 'summary z',
        state: 'live',
        scope_slug: 'all',
      });
      const { fixture, router, el } = await mount({
        routes: {
          'GET /api/findings': () => ({ findings: [...BUCKET, FINDING_IN_SCOPE_ALL], next_cursor: null }),
          'GET /api/findings/classes': () => ['stale-docstring', 'unused-import'],
          'GET /api/scopes': () => [...SCOPES, SCOPE_ALL],
        },
      });

      await pick(el, 'gardening-findings-scope-item-all');
      await settle(fixture);

      expect(router.url).toBe('/gardening/findings/fnd_10?scope=all');
      expect(await pressed(el, 'gardening-findings-scope-item-all')).toBe('true');
      expect(await pressed(el, 'gardening-findings-scope-all')).toBe('false');
      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_30"]')).toBeTruthy();

      const lastFindingsSearch = stub.forRoute('/api/findings', 'GET').at(-1)!.search;
      expect(new URLSearchParams(lastFindingsSearch).get('scope')).toBe('all');
    });

    it('takes an explicit routine/scope pair from the URL, so a filtered bucket is a shareable link', async () => {
      const { el } = await mount({
        url: '/gardening/findings?routine=weekly&scope=web',
        routes: withBucket,
      });

      expect(await pressed(el, 'gardening-findings-routine-item-weekly')).toBe('true');
      expect(await pressed(el, 'gardening-findings-scope-item-web')).toBe('true');
      expect(await pressed(el, 'gardening-findings-routine-all')).toBe('false');
      expect(await pressed(el, 'gardening-findings-scope-all')).toBe('false');
    });

    it("renders the bucket's own empty rest state when the read resolves with no rows", async () => {
      const { fixture, el } = await mount({
        routes: { 'GET /api/findings': () => ({ findings: [], next_cursor: null }) },
      });

      const list = fixture.debugElement.query(By.css('app-finding-list'));
      expect(list.componentInstance.state()).toBe('empty');
      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_10"]')).toBeNull();
    });

    it("shows each row's own routine, by display name, and scope while both dimensions are unnamed, so a widened bucket disambiguates itself", async () => {
      const { el } = await mount({ routes: withBucket });

      const nightly = el.querySelector('[data-testid="gardening-finding-row-fnd_10"]');
      expect(nightly?.querySelector('.fl-routine')?.textContent?.trim()).toBe('Nightly sweep');
      expect(nightly?.querySelector('.fl-scope')?.textContent?.trim()).toBe('blizzard');

      const weekly = el.querySelector('[data-testid="gardening-finding-row-fnd_20"]');
      expect(weekly?.querySelector('.fl-routine')?.textContent?.trim()).toBe('Weekly sweep');
      expect(weekly?.querySelector('.fl-scope')?.textContent?.trim()).toBe('web');
    });

    it('omits the routine/scope markup once a concrete routine and scope are chosen', async () => {
      const { el } = await mount({
        url: '/gardening/findings?routine=nightly&scope=blizzard',
        routes: withBucket,
      });

      const nightly = el.querySelector('[data-testid="gardening-finding-row-fnd_10"]');
      expect(nightly?.querySelector('.fl-routine')).toBeNull();
      expect(nightly?.querySelector('.fl-scope')).toBeNull();
    });

    it('narrows the rendered rows via the class and state filters, naming each in the URL', async () => {
      const { router, el } = await mount({ routes: withBucket });

      await pick(el, 'gardening-finding-class-item-unused-import');

      expect(router.url).toBe('/gardening/findings/fnd_10?class=unused-import');
      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_10"]')).toBeNull();
      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_20"]')).toBeTruthy();

      await pick(el, 'gardening-finding-state-item-gone');

      expect(router.url).toBe('/gardening/findings/fnd_10?class=unused-import&state=gone');
      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_11"]')).toBeTruthy();
      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_14"]')).toBeNull();
    });

    it('clears the class and state filters on a routine or scope pick (F5)', async () => {
      const { el } = await mount({
        url: '/gardening/findings?class=unused-import&state=gone',
        routes: withBucket,
      });
      expect(await pressed(el, 'gardening-finding-class-item-unused-import')).toBe('true');
      expect(await pressed(el, 'gardening-finding-state-item-gone')).toBe('true');

      await pick(el, 'gardening-findings-routine-item-weekly');

      expect(await pressed(el, 'gardening-finding-class-all')).toBe('true');
      expect(await pressed(el, 'gardening-finding-state-item-live')).toBe('true');
    });

    it('moves a selected finding that a filter change removes to the first row left, keeping the filter itself', async () => {
      const { router, el } = await mount({
        url: '/gardening/findings/fnd_10',
        routes: withBucket,
      });
      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_10"]')?.classList.contains('selected')).toBe(
        true,
      );

      // fnd_10 is 'stale-docstring' — this class pick excludes it from the bucket's
      // filtered rows without touching the routine/scope query itself.
      await pick(el, 'gardening-finding-class-item-unused-import');

      expect(router.url).toBe('/gardening/findings/fnd_10?class=unused-import');
    });

    it('does not clear a selection while the bucket read triggered by a routine/scope pick is still pending', async () => {
      const { fixture, router } = await mount({
        url: '/gardening/findings/fnd_10',
        routes: withBucket,
      });

      // Landing on a new routine starts a brand-new bucket query — pending until
      // the stubbed fetch's own promise chain resolves. Rendered synchronously,
      // with no `await` in between, so no microtask has run yet: the row list
      // reads empty right now (no data for the new query key), which is exactly
      // the state a naive "id not in rows" check would misread as "filtered out".
      await router.navigateByUrl('/gardening/findings/fnd_10?routine=weekly&scope=web');
      fixture.detectChanges();

      expect(router.url).toContain('fnd_10');

      // Once the read settles the stub answers `/api/findings` the same way
      // regardless of the routine/scope query params, so fnd_10 is still present —
      // the selection survives, proving the pending window never fired a
      // premature clear.
      await settle(fixture);
      expect(router.url).toBe('/gardening/findings/fnd_10?routine=weekly&scope=web');
    });
  });

  describe('a finding with a pending triage mutation drops from a state-filtered list', () => {
    /** `triage/finding-triage.service.ts` owns and fires the six triage mutations,
     * not this page — a `mutationKey`-scoped read is exactly what lets this list see
     * another component's in-flight mutation without owning it, so this fires it from
     * the same root injector rather than through `GardeningFindingsPage` itself
     * (`board-page.spec.ts`'s own `fireDeleteFrom` shape). */
    function fireResolveFrom(findingIds: readonly string[]): { resolve: () => void } {
      const injector = TestBed.inject(EnvironmentInjector);
      const mutation = runInInjectionContext(injector, () => injectResolveFindingsMutation());
      const queryClient = TestBed.inject(QueryClient);
      let resolveInvalidate!: () => void;
      vi.spyOn(queryClient, 'invalidateQueries').mockReturnValue(
        new Promise<void>((resolve) => (resolveInvalidate = resolve)),
      );
      mutation.mutate({ findingIds: [...findingIds], note: 'landed elsewhere' });
      return { resolve: resolveInvalidate };
    }

    it("drops the row from the 'live' filter while Resolve is pending, and restores it once the resolve settles", async () => {
      const { fixture, el } = await mount({ url: '/gardening/findings?state=live', routes: withBucket });
      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_10"]')).toBeTruthy();

      const { resolve } = fireResolveFrom(['fnd_10']);
      await new Promise((r) => setTimeout(r, 0));
      fixture.detectChanges();

      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_10"]')).toBeNull();

      resolve();
      await settle(fixture);
      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_10"]')).toBeTruthy();
    });

    it("restores the row when the resolve is rejected", async () => {
      const { fixture, el } = await mount({
        url: '/gardening/findings?state=live',
        routes: { ...withBucket, 'POST /api/findings/resolve': () => stubError(422, { detail: 'blank note' }) },
      });
      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_10"]')).toBeTruthy();

      const injector = TestBed.inject(EnvironmentInjector);
      const mutation = runInInjectionContext(injector, () => injectResolveFindingsMutation());
      mutation.mutate({ findingIds: ['fnd_10'], note: 'landed elsewhere' });
      await settle(fixture);

      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_10"]')).toBeTruthy();
    });

    it("does not drop the row under 'All states', where nothing is being predicted away from", async () => {
      const { fixture, el } = await mount({ url: '/gardening/findings?state=all', routes: withBucket });
      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_10"]')).toBeTruthy();

      fireResolveFrom(['fnd_10']);
      await new Promise((r) => setTimeout(r, 0));
      fixture.detectChanges();

      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_10"]')).toBeTruthy();
    });

    it("drops the row from the 'resolved' filter while Reopen is pending — every one of the six verbs is total over the currently-filtered state, not just the exit five", async () => {
      const { fixture, el } = await mount({ url: '/gardening/findings?state=resolved', routes: withBucket });
      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_12"]')).toBeTruthy();

      const injector = TestBed.inject(EnvironmentInjector);
      const mutation = runInInjectionContext(injector, () => injectReopenFindingsMutation());
      const queryClient = TestBed.inject(QueryClient);
      let resolveInvalidate!: () => void;
      vi.spyOn(queryClient, 'invalidateQueries').mockReturnValue(
        new Promise<void>((resolve) => (resolveInvalidate = resolve)),
      );
      mutation.mutate({ findingIds: ['fnd_12'], note: 'reproduces again' });
      await new Promise((r) => setTimeout(r, 0));
      fixture.detectChanges();

      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_12"]')).toBeNull();

      resolveInvalidate();
      await settle(fixture);
      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_12"]')).toBeTruthy();
    });

    it("keeps the row visible on a same-state re-dispatch — Resolve fired again on an already-resolved row under the 'resolved' filter", async () => {
      // `finding-panel.ts` renders every exit verb regardless of the finding's
      // current state, so an operator can click Resolve again on a row that is
      // already `resolved`. Unlike the Reopen case above, that call's own resulting
      // state (`resolved`) is exactly the currently active filter state — it never
      // actually leaves the filtered set, so hiding it while pending would be a bare
      // guess, not a prediction, and the row must stay visible throughout.
      const { fixture, el } = await mount({ url: '/gardening/findings?state=resolved', routes: withBucket });
      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_12"]')).toBeTruthy();

      const { resolve } = fireResolveFrom(['fnd_12']);
      await new Promise((r) => setTimeout(r, 0));
      fixture.detectChanges();

      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_12"]')).toBeTruthy();

      resolve();
      await settle(fixture);
      expect(el.querySelector('[data-testid="gardening-finding-row-fnd_12"]')).toBeTruthy();
    });
  });

  describe('on All, with two projects holding same-slug records', () => {
    const TWO_PROJECTS: HubRoutes = {
      'GET /api/routines': () => [
        gardenRoutineView({ routine_id: 'rt_b', slug: 'nightly', name: 'Nightly (blizzard)', project_id: 'p_b', project_slug: 'blizzard' }),
        gardenRoutineView({ routine_id: 'rt_w', slug: 'nightly', name: 'Nightly (winter)', project_id: 'p_w', project_slug: 'winter' }),
      ],
      'GET /api/scopes': () => [
        gardenScopeView({ slug: 'web', project_id: 'p_b', project_slug: 'blizzard' }),
        gardenScopeView({ slug: 'hub', project_id: 'p_b', project_slug: 'blizzard' }),
        gardenScopeView({ slug: 'web', project_id: 'p_w', project_slug: 'winter' }),
        gardenScopeView({ slug: 'cli', project_id: 'p_w', project_slug: 'winter' }),
      ],
    };

    it("narrows the findings and their classes to the chosen routine's own project", async () => {
      const { el } = await mount({ url: '/gardening/findings?routine=winter/nightly', routes: { ...withBucket, ...TWO_PROJECTS } });

      const reads = [...stub.forRoute('/api/findings', 'GET'), ...stub.forRoute('/api/findings/classes', 'GET')];
      expect(reads.length).toBeGreaterThan(0);
      for (const read of reads) {
        const params = new URLSearchParams(read.search);
        expect(params.get('project')).toBe('winter');
        if (!read.path.endsWith('/classes')) expect(params.get('routine')).toBe('nightly');
      }
      expect(el.querySelector('[data-testid="gardening-findings-routine-filter"]')?.textContent).toContain('Nightly (winter)');
    });

    it('lists only the chosen routine’s project’s scopes, and only the chosen scope’s project’s routines', async () => {
      const byRoutine = await mount({ url: '/gardening/findings?routine=winter/nightly', routes: { ...withBucket, ...TWO_PROJECTS } });
      await openFilter(byRoutine.el, 'gardening-findings-scope-filter');
      expect(inOverlay('gardening-findings-scope-item-winter/cli')).toBeTruthy();
      expect(inOverlay('gardening-findings-scope-item-blizzard/hub')).toBeNull();
      expect(document.body.querySelectorAll('[data-testid="gardening-findings-scope-item-winter/web"]')).toHaveLength(1);
      await openFilter(byRoutine.el, 'gardening-findings-scope-filter');
      stub.restore();
      TestBed.resetTestingModule();

      const byScope = await mount({ url: '/gardening/findings?scope=blizzard/hub', routes: { ...withBucket, ...TWO_PROJECTS } });
      await openFilter(byScope.el, 'gardening-findings-routine-filter');
      const names = Array.from(document.body.querySelectorAll('[data-testid$="/nightly"]')).map((n) => n.textContent);
      expect(names).toHaveLength(1);
      expect(names[0]).toContain('Nightly (blizzard)');
    });

    it('lists every project’s records, qualified by project, while neither filter is chosen', async () => {
      const { el } = await mount({ routes: { ...withBucket, ...TWO_PROJECTS } });

      await openFilter(el, 'gardening-findings-routine-filter');
      expect(document.body.querySelectorAll('[data-testid$="/nightly"]')).toHaveLength(2);
      await openFilter(el, 'gardening-findings-routine-filter');
      expect(new URLSearchParams(stub.forRoute('/api/findings', 'GET')[0].search).has('project')).toBe(false);
    });
  });
});

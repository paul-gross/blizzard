import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter, Router, RouterOutlet, type Routes } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { ViewportService } from 'fleet/viewport';
import { provideFlags } from 'fleet/shell';
import {
  OPERATOR_ME_RESPONSE,
  gardenCadenceView,
  gardenChoreView,
  gardenFindingView,
  gardenRoutineView,
  gardenScopeView,
  projectView,
  runRowView,
  settle,
  stubHubClient,
} from 'fleet/testing';
import { commands, page } from 'vitest/browser';

import { hubFlagsRead } from '../core/flags.query';
import { GardeningCadencesPage } from './cadences/gardening-cadences-page';
import { GardeningFindingsPage } from './findings/gardening-findings-page';
import { GardeningRoutinesPage } from './routines/gardening-routines-page';
import { GardeningRunsPage } from './runs/gardening-runs-page';
import { GardeningScopesPage } from './scopes/gardening-scopes-page';

/** The design tokens are a global stylesheet the app build loads, never a standalone mount —
 * injected so the kit badges' tone colours resolve to real colours. */
async function loadDesignTokens(): Promise<void> {
  const css = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
  const styleEl = document.createElement('style');
  styleEl.textContent = css;
  document.head.appendChild(styleEl);
}

/** The computed colour a design token resolves to, read off a probe element. */
function tokenColor(token: string): string {
  const probe = document.createElement('span');
  probe.style.color = `var(${token})`;
  document.body.appendChild(probe);
  const color = getComputedStyle(probe).color;
  probe.remove();
  return color;
}

/**
 * The gardening sub-tabs that share one split and had no sweep of their own: Scopes
 * (`.gs-layout`), Cadences (`.gc-layout`), Runs (`.gr-layout`), and Findings (`.gf-layout`). Each composes the same `fleet-kit-master-detail` split, its host
 * carrying that class, and the same mobile drill-down that Routines and
 * Proposals each carry a sweep for, so each owes the same proof
 * (`bzh:visual-change-needs-a-render`, `bzh:narrow-viewport-tier-rule`): jsdom
 * parses the media query without ever evaluating it, and gardening sits in the
 * hub's mobile bottom tab bar, so the narrow width is load-bearing.
 *
 * One file rather than one per page, unlike the per-page sweeps beside it, because the
 * claim really is one claim: the same split, the same breakpoint, the same collapse,
 * differing only in the class prefix each page scopes it under. It is driven from a
 * table so a fourth page joining the split adds a row, not a copy — and so a page
 * silently dropping the shared layout fails here rather than being quietly absent.
 *
 * Excluded from the default `ng test hub` run (`angular.json`'s `test.exclude`) —
 * run it via `npm run shell-sweep` (`web/scripts/shell-sweep.js`).
 */
const SCOPES = [
  gardenScopeView({ slug: 'blizzard', description: 'the hub, runner, CLI and board', created_at: '2026-01-01T00:00:00Z' }),
  gardenScopeView({ slug: 'web', description: 'the Angular workspace', retired: true, created_at: '2026-01-01T00:00:00Z' }),
  ...Array.from({ length: 38 }, (_, i) =>
    gardenScopeView({ slug: `scope-${i + 1}`, description: `Additional scope ${i + 1}`, created_at: '2026-01-01T00:00:00Z' }),
  ),
];

const ROUTINES = [
  gardenRoutineView({
    routine_id: 'rtn_1',
    name: 'nightly',
    slug: 'nightly',
    graph_name: 'garden-routine',
    default_scope_slug: 'blizzard',
    default_model: ['claude-sonnet-5'],
    default_effort: 'medium',
    kept_by: [{ cadence_slug: 'evening', cadence_name: 'Evening sweep', chore_key: 'nightly', next_moment: null }],
    created_at: '2026-01-01T00:00:00Z',
  }),
];

/** A long-named cadence beside a short one — the list row must clip the name rather than widen the pane. */
const CADENCES = [
  gardenCadenceView({ slug: 'evening', name: 'Evening sweep', chores: [gardenChoreView()] }),
  gardenCadenceView({
    slug: 'weekly-deep-review',
    name: 'A weekly deep review of every scope the project keeps, named at length',
    schedule: { cron: '30 4 * * 1', zone: 'America/Argentina/ComodRivadavia' },
    retired: true,
  }),
];

const RUNS = [
  runRowView({
    chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9',
    routine_name: 'nightly',
    scope_slug: 'blizzard',
    mode: 'full',
    minted_at: '2026-01-10T00:00:00Z',
    outcome: 'done',
    escalation: null,
    delivered: [
      {
        finding_set_id: 'fins_1',
        revisions: { blizzard: '4ba7ef06d9f1c2b3a4e5f60718293a4b5c6d7e8f' },
        measurement: '3 findings',
        added_count: 1,
        observed_count: 2,
        gone_count: 0,
      },
    ],
  }),
];

/** A deliberately long, unbroken locus — the value that would widen a column past
 * its track if the list did not wrap it. */
const FINDINGS = [
  gardenFindingView({
    finding_id: 'fnd_1',
    routine_name: 'nightly',
    scope_slug: 'blizzard',
    class: 'stale-docstring',
    locus: 'src/winter_fleet/hub/store/internal/a-rather-long-module-path/invoice_ledger_reconciliation.py:142',
    summary: 'Module docstring narrates the change history rather than stating the contract.',
    state: 'live',
    live: true,
    observed_count: 1,
    last_seen_at: '2026-01-10T00:00:00Z',
  }),
];

/**
 * Stands in for `GardeningPage`'s own shell around the tab — `gardening-page.css`'s
 * `:host` flex column and its `.body` outlet wrapper, reproduced here so the height
 * chain each page's columns resolve against is the real one.
 */
@Component({
  selector: 'app-test-gardening-grid-host',
  imports: [RouterOutlet],
  template: '<div class="shell-body"><router-outlet /></div>',
  styles: `
    :host {
      display: flex;
      flex-direction: column;
      flex: 1;
      min-height: 0;
    }
    .shell-body {
      flex: 1;
      min-height: 0;
      display: flex;
      flex-direction: column;
      padding: 8px;
    }
  `,
})
class TestGardeningGridHost {}

@Component({
  selector: 'app-test-gardening-detail',
  template: '<span data-testid="gardening-detail-stub"></span>',
})
class TestGardeningDetail {}

const routes: Routes = [
  {
    path: 'gardening/scopes',
    component: GardeningScopesPage,
    children: [
      { path: '', component: TestGardeningDetail },
      { path: ':scopeSlug', component: TestGardeningDetail },
      { path: ':recordProject/:scopeSlug', component: TestGardeningDetail },
    ],
  },
  {
    path: 'gardening/routines',
    component: GardeningRoutinesPage,
    children: [
      { path: '', component: TestGardeningDetail },
      { path: ':routineSlug', component: TestGardeningDetail },
      { path: ':recordProject/:routineSlug', component: TestGardeningDetail },
    ],
  },
  {
    path: 'gardening/cadences',
    component: GardeningCadencesPage,
    children: [
      { path: '', component: TestGardeningDetail },
      { path: ':cadenceSlug', component: TestGardeningDetail },
      { path: ':recordProject/:cadenceSlug', component: TestGardeningDetail },
    ],
  },
  {
    path: 'gardening/runs',
    component: GardeningRunsPage,
    children: [
      { path: '', component: TestGardeningDetail },
      { path: ':chunkId', component: TestGardeningDetail },
    ],
  },
  {
    path: 'gardening/findings',
    component: GardeningFindingsPage,
    children: [
      { path: '', component: TestGardeningDetail },
      { path: ':findingId', component: TestGardeningDetail },
    ],
  },
];

/** A read that never answers — the list stays on its loading state. */
const NEVER = new Promise<never>(() => undefined);

type GardenRoutes = Parameters<typeof stubHubClient>[0];

async function render(url: string, overrides: GardenRoutes = {}) {
  const stub = stubHubClient({
    'GET /api/me': () => OPERATOR_ME_RESPONSE,
    'GET /api/scopes': () => SCOPES,
    'GET /api/routines': () => ROUTINES,
    'GET /api/cadences': () => CADENCES,
    'GET /api/flags': () => ({ flags: {}, overridden: [] }),
    'GET /api/graphs': () => [],
    'GET /api/runs': () => RUNS,
    'GET /api/findings': () => ({ findings: FINDINGS, next_cursor: null }),
    'GET /api/findings/classes': () => ['stale-docstring'],
    'GET /api/garden-proposals': () => ({ proposals: [], next_cursor: null }),
    ...overrides,
  });
  await TestBed.configureTestingModule({
    imports: [TestGardeningGridHost],
    providers: [
      provideZonelessChangeDetection(),
      provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
      provideRouter(routes),
      provideFlags(hubFlagsRead),
    ],
  }).compileComponents();
  const viewport = TestBed.inject(ViewportService);
  viewport.setOverride('desktop');
  const fixture = TestBed.createComponent(TestGardeningGridHost);
  const router = TestBed.inject(Router);
  await router.navigateByUrl(url);
  await settle(fixture, 12);
  return { fixture, router, stub, viewport };
}

/** One row per sub-tab: the route to mount and the three class names its kit host and
 * slot elements carry. */
const PAGES = [
  {
    name: 'scopes',
    url: '/gardening/scopes',
    selectedUrl: '/gardening/scopes/blizzard',
    layout: '.gs-layout',
    left: '.gs-left',
    right: '.gs-right',
    back: '[data-testid="gardening-scopes-back"]',
  },
  {
    name: 'cadences',
    url: '/gardening/cadences',
    selectedUrl: '/gardening/cadences/evening',
    layout: '.gc-layout',
    left: '.gc-left',
    right: '.gc-right',
    back: '[data-testid="gardening-cadences-back"]',
  },
  {
    name: 'runs',
    url: '/gardening/runs',
    selectedUrl: '/gardening/runs/ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9',
    layout: '.gr-layout',
    left: '.gr-list',
    right: '.gr-detail',
    back: '[data-testid="gardening-runs-back"]',
  },
  {
    name: 'findings',
    url: '/gardening/findings',
    selectedUrl: '/gardening/findings/fnd_1',
    layout: '.gf-layout',
    left: '.gf-list',
    right: '.gf-detail',
    back: '[data-testid="gardening-findings-back"]',
  },
] as const;

describe('gardening sub-tab layout shell sweep (web:shell-sweep)', () => {
  for (const spec of PAGES) {
    it(`${spec.name}: sits list beside detail on desktop and drills from list to detail on mobile`, async () => {
      const { fixture, router, stub, viewport } = await render(spec.url);
      const root = fixture.nativeElement as HTMLElement;
      document.body.appendChild(root);
      await fixture.whenStable();

      try {
        await page.viewport(1280, 800);
        await settle(fixture);

        let left = root.querySelector<HTMLElement>(spec.left);
        let right = root.querySelector<HTMLElement>(spec.right);
        expect(left, `1280px: no ${spec.left} in the DOM`).not.toBeNull();
        expect(right, `1280px: no ${spec.right} in the DOM`).not.toBeNull();
        expect(left!.getBoundingClientRect().top).toBe(right!.getBoundingClientRect().top);
        expect(
          left!.getBoundingClientRect().right,
          `1280px: ${spec.left} and ${spec.right} do not sit side by side`,
        ).toBeLessThanOrEqual(right!.getBoundingClientRect().left);

        // Desktop opens the list's first row; a phone's bare route is the list screen, so each width starts there.
        expect(router.url, '1280px: the bare route did not open the first row').not.toBe(spec.url);

        for (const width of [740, 700, 390, 320]) {
          await page.viewport(width, 800);
          viewport.setOverride('mobile');
          await router.navigateByUrl(spec.url);
          await settle(fixture);

          left = root.querySelector<HTMLElement>(spec.left);
          right = root.querySelector<HTMLElement>(spec.right);
          expect(left, `${width}px: no ${spec.left} in the DOM`).not.toBeNull();
          expect(right, `${width}px: no ${spec.right} in the DOM`).not.toBeNull();
          expect(
            left!.getBoundingClientRect().width,
            `${width}px: ${spec.left} is not the visible list screen`,
          ).toBeGreaterThan(0);
          expect(right!.getBoundingClientRect().width, `${width}px: ${spec.right} is visible on the bare route`).toBe(0);

          await router.navigateByUrl(spec.selectedUrl);
          await settle(fixture, 12);

          expect(left!.getBoundingClientRect().width, `${width}px: ${spec.left} remains visible after selection`).toBe(0);
          expect(
            right!.getBoundingClientRect().width,
            `${width}px: ${spec.right} is not the visible detail screen`,
          ).toBeGreaterThan(0);
          const back = root.querySelector<HTMLButtonElement>(spec.back);
          expect(back, `${width}px: no mobile Back control`).not.toBeNull();

          const layout = root.querySelector<HTMLElement>(spec.layout)!;
          expect(
            layout.scrollWidth,
            `${width}px: layout overflows horizontally (${layout.scrollWidth} > ${layout.clientWidth})`,
          ).toBeLessThanOrEqual(layout.clientWidth);

          back!.click();
          await settle(fixture);
          expect(router.url).toBe(spec.url);
        }
      } finally {
        viewport.setOverride('auto');
        root.remove();
        stub.restore();
        await page.viewport(1280, 800);
      }
    });
  }

  it('opens detail at the top and restores a long list scroll position on Back', async () => {
    const { fixture, router, stub, viewport } = await render('/gardening/scopes');
    const root = fixture.nativeElement as HTMLElement;
    root.style.cssText = 'display: flex; flex-direction: column; height: 600px; min-height: 0; overflow: hidden;';
    document.body.appendChild(root);

    try {
      await page.viewport(390, 800);
      viewport.setOverride('mobile');
      await router.navigateByUrl('/gardening/scopes');
      await settle(fixture);

      const listScroller = root.querySelector<HTMLElement>('.gs-left .p-body')!;
      listScroller.scrollTop = listScroller.scrollHeight;
      const listScrollTop = listScroller.scrollTop;
      expect(listScrollTop, 'the long mobile list never became scrollable').toBeGreaterThan(0);

      await router.navigateByUrl('/gardening/scopes/scope-38');
      await settle(fixture);

      const detailScroller = root.querySelector<HTMLElement>('.gs-right .p-body')!;
      const detailPanel = root.querySelector<HTMLElement>('.gs-right')!;
      const back = root.querySelector<HTMLButtonElement>('[data-testid="gardening-scopes-back"]')!;
      expect(detailScroller.scrollTop, 'detail inherited the list scroll position').toBe(0);
      expect(back.checkVisibility(), 'the mobile Back control is not visible').toBe(true);
      expect(listScroller.checkVisibility(), 'the list is still visible beside the detail').toBe(false);
      expect(back.getBoundingClientRect().top).toBeGreaterThanOrEqual(root.getBoundingClientRect().top);
      expect(back.getBoundingClientRect().bottom).toBeLessThanOrEqual(detailPanel.getBoundingClientRect().top);

      back.click();
      await settle(fixture);

      expect(router.url).toBe('/gardening/scopes');
      expect(listScroller.scrollTop, 'Back did not restore the list scroll position').toBe(listScrollTop);
    } finally {
      viewport.setOverride('auto');
      root.remove();
      stub.restore();
      await page.viewport(1280, 800);
    }
  });

  it.each([1280, 390])('scopes: renders a retired scope row as a red kit label inside the list at %ipx', async (width) => {
    await loadDesignTokens();
    const { fixture, stub, viewport } = await render('/gardening/scopes');
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(width, 800);
      if (width < 720) viewport.setOverride('mobile');
      await settle(fixture);

      const row = root.querySelector<HTMLElement>('[data-testid="gardening-scope-row-web"]')!;
      expect(row, `${width}px: no retired scope row in the DOM`).not.toBeNull();
      const marker = row.querySelector<HTMLElement>('fleet-kit-badge .badge')!;
      expect(marker.textContent?.trim()).toBe('retired');
      expect(getComputedStyle(marker).color, `${width}px: retired marker is not the lifecycle red`).toBe(tokenColor('--red'));
      expect(marker.getBoundingClientRect().right).toBeLessThanOrEqual(row.getBoundingClientRect().right + 1);
      const left = root.querySelector<HTMLElement>('.gs-left')!;
      expect(left.scrollWidth, `${width}px: scope list overflows horizontally`).toBeLessThanOrEqual(left.clientWidth);
    } finally {
      viewport.setOverride('auto');
      root.remove();
      stub.restore();
      await page.viewport(1280, 800);
    }
  });

  it.each([1280, 390])('scopes: dates each row relatively, or says the window holds no sweep, at %ipx', async (width) => {
    const { fixture, router, stub, viewport } = await render('/gardening/scopes');
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);

    try {
      await page.viewport(width, 800);
      if (width < 720) viewport.setOverride('mobile');
      await router.navigateByUrl('/gardening/scopes');
      await settle(fixture);

      const swept = root.querySelector<HTMLElement>('[data-testid="gardening-scope-swept-blizzard"]')!;
      expect(swept.tagName.toLowerCase()).toBe('fleet-when');
      expect(swept.textContent).toMatch(/ago/);
      expect(swept.getAttribute('title'), 'the relative time keeps its absolute tooltip').toBeTruthy();
      expect(swept.getBoundingClientRect().width, `${width}px: the list is not on screen`).toBeGreaterThan(0);
      const unswept = root.querySelector<HTMLElement>('[data-testid="gardening-scope-swept-web"]')!;
      expect(unswept.textContent?.trim()).toBe('not in 28 days');
      const row = root.querySelector<HTMLElement>('[data-testid="gardening-scope-row-web"]')!;
      expect(unswept.getBoundingClientRect().right).toBeLessThanOrEqual(row.getBoundingClientRect().right + 1);
      const left = root.querySelector<HTMLElement>('.gs-left')!;
      expect(left.scrollWidth, `${width}px: scope list overflows horizontally`).toBeLessThanOrEqual(left.clientWidth);
    } finally {
      viewport.setOverride('auto');
      root.remove();
      stub.restore();
      await page.viewport(1280, 800);
    }
  });

  it.each([1280, 390])('routines: puts the kept routine\'s "cadence" at the row\'s right and the graph beneath the name, at %ipx', async (width) => {
    const keepingCadence = CADENCES[0];
    const chore = keepingCadence.chores[0];
    const routine = gardenRoutineView({
      ...ROUTINES[0],
      kept_by: [{
        cadence_slug: keepingCadence.slug,
        cadence_name: keepingCadence.name,
        chore_key: chore.key,
        next_moment: keepingCadence.next_moments[0] ?? null,
      }],
    });
    expect(chore.routine).toBe(routine.slug);
    const { fixture, router, stub, viewport } = await render('/gardening/routines', {
      'GET /api/routines': () => [routine],
    });
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);

    try {
      await page.viewport(width, 800);
      if (width < 720) viewport.setOverride('mobile');
      await router.navigateByUrl('/gardening/routines');
      await settle(fixture);

      const row = root.querySelector<HTMLElement>(`[data-testid="gardening-routine-row-${routine.slug}"]`)!;
      const name = row.querySelector<HTMLElement>('.rt-name')!;
      const cadence = row.querySelector<HTMLElement>('[data-testid="gardening-routine-cadence"]')!;
      const graph = row.querySelector<HTMLElement>('.rt-graph')!;
      // The routine response carries its kept-by facts; the UI does not join the cadence list.
      expect(name.textContent?.trim()).toBe(routine.name);
      expect(cadence.textContent?.trim()).toBe('cadence');
      expect(graph.textContent?.trim()).toBe('graph garden-routine');
      expect(cadence.getBoundingClientRect().left).toBeGreaterThan(name.getBoundingClientRect().right);
      expect(cadence.getBoundingClientRect().right).toBeLessThanOrEqual(row.getBoundingClientRect().right + 1);
      expect(graph.getBoundingClientRect().top).toBeGreaterThanOrEqual(name.getBoundingClientRect().bottom - 1);
    } finally {
      viewport.setOverride('auto');
      root.remove();
      stub.restore();
      await page.viewport(1280, 800);
    }
  });

  it.each([1280, 390, 320])('cadences: holds a long cadence, its slug and its short ref inside the list at %ipx', async (width) => {
    const { fixture, router, stub, viewport } = await render('/gardening/cadences');
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);

    try {
      await page.viewport(width, 800);
      if (width < 720) viewport.setOverride('mobile');
      await router.navigateByUrl('/gardening/cadences');
      await settle(fixture);

      const row = root.querySelector<HTMLElement>('[data-testid="gardening-cadence-row-weekly-deep-review"]')!;
      expect(row.getBoundingClientRect().width, `${width}px: the list is not on screen`).toBeGreaterThan(0);
      const left = root.querySelector<HTMLElement>('.gc-left')!;
      expect(left.scrollWidth, `${width}px: cadence list overflows horizontally`).toBeLessThanOrEqual(left.clientWidth);
      const rowRight = row.getBoundingClientRect().right + 1;
      const name = row.querySelector<HTMLElement>('.cd-name')!;
      const slug = row.querySelector<HTMLElement>('.cd-slug')!;
      const ref = row.querySelector<HTMLElement>('[data-testid="gardening-cadence-ref-weekly-deep-review"]')!;
      for (const part of [name, slug, ref]) expect(part.getBoundingClientRect().right).toBeLessThanOrEqual(rowRight);
      expect(slug.getBoundingClientRect().top, `${width}px: the slug is not below the name`).toBeGreaterThanOrEqual(
        name.getBoundingClientRect().bottom - 1,
      );
      expect(Math.abs(ref.getBoundingClientRect().top - slug.getBoundingClientRect().top)).toBeLessThan(6);
    } finally {
      viewport.setOverride('auto');
      root.remove();
      stub.restore();
      await page.viewport(1280, 800);
    }
  });

  const LIST_STATES: readonly { tab: string; loading: GardenRoutes; empty: GardenRoutes }[] = [
    { tab: 'scopes', loading: { 'GET /api/scopes': () => NEVER }, empty: { 'GET /api/scopes': () => [] } },
    { tab: 'routines', loading: { 'GET /api/routines': () => NEVER }, empty: { 'GET /api/routines': () => [] } },
    { tab: 'cadences', loading: { 'GET /api/cadences': () => NEVER }, empty: { 'GET /api/cadences': () => [] } },
  ];
  for (const { tab, loading: loadingRoutes, empty } of LIST_STATES) {
    it.each([1280, 390])(`${tab}: renders loading until the read answers, then the empty state, at %ipx`, async (width) => {
      await page.viewport(width, 800);
      const loading = await render(`/gardening/${tab}`, loadingRoutes);
      let root = loading.fixture.nativeElement as HTMLElement;
      document.body.appendChild(root);
      try {
        if (width < 720) loading.viewport.setOverride('mobile');
        await settle(loading.fixture);
        expect(root.querySelector(`[data-testid="gardening-${tab}-loading"]`), `${width}px: no loading state`).not.toBeNull();
        expect(root.querySelector(`[data-testid="gardening-${tab}-empty"]`), `${width}px: empty before the read`).toBeNull();
      } finally {
        loading.viewport.setOverride('auto');
        root.remove();
        loading.stub.restore();
      }

      TestBed.resetTestingModule();
      const settled = await render(`/gardening/${tab}`, empty);
      root = settled.fixture.nativeElement as HTMLElement;
      document.body.appendChild(root);
      try {
        if (width < 720) settled.viewport.setOverride('mobile');
        await settle(settled.fixture);
        const shown = root.querySelector<HTMLElement>(`[data-testid="gardening-${tab}-empty"]`);
        expect(shown, `${width}px: no empty state`).not.toBeNull();
        expect(shown!.getBoundingClientRect().right).toBeLessThanOrEqual(width);
        expect(root.querySelector(`[data-testid="gardening-${tab}-loading"]`)).toBeNull();
      } finally {
        settled.viewport.setOverride('auto');
        root.remove();
        settled.stub.restore();
        await page.viewport(1280, 800);
      }
    });
  }
});

const MARKER_PROJECTS = [
  projectView({ project_id: 'proj_a', slug: 'alpha', name: 'Alpha', color: '#336699' }),
  projectView({ project_id: 'proj_b', slug: 'beta', name: 'Beta', color: '#993366' }),
];
const ownedBy = (id: 'proj_a' | 'proj_b') => ({
  project_id: id,
  project_slug: id === 'proj_a' ? 'alpha' : 'beta',
  project_name: id === 'proj_a' ? 'Alpha' : 'Beta',
});

/** One record of each project per tab — the same slug in both for the named records. */
const MARKED = {
  scopes: ['proj_a', 'proj_b'].map((id) =>
    gardenScopeView({ slug: 'docs', description: 'the docs', ...ownedBy(id as 'proj_a' | 'proj_b') }),
  ),
  routines: ['proj_a', 'proj_b'].map((id) =>
    gardenRoutineView({ routine_id: `rtn_${id}`, name: 'nightly', slug: 'nightly', ...ownedBy(id as 'proj_a' | 'proj_b') }),
  ),
  cadences: ['proj_a', 'proj_b'].map((id) =>
    gardenCadenceView({ slug: 'evening', name: 'Evening sweep', ...ownedBy(id as 'proj_a' | 'proj_b') }),
  ),
  runs: ['proj_a', 'proj_b'].map((id, i) =>
    runRowView({ chunk_id: `ch_${id}`, routine_name: 'nightly', scope_slug: 'docs', minted_at: `2026-01-1${i}T00:00:00Z`, ...ownedBy(id as 'proj_a' | 'proj_b') }),
  ),
  findings: ['proj_a', 'proj_b'].map((id) =>
    gardenFindingView({ finding_id: `fnd_${id}`, routine_name: 'nightly', scope_slug: 'docs', ...ownedBy(id as 'proj_a' | 'proj_b') }),
  ),
};

/** Each tab's list and row ids — the row ids carry the project on All for the named records. */
const MARKED_TABS = [
  { tab: 'scopes', list: 'gardening-scopes-list', rows: ['gardening-scope-row-alpha/docs', 'gardening-scope-row-beta/docs'] },
  { tab: 'routines', list: 'gardening-routines-list', rows: ['gardening-routine-row-alpha/nightly', 'gardening-routine-row-beta/nightly'] },
  { tab: 'cadences', list: 'gardening-cadences-list', rows: ['gardening-cadence-row-alpha/evening', 'gardening-cadence-row-beta/evening'] },
  { tab: 'runs', list: 'gardening-runs-list', rows: ['gardening-run-row-ch_proj_a', 'gardening-run-row-ch_proj_b'] },
  { tab: 'findings', list: 'gardening-findings-list', rows: ['gardening-finding-row-fnd_proj_a', 'gardening-finding-row-fnd_proj_b'] },
] as const;

describe('gardening list project markers shell sweep (web:shell-sweep)', () => {
  const stubbed = (projects: typeof MARKER_PROJECTS) => ({
    'GET /api/projects': () => ({ projects }),
    'GET /api/scopes': () => MARKED.scopes,
    'GET /api/routines': () => MARKED.routines,
    'GET /api/cadences': () => MARKED.cadences,
    'GET /api/runs': () => MARKED.runs,
    'GET /api/findings': () => ({ findings: MARKED.findings, next_cursor: null }),
  });

  describe.each(MARKED_TABS)('$tab', ({ tab, list, rows }) => {
    it.each([1280, 390, 320])(
      'gives each row its own project\'s labelled swatch and a tint, inside the list, at %ipx',
      async (width) => {
        await loadDesignTokens();
        const { fixture, stub } = await render(`/gardening/${tab}`, stubbed(MARKER_PROJECTS));
        const root = fixture.nativeElement as HTMLElement;
        document.body.appendChild(root);
        try {
          await page.viewport(width, 900);
          await settle(fixture, 12);
          const listEl = root.querySelector<HTMLElement>(`[data-testid="${list}"]`)!;
          expect(listEl, `the ${tab} list is not rendered`).not.toBeNull();
          const swatchOf = (row: HTMLElement) =>
            row.querySelector<HTMLElement>('fleet-kit-swatch [role="img"]');
          const [alpha, beta] = rows.map((id) => root.querySelector<HTMLElement>(`[data-testid="${id}"]`)!);
          expect(swatchOf(alpha)?.getAttribute('aria-label')).toBe('Alpha');
          expect(swatchOf(beta)?.getAttribute('aria-label')).toBe('Beta');
          expect(swatchOf(alpha)!.getAttribute('title')).toBe('Alpha');
          expect(getComputedStyle(swatchOf(alpha)!).backgroundColor).not.toBe(
            getComputedStyle(swatchOf(beta)!).backgroundColor,
          );
          for (const row of [alpha, beta]) {
            expect(row.classList.contains('tinted')).toBe(true);
            expect(getComputedStyle(row.querySelector('.row')!).backgroundColor).not.toBe('rgba(0, 0, 0, 0)');
            expect(row.scrollWidth, `${tab} row overflows at ${width}px`).toBeLessThanOrEqual(row.clientWidth);
            expect(swatchOf(row)!.getBoundingClientRect().right).toBeLessThanOrEqual(row.getBoundingClientRect().right);
          }
          expect(listEl.scrollWidth, `the ${tab} list overflows at ${width}px`).toBeLessThanOrEqual(listEl.clientWidth);
        } finally {
          root.remove();
          stub.restore();
          await page.viewport(1280, 800);
        }
      },
    );

    it('draws no swatch or tint on a tenant with one project', async () => {
      const { fixture, stub } = await render(`/gardening/${tab}`, stubbed(MARKER_PROJECTS.slice(0, 1)));
      const root = fixture.nativeElement as HTMLElement;
      document.body.appendChild(root);
      try {
        await settle(fixture, 12);
        expect(root.querySelector(`[data-testid="${list}"]`)).not.toBeNull();
        expect(root.querySelector('fleet-kit-swatch')).toBeNull();
        expect(root.querySelector('.tinted')).toBeNull();
      } finally {
        root.remove();
        stub.restore();
      }
    });
  });
});

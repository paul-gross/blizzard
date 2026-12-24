import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter, Router, RouterOutlet, type Routes } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { ViewportService } from 'fleet/viewport';
import {
  OPERATOR_ME_RESPONSE,
  gardenGraphSummaryView,
  gardenMeasurementReadingView,
  gardenProposalCountsView,
  gardenRoutineView,
  gardenScopeSweepView,
  gardenScopeView,
  gardenSweepsView,
  gardenTrendPeriodView,
  gardenTrendView,
  graphNodeView,
  graphView,
  settle,
  stubHubClient,
} from 'fleet/testing';
import { commands, page } from 'vitest/browser';

import { GardeningRoutineDetail } from './gardening-routine-detail';
import { FleetRoutineList, type RoutineListRowVm } from './routine-list';
import { GardeningRoutinesPage } from './gardening-routines-page';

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
 * The gardening routines page's `.gr-layout` two-column split — the page's
 * `fleet-kit-master-detail` host, with the page's own slot sizing
 * (`gardening-routines-page.css`) — the master/detail split
 * `routine-panel.shell-sweep.spec.ts` never mounts, since it stands `FleetRoutinePanel`
 * up in isolation. A real, headless-Chromium proof that the kit's row layout and its
 * viewport-driven drill-down turn it into a mobile drill-down: jsdom parses the CSS without ever evaluating it
 * (`bzh:narrow-viewport-tier-rule`) — gardening sits in the hub's mobile bottom tab
 * bar, so the narrow width is load-bearing, not incidental.
 *
 * Excluded from the default `ng test hub` run (`angular.json`'s `test.exclude`) because
 * it needs `--browsers=ChromiumHeadless`, not jsdom — run it via `npm run shell-sweep`
 * (`web/scripts/shell-sweep.js`).
 */
const ROUTINE = gardenRoutineView({
  routine_id: 'rtn_1',
  name: 'nightly',
  slug: 'nightly',
  graph_name: 'garden-routine',
  default_scope_slug: 'blizzard',
  default_model: ['claude-sonnet-5'],
  default_effort: 'medium',
  created_at: '2026-01-01T00:00:00Z',
});

const EFFECTIVE_GRAPH_SUMMARY = gardenGraphSummaryView();

const GRAPH_DETAIL = graphView({
  graph_id: 'gr_1',
  name: 'garden-routine',
  entry_node_id: 'nd_1',
  enabled: true,
  nodes: [graphNodeView({ node_id: 'nd_1', name: 'survey', prompt: 'Survey the repo.' })],
  edges: [],
});

const SWEEPS = gardenSweepsView({
  routine_name: 'nightly',
  last_swept: [
    gardenScopeSweepView({ finding_set_id: 'fins_1', produced_at: '2026-01-10T00:00:00Z', revisions: { blizzard: 'abc123' } }),
  ],
  measurements: [gardenMeasurementReadingView({ measurement: '3 findings' })],
});

const SCOPES = [
  gardenScopeView({ slug: 'blizzard', description: 'the hub, runner, CLI and board', created_at: '2026-01-01T00:00:00Z' }),
];

const ME: typeof OPERATOR_ME_RESPONSE = {
  ...OPERATOR_ME_RESPONSE,
  user_id: 'usr_1',
  username: 'gardener',
  display_name: 'Gardener',
  role: 'admin',
  permissions: ['routine:edit'],
};

const TREND = gardenTrendView({
  routine_name: 'nightly',
  periods: [gardenTrendPeriodView({ created: 2, outflow: 1 })],
  age: { boundary: '2026-01-01T00:00:00Z', recent: 2, older: 0, unattributed: 0 },
});

const PROPOSAL_COUNTS = gardenProposalCountsView({ routine: 'nightly' });

/**
 * Stands in for `GardeningPage`'s own shell around the tab — `gardening-page.css`'s
 * `:host` flex column and its `.body` outlet wrapper, reproduced here so the height
 * chain the columns resolve against is the real one. The tab is mounted through the
 * real router because the list and its detail are a parent/child route pair now
 * (`app.routes.ts`); a stubbed `ActivatedRoute` would leave the right column empty
 * and there would be no second column to lay out.
 */
@Component({
  selector: 'app-test-routines-shell-host',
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
class TestRoutinesShellHost {}

@Component({
  selector: 'app-test-routine-detail',
  template: '<span data-testid="routine-detail-stub"></span>',
})
class TestRoutineDetail {}

const routes: Routes = [
  {
    path: 'gardening/routines',
    component: GardeningRoutinesPage,
    children: [
      { path: '', component: TestRoutineDetail },
      { path: ':routineSlug', component: TestRoutineDetail },
    ],
  },
];

const realDetailRoutes: Routes = [
  {
    path: 'gardening/routines',
    component: GardeningRoutinesPage,
    children: [
      { path: '', component: GardeningRoutineDetail },
      { path: ':routineSlug', component: GardeningRoutineDetail },
    ],
  },
];

async function render() {
  const stub = stubHubClient({
    'GET /api/routines': () => [ROUTINE],
    'GET /api/graphs': () => [EFFECTIVE_GRAPH_SUMMARY],
    'GET /api/graphs/{graph_id}': () => GRAPH_DETAIL,
    'GET /api/routines/{routine_id}/sweeps': () => SWEEPS,
    'GET /api/routines/{routine_id}/scopes': () => [ROUTINE.default_scope_slug],
    'GET /api/routines/trend': () => TREND,
    'GET /api/routines/proposal-counts': () => PROPOSAL_COUNTS,
    'GET /api/scopes': () => SCOPES,
    'GET /api/me': () => ME,
    'GET /api/runs': () => [],
    'GET /api/cadences': () => [],
  });
  await TestBed.configureTestingModule({
    imports: [TestRoutinesShellHost],
    providers: [
      provideZonelessChangeDetection(),
      provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
      provideRouter(routes),
    ],
  }).compileComponents();
  const viewport = TestBed.inject(ViewportService);
  viewport.setOverride('desktop');
  const fixture = TestBed.createComponent(TestRoutinesShellHost);
  const router = TestBed.inject(Router);
  await router.navigateByUrl('/gardening/routines');
  await settle(fixture, 12);
  return { fixture, router, stub, viewport };
}

describe('gardening routines page layout shell sweep (web:shell-sweep, blizzard#397)', () => {
  it('sits list beside detail on desktop and drills from list to detail on mobile', async () => {
    const pageErrors: string[] = [];
    const onError = (e: ErrorEvent) => pageErrors.push(e.message);
    const onRejection = (e: PromiseRejectionEvent) => pageErrors.push(String(e.reason));
    window.addEventListener('error', onError);
    window.addEventListener('unhandledrejection', onRejection);

    const { fixture, router, stub, viewport } = await render();
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(1280, 800);
      await settle(fixture);

      let left = root.querySelector<HTMLElement>('.gr-left');
      let right = root.querySelector<HTMLElement>('.gr-right');
      expect(left, '1280px: no .gr-left in the DOM').not.toBeNull();
      expect(right, '1280px: no .gr-right in the DOM').not.toBeNull();
      expect(left!.getBoundingClientRect().top).toBe(right!.getBoundingClientRect().top);
      expect(
        left!.getBoundingClientRect().right,
        '1280px: left and right do not sit side by side',
      ).toBeLessThanOrEqual(right!.getBoundingClientRect().left);

      // Desktop opens the first routine; a phone's bare route is the list screen, so each width starts there.
      for (const width of [740, 700, 390, 320]) {
        await page.viewport(width, 800);
        viewport.setOverride('mobile');
        await router.navigateByUrl('/gardening/routines');
        await settle(fixture);

        left = root.querySelector<HTMLElement>('.gr-left');
        right = root.querySelector<HTMLElement>('.gr-right');
        expect(left, `${width}px: no .gr-left in the DOM`).not.toBeNull();
        expect(right, `${width}px: no .gr-right in the DOM`).not.toBeNull();
        expect(left!.getBoundingClientRect().width, `${width}px: routine list is not visible`).toBeGreaterThan(0);
        expect(right!.getBoundingClientRect().width, `${width}px: detail is visible on the bare route`).toBe(0);

        await router.navigateByUrl('/gardening/routines/nightly');
        await settle(fixture, 12);

        expect(left!.getBoundingClientRect().width, `${width}px: routine list remains visible after selection`).toBe(0);
        expect(right!.getBoundingClientRect().width, `${width}px: routine detail is not visible`).toBeGreaterThan(0);
        const back = root.querySelector<HTMLButtonElement>('[data-testid="gardening-routines-back"]');
        expect(back, `${width}px: no mobile Back control`).not.toBeNull();

        const layout = root.querySelector<HTMLElement>('.gr-layout')!;
        expect(
          layout.scrollWidth,
          `${width}px: layout overflows horizontally (${layout.scrollWidth} > ${layout.clientWidth})`,
        ).toBeLessThanOrEqual(layout.clientWidth);

        back!.click();
        await settle(fixture);
        expect(router.url).toBe('/gardening/routines');
      }
    } finally {
      viewport.setOverride('auto');
      root.remove();
      stub.restore();
      window.removeEventListener('error', onError);
      window.removeEventListener('unhandledrejection', onRejection);
    }

    expect(pageErrors, `page errors fired during the sweep: ${pageErrors.join('; ')}`).toEqual([]);
  });
});

describe('gardening routines page retired-marker shell sweep (web:shell-sweep)', () => {
  it.each([1280, 390, 320])('renders retired and blocked routine rows as red kit labels with no horizontal overflow at %ipx', async (width) => {
    await loadDesignTokens();
    const RETIRED_ROUTINE = { ...ROUTINE, routine_id: 'rtn_2', slug: 'weekly-audit', name: 'weekly-audit', retired: true };
    const BLOCKED_ROUTINE = { ...ROUTINE, routine_id: 'rtn_3', slug: 'unminted', name: 'unminted', graph_name: 'never-minted-graph' };
    const stub = stubHubClient({
      'GET /api/routines': () => [ROUTINE, RETIRED_ROUTINE, BLOCKED_ROUTINE],
      'GET /api/graphs': () => [EFFECTIVE_GRAPH_SUMMARY],
      'GET /api/graphs/{graph_id}': () => GRAPH_DETAIL,
      'GET /api/routines/{routine_id}/sweeps': () => SWEEPS,
      'GET /api/routines/{routine_id}/scopes': () => [ROUTINE.default_scope_slug],
      'GET /api/routines/trend': () => TREND,
      'GET /api/routines/proposal-counts': () => PROPOSAL_COUNTS,
      'GET /api/scopes': () => SCOPES,
      'GET /api/me': () => ME,
      'GET /api/runs': () => [],
    });
    await TestBed.configureTestingModule({
      imports: [TestRoutinesShellHost],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        provideRouter(routes),
      ],
    }).compileComponents();
    const viewport = TestBed.inject(ViewportService);
    viewport.setOverride('desktop');
    const fixture = TestBed.createComponent(TestRoutinesShellHost);
    await TestBed.inject(Router).navigateByUrl('/gardening/routines');
    await settle(fixture, 12);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(width, 800);
      await settle(fixture);

      const row = root.querySelector<HTMLElement>('[data-testid="gardening-routine-row-weekly-audit"]')!;
      expect(row, `${width}px: no retired routine row in the DOM`).not.toBeNull();
      expect(row.textContent).toContain('retired');
      const marker = row.querySelector<HTMLElement>('fleet-kit-badge .badge')!;
      expect(marker.textContent?.trim()).toBe('retired');
      expect(getComputedStyle(marker).color, `${width}px: retired marker is not the lifecycle red`).toBe(tokenColor('--red'));
      expect(getComputedStyle(marker).textTransform).toBe('uppercase');
      const blocked = root.querySelector<HTMLElement>('[data-testid="gardening-routine-row-unminted"] fleet-kit-badge .badge')!;
      expect(blocked.textContent?.trim()).toBe('blocked');
      expect(getComputedStyle(blocked).color, `${width}px: blocked marker is not the needs red`).toBe(tokenColor('--red'));
      const left = root.querySelector<HTMLElement>('.gr-left')!;
      expect(
        left.scrollWidth,
        `${width}px: routine list overflows horizontally (${left.scrollWidth} > ${left.clientWidth})`,
      ).toBeLessThanOrEqual(left.clientWidth);
    } finally {
      viewport.setOverride('auto');
      root.remove();
      stub.restore();
    }
  });
});

describe('gardening routines page independent-scroll shell sweep (web:shell-sweep)', () => {
  it('scrolls the left column and the right column separately above 720px, without dragging one along with the other', async () => {
    const MANY_ROUTINES = Array.from({ length: 30 }, (_, i) => ({
      ...ROUTINE,
      routine_id: `rtn_${i}`,
      name: `routine-${i}`,
      slug: `routine-${i}`,
    }));
    const MANY_MEASUREMENTS = Array.from({ length: 30 }, (_, i) =>
      gardenMeasurementReadingView({
        produced_at: `2026-01-${String((i % 28) + 1).padStart(2, '0')}T00:00:00Z`,
        measurement: `Measurement ${i} of a long-running sweep window.`,
      }),
    );
    const SWEEPS_LONG = { ...SWEEPS, measurements: MANY_MEASUREMENTS };

    const stub = stubHubClient({
      'GET /api/routines': () => MANY_ROUTINES,
      'GET /api/graphs': () => [EFFECTIVE_GRAPH_SUMMARY],
      'GET /api/graphs/{graph_id}': () => GRAPH_DETAIL,
      'GET /api/routines/{routine_id}/sweeps': (_request, { routine_id }) => (routine_id === 'rtn_0' ? SWEEPS_LONG : SWEEPS),
      'GET /api/routines/{routine_id}/scopes': () => [ROUTINE.default_scope_slug],
      'GET /api/routines/trend': () => TREND,
      'GET /api/routines/proposal-counts': () => PROPOSAL_COUNTS,
      'GET /api/scopes': () => SCOPES,
      'GET /api/me': () => ME,
      'GET /api/runs': () => [],
    });

    await TestBed.configureTestingModule({
      imports: [TestRoutinesShellHost],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        provideRouter(realDetailRoutes),
      ],
    }).compileComponents();
    TestBed.inject(ViewportService).setOverride('desktop');
    const fixture = TestBed.createComponent(TestRoutinesShellHost);
    await TestBed.inject(Router).navigateByUrl('/gardening/routines/routine-0');
    await settle(fixture, 12);

    const root = fixture.nativeElement as HTMLElement;
    // A bounded ancestor, standing in for the real app shell's own
    // height:100%/overflow:hidden chain (`app-shell.css`'s `.shell`) that this
    // container mounts under in production — without it, the grid's own row
    // never resolves a definite height to bound and scroll its columns against.
    root.style.cssText = 'display: flex; flex-direction: column; height: 700px; min-height: 0; overflow: hidden;';
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(1280, 800);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      const leftHost = root.querySelector<HTMLElement>('.gr-left')!;
      expect(leftHost, 'no .gr-left in the DOM').not.toBeNull();
      // `.gr-left` is `<fleet-kit-panel>` itself, and `bodyScroll` defaults true
      // (`kit-panel.ts`'s own doc comment) — the panel's *own* `.p-body` is the
      // real scroller once `.gr-left`'s `min-height: 0` lets the kit's list pane bound the panel,
      // not `.gr-left`'s outer box, which the header row keeps just tall
      // enough for header + clipped body to exactly fill.
      const left = leftHost.querySelector<HTMLElement>(':scope > .p-body') ?? leftHost;
      // `.gr-right` is the one real scroller on this side; the panels' own
      // `.p-body`s are asserted below not to open a scrollport.
      const right = root.querySelector<HTMLElement>('.gr-right')!;
      expect(right, 'no .gr-right in the DOM').not.toBeNull();
      const rightHost = right;

      // The other half of that contract: a panel body that opened its own
      // scrollport would take the drag away from the column above.
      for (const body of right.querySelectorAll<HTMLElement>('.p-body')) {
        expect(
          getComputedStyle(body).overflowY,
          'a panel body opened its own scrollport, stealing the drag from the column',
        ).not.toBe('auto');
      }

      expect(
        rightHost.getBoundingClientRect().bottom,
        `the right column grows past its own bounded box (bottom ${rightHost.getBoundingClientRect().bottom}px)`,
      ).toBeLessThanOrEqual(root.getBoundingClientRect().bottom + 1);
      expect(
        left.scrollHeight,
        `the 30-routine list never overflows its own box (${left.scrollHeight} <= ${left.clientHeight})`,
      ).toBeGreaterThan(left.clientHeight);
      expect(
        right.scrollHeight,
        `the right column never overflows its own box (${right.scrollHeight} <= ${right.clientHeight})`,
      ).toBeGreaterThan(right.clientHeight);

      left.scrollTop = left.scrollHeight;
      const leftScrollTop = left.scrollTop;
      expect(leftScrollTop, 'the left column is clipped, not scrollable').toBeGreaterThan(0);
      expect(right.scrollTop, 'scrolling the left column moved the right column along with it').toBe(0);

      right.scrollTop = right.scrollHeight;
      expect(right.scrollTop, 'the right column is clipped, not scrollable').toBeGreaterThan(0);
      expect(
        left.scrollTop,
        'scrolling the right column moved the left column back off where the operator left it',
      ).toBe(leftScrollTop);
    } finally {
      root.remove();
      stub.restore();
    }
  });
});

/** One project-marked and one unmarked row of {@link FleetRoutineList}, mounted bare: on All with several projects the marked
 * row carries its project's labelled swatch and its tint, the unmarked row neither, and neither overflows. */
describe('gardening routine list project marker shell sweep (web:shell-sweep)', () => {
  it.each([1280, 390, 320])('draws the project swatch and tint on a marked row only, with no overflow, at %ipx', async (width) => {
    await TestBed.configureTestingModule({
      imports: [FleetRoutineList],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
    const fixture = TestBed.createComponent(FleetRoutineList);
    fixture.componentRef.setInput('rows', [
        { key: 'alpha/nightly', routineId: 'rtn_a', slug: 'nightly', name: 'Nightly sweep', graphName: 'garden-routine', blocked: false, retired: false, kept: true, project: { color: '#336699', name: 'Platform engineering' } },
        { key: 'beta/weekly', routineId: 'rtn_b', slug: 'weekly', name: 'A weekly routine with a long name that must wrap inside its row', graphName: 'garden-routine', blocked: true, retired: true, kept: false },
      ] satisfies readonly RoutineListRowVm[]);
    fixture.componentRef.setInput('state', 'ready');
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    try {
      await page.viewport(width, 900);
      await fixture.whenStable();
      const marked = root.querySelector<HTMLElement>('[data-testid="gardening-routine-row-alpha/nightly"]')!;
      const plain = root.querySelector<HTMLElement>('[data-testid="gardening-routine-row-beta/weekly"]')!;
      const swatch = marked.querySelector<HTMLElement>('fleet-kit-swatch [role="img"]')!;
      expect(swatch.getAttribute('aria-label')).toBe('Platform engineering');
      expect(swatch.getAttribute('title')).toBe('Platform engineering');
      expect(swatch.getBoundingClientRect().width).toBeGreaterThan(0);
      expect(plain.querySelector('fleet-kit-swatch')).toBeNull();
      expect(marked.classList.contains('tinted')).toBe(true);
      expect(plain.classList.contains('tinted')).toBe(false);
      expect(getComputedStyle(marked.querySelector('.row')!).backgroundColor).not.toBe(
        getComputedStyle(plain.querySelector('.row')!).backgroundColor,
      );
      for (const row of [marked, plain]) {
        expect(row.scrollWidth, `a row overflows at ${width}px`).toBeLessThanOrEqual(row.clientWidth);
      }
      expect(swatch.getBoundingClientRect().right).toBeLessThanOrEqual(marked.getBoundingClientRect().right);
    } finally {
      root.remove();
      await page.viewport(1280, 800);
    }
  });
});

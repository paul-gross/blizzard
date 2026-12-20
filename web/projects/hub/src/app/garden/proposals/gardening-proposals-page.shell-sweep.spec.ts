import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter, Router, RouterOutlet, type Routes } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { ViewportService } from 'fleet/viewport';
import {
  gardenEvidenceFindingView,
  gardenProposalsPageView,
  gardenProposalView,
  OPERATOR_ME_RESPONSE,
  gardenRoutineView,
  projectView,
  settle,
  stubHubClient,
} from 'fleet/testing';
import { page } from 'vitest/browser';

import { GardeningProposalDetail } from './gardening-proposal-detail';
import { GardeningProposalsPage } from './gardening-proposals-page';
import { FleetProposalPanel, type ProposalClosureVm, type ProposalPanelVm } from './proposal-panel';

/**
 * The garden proposal docket's `.gp-layout` two-column split — the page's
 * `fleet-kit-master-detail` host, with the page's own slot sizing
 * (`gardening-proposals-page.css`) — a real-Chromium proof that the kit's row layout
 * and viewport-driven drill-down turn it into a mobile list/detail drill-down (`bzh:narrow-viewport-tier-rule`): jsdom parses the CSS
 * without ever evaluating it, and gardening sits in the hub's mobile bottom tab
 * bar, so the narrow width is load-bearing, not incidental.
 *
 * Excluded from the default `ng test hub` run (`angular.json`'s `test.exclude`) —
 * run it via `npm run shell-sweep` (`web/scripts/shell-sweep.js`).
 *
 * Also proves the detail panel's own evidence rows (`proposal-panel.css`'s
 * `.pp-finding-locus`) wrap a long, unbroken locus rather than widening the panel
 * past its column at 390/320px — a real CSS layout claim jsdom cannot make — and
 * that above 720px the list and panel genuinely scroll independently rather than
 * as one shared unit (`gardening-page.css`'s own per-column split).
 */
const PROPOSAL = gardenProposalView({
  proposal_id: 'gp_1',
  class: 'fix-the-source',
  title: 'Author a docstring standard covering change-history narration in module docstrings',
  body: 'Seventeen modules narrate their own change history in the docstring rather than stating the contract.',
  created_at: '2026-01-01T00:00:00Z',
  findings: ['fin_1'],
});

const FINDING = gardenEvidenceFindingView({
  finding_id: 'fin_1',
  locus: 'src/winter_fleet/hub/store/internal/a-rather-long-module-path/invoice_ledger_reconciliation.py:142',
  summary: 'Module docstring narrates the change history rather than stating the contract.',
});

/** Stub the docket's reads over `proposals`, citing {@link FINDING}. */
function stubDocket(proposals: ReturnType<typeof gardenProposalView>[]) {
  return stubHubClient({
    'GET /api/me': () => OPERATOR_ME_RESPONSE,
    'GET /api/routines': () => [],
    'GET /api/garden-proposals': () => gardenProposalsPageView({ proposals }),
    'GET /api/findings/{finding_id}': () => FINDING,
  });
}

/**
 * Stands in for `GardeningPage`'s own shell around the tab — `gardening-page.css`'s
 * `:host` flex column and its `.body` outlet wrapper, reproduced here so the height
 * chain the columns resolve against is the real one. The tab is mounted through the
 * real router because the docket and its detail are a parent/child route pair now
 * (`app.routes.ts`); a stubbed `ActivatedRoute` would leave the panel column empty
 * and there would be no second column to lay out.
 */
@Component({
  selector: 'app-test-proposals-shell-host',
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
class TestProposalsShellHost {}

@Component({
  selector: 'app-test-proposal-detail',
  template: '<span data-testid="proposal-detail-stub"></span>',
})
class TestProposalDetail {}

const routes: Routes = [
  {
    path: 'gardening/proposals',
    component: GardeningProposalsPage,
    children: [
      { path: '', component: TestProposalDetail },
      { path: ':proposalId', component: TestProposalDetail },
    ],
  },
];

const realDetailRoutes: Routes = [
  {
    path: 'gardening/proposals',
    component: GardeningProposalsPage,
    children: [
      { path: '', component: GardeningProposalDetail },
      { path: ':proposalId', component: GardeningProposalDetail },
    ],
  },
];

async function render() {
  const stub = stubDocket([PROPOSAL]);
  await TestBed.configureTestingModule({
    imports: [TestProposalsShellHost],
    providers: [
      provideZonelessChangeDetection(),
      provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
      provideRouter(routes),
    ],
  }).compileComponents();
  const viewport = TestBed.inject(ViewportService);
  viewport.setOverride('desktop');
  const fixture = TestBed.createComponent(TestProposalsShellHost);
  const router = TestBed.inject(Router);
  await router.navigateByUrl('/gardening/proposals');
  await settle(fixture, 8);
  return { fixture, router, stub, viewport };
}

describe('gardening proposals page layout shell sweep (web:shell-sweep)', () => {
  it.each([1280, 390, 320])('divides and bounds multiple evidence rows at %ipx', async (width) => {
    await page.viewport(width, 900);
    await TestBed.configureTestingModule({
      imports: [FleetProposalPanel],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
    const fixture = TestBed.createComponent(FleetProposalPanel);
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('evidenceState', 'ready');
    fixture.componentRef.setInput('vm', {
      proposalId: 'gp_1', origin: { kind: 'operator', createdBy: 'operator', routineName: null },
      proposalClass: 'fix-the-source', title: 'Proposal', body: 'Case', createdAt: '2026-01-01T00:00:00Z',
      hasFindings: true, closure: null,
    });
    fixture.componentRef.setInput('evidence', ['fin_1', 'fin_2'].map((findingId) => ({
      findingId, locus: 'src/a/long/path/to/a-finding.ts:123', summary: 'Evidence summary',
      state: 'live', exit: null, workItem: null, pending: false,
    })));
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    try {
      const items = root.querySelectorAll<HTMLElement>('fleet-kit-divided-list.evidence-list > ul > li');
      expect(items).toHaveLength(2);
      for (const [index, item] of [...items].entries()) {
        expect(getComputedStyle(item).borderTopWidth).toBe(index === 0 ? '0px' : '1px');
        expect(getComputedStyle(item).borderBottomWidth).toBe('0px');
        expect(item.getBoundingClientRect().right).toBeLessThanOrEqual(root.getBoundingClientRect().right + 1);
      }
      expect(root.scrollWidth).toBeLessThanOrEqual(root.clientWidth);
    } finally {
      root.remove();
    }
  });
  it.each([1280, 390])('renders every closure date in the metadata role at %ipx', async (width) => {
    await TestBed.configureTestingModule({
      imports: [FleetProposalPanel],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
    const fixture = TestBed.createComponent(FleetProposalPanel);
    const base: ProposalPanelVm = {
      proposalId: 'gp_1', origin: { kind: 'operator', createdBy: 'operator', routineName: null },
      proposalClass: 'fix-the-source', title: 'Proposal', body: 'Case', createdAt: '2026-01-01T00:00:00Z',
      hasFindings: false, closure: null,
    };
    const common = { closedBy: 'operator', closedAt: '2026-01-02T00:00:00Z', reason: null };
    const closures: [string, ProposalClosureVm][] = [
      ['passed', { ...common, kind: 'passed' }],
      ['unlisted', { ...common, kind: 'unlisted', raw: 'other' }],
      ['accepted-minted', { ...common, kind: 'accepted', workItem: { label: 'Issue', webUrl: 'https://example.com' } }],
      ['accepted-declined', { ...common, kind: 'accepted', workItem: null }],
    ];
    const root = fixture.nativeElement as HTMLElement;
    root.style.setProperty('--c-body', 'rgb(1, 2, 3)');
    root.style.setProperty('--c-meta', 'rgb(4, 5, 6)');
    root.style.setProperty('--c-meta-dim', 'rgb(7, 8, 9)');
    document.body.appendChild(root);
    fixture.componentRef.setInput('state', 'ready');
    try {
      await page.viewport(width, 900);
      for (const [kind, closure] of closures) {
        fixture.componentRef.setInput('vm', { ...base, closure });
        await fixture.whenStable();
        const section = root.querySelector<HTMLElement>(`[data-testid="gardening-proposal-closure-${kind}"]`)!;
        const date = section.querySelector<HTMLElement>('fleet-when')!;
        expect(date.textContent?.trim()).toBeTruthy();
        expect(getComputedStyle(date).color).toBe('rgb(4, 5, 6)');
        expect(getComputedStyle(section.querySelector('p')!).color).toBe(
          kind === 'unlisted' ? 'rgb(7, 8, 9)' : 'rgb(1, 2, 3)',
        );
      }
    } finally {
      root.remove();
      await page.viewport(1280, 800);
    }
  });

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

      let list = root.querySelector<HTMLElement>('.gp-list');
      let panel = root.querySelector<HTMLElement>('.gp-panel');
      expect(list, '1280px: no .gp-list in the DOM').not.toBeNull();
      expect(panel, '1280px: no .gp-panel in the DOM').not.toBeNull();
      expect(list!.getBoundingClientRect().top).toBe(panel!.getBoundingClientRect().top);
      expect(
        list!.getBoundingClientRect().right,
        '1280px: list and panel do not sit side by side',
      ).toBeLessThanOrEqual(panel!.getBoundingClientRect().left);

      for (const width of [740, 700, 390, 320]) {
        await page.viewport(width, 800);
        viewport.setOverride('mobile');
        await router.navigateByUrl('/gardening/proposals');
        await settle(fixture, 8);

        list = root.querySelector<HTMLElement>('.gp-list');
        panel = root.querySelector<HTMLElement>('.gp-panel');
        expect(list, `${width}px: no .gp-list in the DOM`).not.toBeNull();
        expect(panel, `${width}px: no .gp-panel in the DOM`).not.toBeNull();
        expect(list!.getBoundingClientRect().width, `${width}px: proposal list is not visible`).toBeGreaterThan(0);
        expect(panel!.getBoundingClientRect().width, `${width}px: detail is visible on the bare route`).toBe(0);

        await router.navigateByUrl('/gardening/proposals/gp_1');
        await settle(fixture, 8);

        expect(list!.getBoundingClientRect().width, `${width}px: proposal list remains visible after selection`).toBe(0);
        expect(panel!.getBoundingClientRect().width, `${width}px: proposal detail is not visible`).toBeGreaterThan(0);
        const back = root.querySelector<HTMLButtonElement>('[data-testid="gardening-proposals-back"]');
        expect(back, `${width}px: no mobile Back control`).not.toBeNull();
        expect(back!.checkVisibility(), `${width}px: the mobile Back control is not visible`).toBe(true);

        const layout = root.querySelector<HTMLElement>('.gp-layout')!;
        expect(
          layout.scrollWidth,
          `${width}px: layout overflows horizontally (${layout.scrollWidth} > ${layout.clientWidth})`,
        ).toBeLessThanOrEqual(layout.clientWidth);

        back!.click();
        await settle(fixture);
        expect(router.url).toBe('/gardening/proposals');
      }
    } finally {
      root.remove();
      stub.restore();
      window.removeEventListener('error', onError);
      window.removeEventListener('unhandledrejection', onRejection);
    }

    expect(pageErrors, `page errors fired during the sweep: ${pageErrors.join('; ')}`).toEqual([]);
  });
});

describe('gardening proposals page independent-scroll shell sweep (web:shell-sweep)', () => {
  it('scrolls the list and the panel separately above 720px, without dragging one along with the other', async () => {
    const MANY_PROPOSALS = Array.from({ length: 30 }, (_, i) => ({
      ...PROPOSAL,
      proposal_id: `gp_${i}`,
      title: `${PROPOSAL.title} (${i})`,
    }));
    const LONG_BODY = Array.from({ length: 400 }, (_, i) => `Paragraph ${i} of a long proposal case.`).join(' ');

    const stub = stubDocket([{ ...MANY_PROPOSALS[0], body: LONG_BODY }, ...MANY_PROPOSALS.slice(1)]);

    await TestBed.configureTestingModule({
      imports: [TestProposalsShellHost],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        provideRouter(realDetailRoutes),
      ],
    }).compileComponents();
    const viewport = TestBed.inject(ViewportService);
    viewport.setOverride('desktop');
    const fixture = TestBed.createComponent(TestProposalsShellHost);
    await TestBed.inject(Router).navigateByUrl('/gardening/proposals');
    await settle(fixture, 8);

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

      const list = root.querySelector<HTMLElement>('.gp-list')!;
      const panel = root.querySelector<HTMLElement>('.gp-panel')!;
      expect(list, 'no .gp-list in the DOM').not.toBeNull();
      expect(panel, 'no .gp-panel in the DOM').not.toBeNull();

      expect(
        list.scrollHeight,
        `the 30-proposal list never overflows its own box (${list.scrollHeight} <= ${list.clientHeight})`,
      ).toBeGreaterThan(list.clientHeight);
      expect(
        panel.scrollHeight,
        `the long proposal body never overflows the panel's own box (${panel.scrollHeight} <= ${panel.clientHeight})`,
      ).toBeGreaterThan(panel.clientHeight);

      list.scrollTop = list.scrollHeight;
      const listScrollTop = list.scrollTop;
      expect(listScrollTop, 'the list is clipped, not scrollable').toBeGreaterThan(0);
      expect(panel.scrollTop, 'scrolling the list moved the panel along with it').toBe(0);

      panel.scrollTop = panel.scrollHeight;
      expect(panel.scrollTop, 'the panel is clipped, not scrollable').toBeGreaterThan(0);
      expect(
        list.scrollTop,
        'scrolling the panel moved the list back off where the operator left it',
      ).toBe(listScrollTop);

      await page.viewport(390, 800);
      viewport.setOverride('mobile');
      await settle(fixture);

      const locus = root.querySelector<HTMLElement>('.pp-finding-locus');
      expect(locus, '390px: no evidence row rendered in the panel').not.toBeNull();
      expect(locus!.scrollWidth, '390px: the evidence locus overflows instead of wrapping').toBeLessThanOrEqual(
        panel.clientWidth,
      );
    } finally {
      await page.viewport(1280, 800);
      viewport.setOverride('auto');
      root.remove();
      stub.restore();
    }
  });
});

/**
 * A proposal citing zero findings withholds the whole Evidence section rather than
 * a stuck spinner or a spurious empty state — a real-Chromium proof that the missing
 * section never widens `.gp-layout` past its column at a narrow width, the same
 * overflow claim the layout sweep above makes for a proposal that does cite findings.
 */
describe('gardening proposals page no-findings evidence gating (web:shell-sweep)', () => {
  it('withholds the Evidence section for a proposal that cites no findings, without breaking the narrow layout', async () => {
    const NO_FINDINGS_PROPOSAL = { ...PROPOSAL, proposal_id: 'gp_none', findings: [], closure: null };
    const stub = stubDocket([PROPOSAL, NO_FINDINGS_PROPOSAL]);

    await TestBed.configureTestingModule({
      imports: [TestProposalsShellHost],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        provideRouter(realDetailRoutes),
      ],
    }).compileComponents();
    const viewport = TestBed.inject(ViewportService);
    viewport.setOverride('mobile');
    const fixture = TestBed.createComponent(TestProposalsShellHost);
    const router = TestBed.inject(Router);
    await router.navigateByUrl('/gardening/proposals/gp_none');
    await settle(fixture, 8);

    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(390, 800);
      await settle(fixture);

      expect(root.querySelector('[data-testid="gardening-proposal-evidence"]')).toBeNull();

      const layout = root.querySelector<HTMLElement>('.gp-layout')!;
      expect(
        layout.scrollWidth,
        `layout overflows horizontally (${layout.scrollWidth} > ${layout.clientWidth})`,
      ).toBeLessThanOrEqual(layout.clientWidth);
    } finally {
      viewport.setOverride('auto');
      root.remove();
      stub.restore();
    }
  });
});

const MARKED_PROJECTS = [
  projectView({ project_id: 'proj_a', slug: 'alpha', name: 'Alpha', color: '#336699' }),
  projectView({ project_id: 'proj_b', slug: 'beta', name: 'Beta', color: '#993366' }),
];
const ownedBy = (id: 'proj_a' | 'proj_b') => ({
  project_id: id,
  project_slug: id === 'proj_a' ? 'alpha' : 'beta',
  project_name: id === 'proj_a' ? 'Alpha' : 'Beta',
});
const MARKED_PROPOSALS = (['proj_a', 'proj_b'] as const).map((id) =>
  gardenProposalView({
    proposal_id: `gp_${id}`,
    title: `Fix the docstrings of ${id}`,
    routine_name: 'nightly',
    created_at: '2026-01-01T00:00:00Z',
    ...ownedBy(id),
  }),
);

async function renderMarked(projects: typeof MARKED_PROJECTS) {
  const stub = stubHubClient({
    'GET /api/me': () => OPERATOR_ME_RESPONSE,
    'GET /api/projects': () => ({ projects }),
    'GET /api/routines': () =>
      projects.map((project) =>
        gardenRoutineView({
          routine_id: `rtn_${project.project_id}`,
          name: 'nightly',
          slug: 'nightly',
          ...ownedBy(project.project_id as 'proj_a' | 'proj_b'),
        }),
      ),
    'GET /api/garden-proposals': () => gardenProposalsPageView({ proposals: MARKED_PROPOSALS }),
  });
  await TestBed.configureTestingModule({
    imports: [TestProposalsShellHost],
    providers: [
      provideZonelessChangeDetection(),
      provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
      provideRouter(realDetailRoutes),
    ],
  }).compileComponents();
  const viewport = TestBed.inject(ViewportService);
  viewport.setOverride('desktop');
  const fixture = TestBed.createComponent(TestProposalsShellHost);
  const router = TestBed.inject(Router);
  await router.navigateByUrl('/gardening/proposals/gp_proj_b');
  await settle(fixture, 12);
  return { fixture, stub };
}

describe('gardening proposals project markers shell sweep (web:shell-sweep)', () => {
  it.each([1280, 390])(
    'marks each proposal row, the open proposal\'s header, and the routine filter options with their project, at %ipx',
    async (width) => {
      const { fixture, stub } = await renderMarked(MARKED_PROJECTS);
      const root = fixture.nativeElement as HTMLElement;
      document.body.appendChild(root);
      const labelOf = (scope: ParentNode): (string | null)[] =>
        [...scope.querySelectorAll('fleet-kit-swatch [role="img"]')].map((img) => img.getAttribute('aria-label'));
      try {
        await page.viewport(width, 900);
        await settle(fixture, 12);

        for (const [id, project] of [['gp_proj_a', 'Alpha'], ['gp_proj_b', 'Beta']]) {
          const row = root.querySelector<HTMLElement>(`[data-testid="gardening-proposal-row-${id}"]`)!;
          expect(row, `${id} row is not rendered`).not.toBeNull();
          expect(labelOf(row)).toEqual([project]);
          expect(row.classList.contains('tinted')).toBe(true);
          expect(row.scrollWidth, `${id} row overflows at ${width}px`).toBeLessThanOrEqual(row.clientWidth);
          // The swatch sits inline in the title: level with its first glyph, ahead of it with a gap.
          const title = row.querySelector<HTMLElement>('.pl-title')!;
          const swatchEl = row.querySelector<HTMLElement>('fleet-kit-swatch [role="img"]')!;
          expect(title.contains(swatchEl), `${id} swatch is not inline in the title`).toBe(true);
          const swatchBox = swatchEl.getBoundingClientRect();
          const glyph = firstGlyphBox(title);
          expect(Math.abs((swatchBox.top + swatchBox.bottom) / 2 - (glyph.top + glyph.bottom) / 2), `${id} swatch is not on the first line`).toBeLessThan(glyph.height / 2);
          expect(glyph.left - swatchBox.right, `${id} swatch has no gap`).toBeGreaterThanOrEqual(4);
        }

        // The open proposal's own header names its project.
        const header = root.querySelector<HTMLElement>('[data-testid="gardening-proposal-case"]')!;
        expect(header, 'the proposal header is not rendered').not.toBeNull();
        expect(labelOf(header)).toEqual(['Beta']);
        expect(header.scrollWidth).toBeLessThanOrEqual(header.clientWidth);
        // A gap separates the header's swatch from the title.
        const hdrSwatch = header.querySelector<HTMLElement>('fleet-kit-swatch [role="img"]')!.getBoundingClientRect();
        const title = header.querySelector<HTMLElement>('h3')!.getBoundingClientRect();
        expect(title.left - hdrSwatch.right, 'no gap between header swatch and title').toBeGreaterThanOrEqual(4);

        // The routine filter's options carry their project's swatch.
        root.querySelector<HTMLButtonElement>('[data-testid="gardening-proposal-routine-filter"]')!.click();
        await settle(fixture);
        const popup = document.body.querySelector('.popup')!;
        expect(labelOf(popup)).toEqual(['Alpha', 'Beta']);
      } finally {
        root.remove();
        stub.restore();
        await page.viewport(1280, 800);
      }
    },
  );

  it('draws no marker on a tenant with one project', async () => {
    const { fixture, stub } = await renderMarked(MARKED_PROJECTS.slice(0, 1));
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    try {
      await settle(fixture, 12);
      expect(root.querySelector('[data-testid="gardening-proposal-case"]')).not.toBeNull();
      expect(root.querySelector('fleet-kit-swatch')).toBeNull();
      expect(root.querySelector('.tinted')).toBeNull();
    } finally {
      root.remove();
      stub.restore();
    }
  });
});

/** The box of the first visible character in `el`'s own text, after any inline marker. */
function firstGlyphBox(el: HTMLElement): DOMRect {
  const text = [...el.childNodes].find((n) => n.nodeType === Node.TEXT_NODE && /\S/.test(n.textContent ?? ''))!;
  const at = text.textContent!.search(/\S/);
  const range = document.createRange();
  range.setStart(text, at);
  range.setEnd(text, at + 1);
  return range.getBoundingClientRect();
}

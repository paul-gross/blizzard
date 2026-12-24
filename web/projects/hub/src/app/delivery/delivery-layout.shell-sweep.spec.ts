import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter, Router, RouterOutlet } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { commands, page, userEvent } from 'vitest/browser';

import { FLEET_CLOCK, formatAbsolute } from 'fleet/core';
import { bounceView, chunkDetail, domainBounce, domainChunkDetail, chunkSummary, FIXTURE_NOW, fixtureInstant, prView, settle, stubHubClient } from 'fleet/testing';
import { DeliveryPage } from './delivery-page';
import { DeliveryChunkPage } from './delivery-chunk-page';
import { DeliveryGlanceView } from './delivery-glance-view';
import { DeliveryChunk } from './delivery-chunk';
import { DeliveryDrawerView } from './delivery-drawer-view';
import { deliveryChunk } from './delivery.builders';
import { deliveryList } from './delivery.model';

const FAILURE = 'GitHub answered 403: API rate limit exceeded for installation, retry after the window resets';

describe('Delivery failed work line shell sweep (web:shell-sweep)', () => {
  for (const width of [390, 320]) {
    it(`keeps a failed work line inside its card and row at ${width}px`, async () => {
      await page.viewport(width, 800);
      TestBed.resetTestingModule();
      const tokens = document.createElement('style');
      tokens.textContent = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
      document.head.appendChild(tokens);
      await TestBed.configureTestingModule({
        imports: [DeliveryGlanceView, DeliveryChunk],
        providers: [provideZonelessChangeDetection(), provideRouter([])],
      }).compileComponents();
      const lines = [{ label: 'blizzard#2548', title: null, failure: FAILURE }];
      const glance = TestBed.createComponent(DeliveryGlanceView);
      const built = deliveryList({
        chunks: [deliveryChunk({ chunk_id: deliveryId, laneStatus: 'needs_human', bounce_count: 1, latest_bounce: domainBounce({ cause: 'poll-timeout', envelope: '{}', recorded_at: fixtureInstant(-60) }) })],
        flows: [], repositories: [], facts: new Map(), workItems: new Map(), projectColors: null, runnerHosts: new Map(), now: FIXTURE_NOW,
      });
      glance.componentRef.setInput('state', 'ready');
      glance.componentRef.setInput('list', { ...built, delivering: built.delivering.map((row) => ({ ...row, chunk: { ...row.chunk, lines, titlesPending: false } })) });
      glance.componentRef.setInput('now', FIXTURE_NOW);
      const chunk = TestBed.createComponent(DeliveryChunk);
      chunk.componentRef.setInput('ref', { chunkId: deliveryId, shortId: 'C-FAIL', lines, titlesPending: false, tint: null, projectName: null });
      const glanceRoot = glance.nativeElement as HTMLElement;
      const chunkRoot = chunk.nativeElement as HTMLElement;
      document.body.append(glanceRoot, chunkRoot);
      try {
        await glance.whenStable();
        await chunk.whenStable();
        await new Promise((resolve) => requestAnimationFrame(resolve));
        const card = glanceRoot.querySelector<HTMLElement>('[data-testid="delivery-card"]')!;
        for (const [container, name] of [[card, 'card'], [chunkRoot.querySelector<HTMLElement>('[data-testid="delivery-chunk"]')!, 'row']] as const) {
          const title = container.querySelector<HTMLElement>('.title')!;
          expect(title.textContent?.trim()).toBe('Failed to reach the forge');
          const rect = title.getBoundingClientRect();
          const bounds = container.getBoundingClientRect();
          expect(rect.height, `${width}px: the failed line did not render in the ${name}`).toBeGreaterThan(0);
          expect(rect.left, `${width}px: the failed line starts outside the ${name}`).toBeGreaterThanOrEqual(bounds.left - 0.5);
          expect(rect.right, `${width}px: the failed line overflows the ${name}`).toBeLessThanOrEqual(bounds.right + 0.5);
        }
        expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(width);
      } finally {
        glanceRoot.remove();
        chunkRoot.remove();
        tokens.remove();
      }
    });
  }
});

describe('Delivery partly landed card shell sweep (web:shell-sweep)', () => {
  for (const width of [390, 320]) {
    it(`shows a partly landed card's count and its remaining repo's bounce in full at ${width}px`, async () => {
      await page.viewport(width, 800);
      TestBed.resetTestingModule();
      const tokens = document.createElement('style');
      tokens.textContent = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
      document.head.appendChild(tokens);
      await TestBed.configureTestingModule({
        imports: [DeliveryGlanceView],
        providers: [provideZonelessChangeDetection(), provideRouter([])],
      }).compileComponents();
      const glance = TestBed.createComponent(DeliveryGlanceView);
      glance.componentRef.setInput('state', 'ready');
      glance.componentRef.setInput('list', deliveryList({
        chunks: [deliveryChunk({
          chunk_id: deliveryId,
          laneStatus: 'needs_human',
          landed: true,
          landed_count: 2,
          landing_total: 3,
          bounce_count: 1,
          latest_bounce: domainBounce({ cause: 'poll-timeout', envelope: '{}', recorded_at: fixtureInstant(-60) }),
        })],
        flows: [], repositories: [], facts: new Map(), workItems: new Map(), projectColors: null, runnerHosts: new Map(), now: FIXTURE_NOW,
      }));
      glance.componentRef.setInput('now', FIXTURE_NOW);
      const root = glance.nativeElement as HTMLElement;
      document.body.append(root);
      try {
        await glance.whenStable();
        await new Promise((resolve) => requestAnimationFrame(resolve));
        const card = root.querySelector<HTMLElement>('[data-testid="delivery-card"]')!;
        const stage = card.querySelector<HTMLElement>('.stage')!;
        expect(stage.textContent?.trim()).toMatch(/^partly landed 2 of 3 · \S/);
        expect(stage.scrollWidth, `${width}px: the stage label is cut`).toBeLessThanOrEqual(stage.clientWidth + 0.5);
        const rect = stage.getBoundingClientRect();
        const bounds = card.getBoundingClientRect();
        expect(rect.right, `${width}px: the stage label overflows the card`).toBeLessThanOrEqual(bounds.right + 0.5);
        expect(rect.bottom, `${width}px: the stage label overflows the card`).toBeLessThanOrEqual(bounds.bottom + 0.5);
        expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(width);
      } finally {
        root.remove();
        tokens.remove();
      }
    });
  }
});

/** The app shell bounds and clips the routed page; neither route may grow it to fit its history. */
@Component({
  selector: 'app-test-delivery-shell',
  imports: [RouterOutlet],
  template: '<router-outlet />',
  styles: `
    :host { display: flex; flex-direction: column; height: 600px; min-height: 0; overflow: hidden; }
    router-outlet { display: none; }
  `,
})
class TestDeliveryShell {}

const deliveryId = 'ch_delivery_scroll';
const deliveryPrs = Array.from({ length: 16 }, (_, index) => prView({
  repo: `org/repository-${index}`, number: index + 1, url: `https://example.test/repository-${index}/pull/${index + 1}`,
}));
const deliveryBounces = Array.from({ length: 60 }, (_, index) => bounceView({
  cause: 'failure', recorded_at: fixtureInstant(-(index + 1) * 60),
  envelope: JSON.stringify({ cause: 'failure', detail: `Delivery diagnostic ${index}: repository checks failed.` }),
}));

@Component({
  selector: 'app-test-delivery-glance-page',
  imports: [DeliveryGlanceView],
  template: '<app-delivery-glance-view state="ready" [list]="list" [now]="now" />',
})
class TestDeliveryGlancePage {
  readonly now = FIXTURE_NOW;
  readonly list = deliveryList({
    chunks: [deliveryChunk({
      chunk_id: deliveryId, laneStatus: 'needs_human', bounce_count: 1,
      latest_bounce: domainBounce({ cause: 'poll-timeout', envelope: '{}', recorded_at: fixtureInstant(-60) }),
    })],
    flows: [], repositories: [], facts: new Map(), workItems: new Map(), projectColors: null, runnerHosts: new Map(), now: FIXTURE_NOW,
  });
}

describe('Delivery glance diagnostic hit target shell sweep (web:shell-sweep)', () => {
  for (const width of [390, 320]) {
    it(`exposes the full diagnostic on the actual stage hit target and navigates normally at ${width}px`, async () => {
      await page.viewport(width, 800);
      TestBed.resetTestingModule();
      const tokens = document.createElement('style');
      tokens.textContent = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
      document.head.appendChild(tokens);
      const stub = stubHubClient({
        'GET /api/flows': () => ({ flows: [] }),
        'GET /api/repositories': () => ({ repositories: [] }),
        'GET /api/chunks/{chunk_id}': () => chunkDetail({
          chunk_id: deliveryId, graph_id: 'gr_build', status: 'needs_human', history: [],
          bounces: [bounceView({ cause: 'poll-timeout', envelope: '{}', recorded_at: fixtureInstant(-60) })],
        }),
      });
      const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      await TestBed.configureTestingModule({
        imports: [TestDeliveryShell],
        providers: [
          provideZonelessChangeDetection(), provideTanStackQuery(queryClient),
          provideRouter([
            { path: 'delivery/chunk/:chunkId', component: DeliveryChunkPage },
            { path: 'delivery', component: TestDeliveryGlancePage },
          ]),
          { provide: FLEET_CLOCK, useValue: () => FIXTURE_NOW },
        ],
      }).compileComponents();
      const fixture = TestBed.createComponent(TestDeliveryShell);
      const root = fixture.nativeElement as HTMLElement;
      document.body.appendChild(root);
      try {
        const router = TestBed.inject(Router);
        await router.navigateByUrl('/delivery');
        await settle(fixture, 12);
        await new Promise((resolve) => requestAnimationFrame(resolve));
        const cards = root.querySelectorAll('[data-testid="delivery-card"]');
        expect(cards).toHaveLength(1);
        const stage = cards[0].querySelector<HTMLElement>('.stage')!;
        expect(stage.textContent?.trim()).toBe('timed out');
        const rect = stage.getBoundingClientRect();
        expect(rect.width).toBeGreaterThan(0);
        expect(rect.height).toBeGreaterThan(0);
        const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
        const anchor = cards[0].querySelector<HTMLAnchorElement>('a.hit')!;
        expect(hit, 'the stage center must hit the navigable card link').toBe(anchor);
        expect(anchor.title).toBe(`poll-timeout\n${formatAbsolute(fixtureInstant(-60))}`);
        expect(anchor.getAttribute('href')).toBe(`/delivery/chunk/${deliveryId}`);
        expect(stage.getAttribute('title')).toBeNull();
        await userEvent.hover(anchor);
        await userEvent.click(anchor);
        await settle(fixture, 12);
        expect(router.url).toBe(`/delivery/chunk/${deliveryId}`);
        expect(root.querySelector('[data-testid="delivery-chunk-page"]')).not.toBeNull();
        const diagnostic = root.querySelector('.compact-bounce');
        expect(diagnostic?.getAttribute('title')).toBe('poll-timeout');
        expect(diagnostic?.querySelector('.detail')?.textContent).toBe('bounced · timed out');
      } finally {
        fixture.destroy();
        root.remove();
        queryClient.clear();
        stub.restore();
        tokens.remove();
      }
    });
  }
});

describe('Delivery desktop diagnostic hit target shell sweep (web:shell-sweep)', () => {
  it('exposes the full bounce on the selection hit without intercepting the PR link', async () => {
    await page.viewport(1280, 800);
    TestBed.resetTestingModule();
    const tokens = document.createElement('style');
    tokens.textContent = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
    document.head.appendChild(tokens);
    const detail = 'Repository checks failed: a long diagnostic with the complete account of the failed delivery and its underlying cause.';
    const bounce = bounceView({ cause: 'failure', envelope: JSON.stringify({ cause: 'failure', detail }), recorded_at: fixtureInstant(-60), withdrawn: true });
    const stub = stubHubClient({
      'GET /api/flows': () => ({ flows: [] }),
      'GET /api/repositories': () => ({ repositories: [] }),
      'GET /api/chunks': () => ({ chunks: [chunkSummary({ chunk_id: deliveryId, graph_id: 'gr_build', status: 'needs_human', bounce_count: 1, latest_bounce: bounce, open_prs: [deliveryPrs[0]] })], next_cursor: null, board_done_policy: null }),
      'GET /api/work-items': () => ({ chunks: {} }),
      'GET /api/chunks/{chunk_id}': () => chunkDetail({ chunk_id: deliveryId, graph_id: 'gr_build', status: 'needs_human', history: [], bounces: [bounce] }),
    });
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    await TestBed.configureTestingModule({
      imports: [TestDeliveryShell],
      providers: [provideZonelessChangeDetection(), provideTanStackQuery(queryClient), provideRouter([{ path: 'delivery', component: DeliveryPage }]), { provide: FLEET_CLOCK, useValue: () => FIXTURE_NOW }],
    }).compileComponents();
    const fixture = TestBed.createComponent(TestDeliveryShell);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    try {
      const router = TestBed.inject(Router);
      await router.navigateByUrl('/delivery');
      await settle(fixture, 12);
      await new Promise((resolve) => requestAnimationFrame(resolve));
      const row = root.querySelector<HTMLElement>('[data-testid="delivery-row"]')!;
      const diagnostic = row.querySelector<HTMLElement>('[data-testid="delivery-bounce"]')!;
      const rect = diagnostic.getBoundingClientRect();
      expect(rect.width).toBeGreaterThan(0);
      expect(rect.height).toBeGreaterThan(0);
      const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2) as HTMLElement;
      expect(hit).toBe(row.querySelector('[data-testid="delivery-row-open"]'));
      expect(hit.tagName).toBe('BUTTON');
      expect(hit.getAttribute('title')).toBeNull();
      expect(hit.closest('[title]')?.getAttribute('title')).toBe(`failure\n${detail}\nwithdrawn\n${formatAbsolute(fixtureInstant(-60))}`);

      const link = row.querySelector<HTMLAnchorElement>('[data-testid="delivery-link"]')!;
      const linkRect = link.getBoundingClientRect();
      const linkHit = document.elementFromPoint(linkRect.left + linkRect.width / 2, linkRect.top + linkRect.height / 2)!;
      expect(link.contains(linkHit)).toBe(true);
      expect(link.href).toBe(deliveryPrs[0].url);
      expect(link.target).toBe('_blank');
      let clickedUrl: string | undefined;
      link.addEventListener('click', (event) => { clickedUrl = link.href; event.preventDefault(); }, { once: true });
      await userEvent.click(linkHit);
      await settle(fixture, 12);
      expect(clickedUrl).toBe(deliveryPrs[0].url);
      expect(router.url).toBe('/delivery');
      expect(root.querySelector('app-delivery-drawer-view')).toBeNull();
      await userEvent.click(hit);
      await settle(fixture, 12);
      expect(router.url).toContain(`chunk=${deliveryId}`);
      expect(root.querySelector('app-delivery-drawer-view > .drawer')).not.toBeNull();
    } finally {
      fixture.destroy();
      root.remove();
      queryClient.clear();
      stub.restore();
      tokens.remove();
    }
  });
});

describe('Delivery drawer and full-screen scroll shell sweep (web:shell-sweep)', () => {
  for (const composition of ['drawer', 'screen'] as const) {
    for (const width of [1280, 901, 900, 390, 320]) {
      it(`${composition} keeps the last history entry reachable with bounded columns at ${width}px`, async () => {
        await page.viewport(width, 800);
        TestBed.resetTestingModule();
        const tokens = document.createElement('style');
        tokens.textContent = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
        document.head.appendChild(tokens);
        const stub = stubHubClient({
          'GET /api/flows': () => ({ flows: [] }),
          'GET /api/repositories': () => ({ repositories: [] }),
          'GET /api/chunks': () => ({ chunks: [chunkSummary({ chunk_id: deliveryId, graph_id: 'gr_build', graph_name: 'build', status: 'needs_human', open_prs: [deliveryPrs[0]] })], next_cursor: null, board_done_policy: null }),
          'GET /api/work-items': () => ({ chunks: {} }),
          'GET /api/chunks/{chunk_id}': () => chunkDetail({
            chunk_id: deliveryId, graph_id: 'gr_build', status: 'needs_human', history: [], flow_record: [], flow_places: [],
            open_prs: deliveryPrs, bounces: deliveryBounces,
          }),
        });
        const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        await TestBed.configureTestingModule({
          imports: [TestDeliveryShell],
          providers: [
            provideZonelessChangeDetection(),
            provideTanStackQuery(queryClient),
            provideRouter([
              { path: 'delivery/chunk/:chunkId', component: DeliveryChunkPage },
              { path: 'delivery', component: DeliveryPage },
            ]),
            { provide: FLEET_CLOCK, useValue: () => FIXTURE_NOW },
          ],
        }).compileComponents();
        const fixture = TestBed.createComponent(TestDeliveryShell);
        const root = fixture.nativeElement as HTMLElement;
        document.body.appendChild(root);
        try {
          await TestBed.inject(Router).navigateByUrl(composition === 'drawer' ? `/delivery?chunk=${deliveryId}` : `/delivery/chunk/${deliveryId}`);
          await settle(fixture, 12);
          await new Promise((resolve) => requestAnimationFrame(resolve));
          const drawer = root.querySelector<HTMLElement>('app-delivery-drawer-view > .drawer')!;
          expect(drawer, 'real drawer view did not render').not.toBeNull();
          const side = drawer.querySelector<HTMLElement>('.body > .side')!;
          const main = drawer.querySelector<HTMLElement>('.body > .main')!;
          const repos = [...side.querySelectorAll<HTMLElement>('[data-testid="delivery-drawer-repo"]')];
          const history = [...main.querySelectorAll<HTMLElement>('[data-testid="delivery-history-entry"]')];
          expect(repos).toHaveLength(deliveryPrs.length);
          expect(history.map((entry) => entry.querySelector('.compact-bounce .detail')?.textContent?.trim())).toEqual(
            deliveryBounces.map(() => 'bounced · delivery failed'),
          );
          const sideRect = side.getBoundingClientRect();
          const mainRect = main.getBoundingClientRect();
          const stacked = composition === 'screen' || width <= 900;
          if (stacked) {
            expect(mainRect.top).toBeGreaterThanOrEqual(sideRect.bottom - 1);
            expect(Math.abs(mainRect.left - sideRect.left)).toBeLessThanOrEqual(1);
            expect(getComputedStyle(side).overflowY).toBe('visible');
            expect(getComputedStyle(main).overflowY).toBe('visible');
          } else {
            expect(mainRect.left).toBeGreaterThanOrEqual(sideRect.right - 1);
            expect(Math.abs(mainRect.top - sideRect.top)).toBeLessThanOrEqual(1);
            expect(getComputedStyle(side).overflowY).toBe('auto');
            expect(side.scrollHeight).toBeGreaterThan(side.clientHeight);
          }
          for (const box of [root, drawer, side, main]) {
            expect(box.scrollWidth, `${box.className} overflows horizontally`).toBeLessThanOrEqual(box.clientWidth + 1);
            expect(box.getBoundingClientRect().left).toBeGreaterThanOrEqual(-1);
            expect(box.getBoundingClientRect().right).toBeLessThanOrEqual(width + 1);
          }
          expect(drawer.getBoundingClientRect().bottom).toBeLessThanOrEqual(root.getBoundingClientRect().bottom + 1);
          expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(width);
          const scroller = stacked ? drawer : main;
          expect(getComputedStyle(scroller).overflowY).toBe('auto');
          expect(scroller.scrollHeight).toBeGreaterThan(scroller.clientHeight);
          // A descendant's existence is insufficient: scroll the production owner and hit-test the last row.
          scroller.scrollTop = scroller.scrollHeight;
          await new Promise((resolve) => requestAnimationFrame(resolve));
          expect(scroller.scrollTop).toBeGreaterThan(0);
          const last = history[history.length - 1];
          const lastRect = last.getBoundingClientRect();
          const scrollRect = scroller.getBoundingClientRect();
          expect(lastRect.height).toBeGreaterThan(0);
          expect(lastRect.top).toBeGreaterThanOrEqual(scrollRect.top - 1);
          expect(lastRect.bottom).toBeLessThanOrEqual(scrollRect.bottom + 1);
          expect(lastRect.bottom).toBeLessThanOrEqual(root.getBoundingClientRect().bottom + 1);
          const hit = document.elementFromPoint(lastRect.left + lastRect.width / 2, lastRect.top + lastRect.height / 2);
          expect(hit !== null && last.contains(hit), 'last history row is clipped or covered').toBe(true);
          if (composition === 'screen') {
            expect(root.querySelector('[data-testid="delivery-chunk-back"]')).not.toBeNull();
            expect(root.querySelector('[data-testid="detail-close"]')).toBeNull();
          }
          const prLink = repos[repos.length - 1].querySelector<HTMLAnchorElement>('a')!;
          expect(prLink.href).toBe(deliveryPrs[deliveryPrs.length - 1].url);
        } finally {
          fixture.destroy();
          root.remove();
          queryClient.clear();
          stub.restore();
          tokens.remove();
        }
      });
    }
  }
});

const longId = 'ch_01KXKVVF1J3D6H6VYZ3XYN3YJ901KXKVVF1J3D6H6VYZ3XYN3YJ9';

/** How many lines a joined line's dots and last part sit on, read off the parts' own text. */
function lineCount(sub: HTMLElement): number {
  const centres = Array.from(sub.querySelectorAll(':scope > .part')).flatMap((part) => {
    const range = document.createRange();
    range.selectNodeContents(part);
    return Array.from(range.getClientRects()).filter((r) => r.width > 0).map((r) => (r.top + r.bottom) / 2);
  }).sort((a, b) => a - b);
  // Boxes of different type sizes share a line, so a new one starts only a clear step down.
  return centres.filter((centre, index) => index === 0 || centre - centres[index - 1] > 6).length;
}

describe('Delivery drawer header wrapping shell sweep (web:shell-sweep)', () => {
  async function renderDrawer(width: number, closable: boolean) {
    await page.viewport(width, 800);
    TestBed.resetTestingModule();
    const tokens = document.createElement('style');
    tokens.textContent = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
    document.head.appendChild(tokens);
    await TestBed.configureTestingModule({
      imports: [DeliveryDrawerView],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
    const fixture = TestBed.createComponent(DeliveryDrawerView);
    fixture.componentRef.setInput('chunkId', longId);
    fixture.componentRef.setInput('state', 'loading');
    fixture.componentRef.setInput('detail', domainChunkDetail({
      chunk_id: longId, project_name: 'A Project With A Long Display Name', status: 'needs_human',
      current_node_name: 'pre-release',
    }));
    fixture.componentRef.setInput('closable', closable);
    const root = fixture.nativeElement as HTMLElement;
    // `DeliveryDrawer` marks the phone's screen with this class.
    root.classList.toggle('mobile', !closable);
    document.body.appendChild(root);
    await fixture.whenStable();
    const id = root.querySelector<HTMLElement>('[data-testid="detail-id"]')!;
    const sub = root.querySelector<HTMLElement>('.d-sub')!;
    const cleanup = () => { fixture.destroy(); root.remove(); tokens.remove(); };
    return { root, id, sub, cleanup };
  }

  for (const width of [390, 320]) {
    it(`wraps the full-page screen's sub-line and id with nothing clipped at ${width}px`, async () => {
      const { root, id, sub, cleanup } = await renderDrawer(width, false);
      try {
        expect(lineCount(sub), 'the sub-line did not wrap').toBeGreaterThan(1);
        expect(getComputedStyle(id).whiteSpace).toBe('normal');
        expect(getComputedStyle(id).overflowWrap).toBe('anywhere');
        const small = document.createElement('span');
        small.style.fontSize = 'var(--fs-sm)';
        root.appendChild(small);
        expect(getComputedStyle(id).fontSize).toBe(getComputedStyle(small).fontSize);
        small.remove();
        expect(id.getClientRects().length > 0 && id.scrollWidth <= id.clientWidth).toBe(true);
        const range = document.createRange();
        range.selectNodeContents(id);
        expect(new Set([...range.getClientRects()].map((r) => Math.round(r.top))).size, 'the id did not wrap').toBeGreaterThan(1);
        const bounds = root.querySelector('.d-head')!.getBoundingClientRect();
        for (const fact of [id, sub, ...Array.from(sub.querySelectorAll<HTMLElement>('.part, .dot'))]) {
          expect(fact.getBoundingClientRect().right, fact.textContent ?? '').toBeLessThanOrEqual(bounds.right + 0.5);
        }
      } finally {
        cleanup();
      }
    });
  }

  it('keeps the drawer\'s sub-line and id on one line each at 1280px', async () => {
    const { id, sub, cleanup } = await renderDrawer(1280, true);
    try {
      expect(lineCount(sub)).toBe(1);
      expect(getComputedStyle(id).whiteSpace).toBe('nowrap');
      const range = document.createRange();
      range.selectNodeContents(id);
      expect(new Set([...range.getClientRects()].map((r) => Math.round(r.top))).size).toBe(1);
    } finally {
      cleanup();
    }
  });
});

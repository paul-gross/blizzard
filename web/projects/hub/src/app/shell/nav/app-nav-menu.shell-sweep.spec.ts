import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { BoardHeader } from 'fleet/chrome';
import { type LaneCounts } from 'fleet/core';
import { OPERATOR_ME_RESPONSE, stubHubClient } from 'fleet/testing';
import { page } from 'vitest/browser';

import { fleetSpend } from '../../board/fleet-spend/fleet-spend.builders';
import { AppNavMenu } from './app-nav-menu';

/**
 * The hub board shell's half of `web:shell-sweep`
 * (`blizzard-context:/verification/blizzard.md` bzh:web-shell-sweep) — a real,
 * headless-Chromium proof that `BoardHeader`'s narrowing collapse
 * never carries the profile menu off-viewport, at every width
 * from a wide monitor down to a phone forced into desktop mode.
 *
 * Excluded from the default `ng test hub` run (`angular.json`'s `test.exclude`)
 * because it needs `--browsers=ChromiumHeadless`, not jsdom — run it via
 * `npm run shell-sweep` (`web/scripts/shell-sweep.js`), which drives both this
 * file and the runner shell's counterpart
 * (`runner/src/app/shell/nav/app-nav.shell-sweep.spec.ts`).
 *
 * The fixture mounts the hub's real header — `BoardHeader`'s `bar` variant, with
 * {@link AppNavMenu} in its `[header-trailing]` slot — in a content column beside a
 * sidebar-wide spacer, as `App` lays it out, reading the sidebar width from `App`'s own
 * `--side-nav-width` token. Across the content column's widths the bar sheds its own
 * tiers in order ({@link BAR_TIERS}, `board-header.css`'s `.bar` container queries):
 * yesterday's spend, then the lane stats, then today's spend. The default variant's
 * 1149/699px tiers are scoped to `:not(.bar)`, the runner's header, so they are not
 * this sweep's to straddle. The bar names no tenant — a long tenant name shows in the
 * sidebar's tenant switcher, which `side-nav.shell-sweep.spec.ts` sweeps.
 */
@Component({
  selector: 'app-test-hub-shell',
  imports: [BoardHeader, AppNavMenu],
  // The shell's real geometry tokens, from `App`'s own stylesheet.
  styleUrl: '../app.css',
  template: `
    <div style="display: flex">
      <div style="flex: none; width: var(--side-nav-width)"></div>
      <div style="flex: 1; min-width: 0">
    <fleet-board-header
      variant="bar"
      [counts]="counts"
      [spendToday]="spendToday"
      [spendYesterday]="spendYesterday"
    >
      <app-nav-menu header-trailing />
    </fleet-board-header>
      </div>
    </div>
  `,
})
class TestHubShell {
  // A busy fleet across every lane plus both spend cells — the header's own
  // widest natural content, so a narrowing sweep tests the tightest fit it
  // ever actually renders rather than an emptier, easier-to-fit board.
  readonly counts: LaneCounts = {
    total: 6,
    terminal: 1,
    statuses: {
    not_ready: 1,
    ready: 1,
    running: 1,
    delivering: 0,
    waiting_on_human: 1,
    needs_human: 1,
    paused: 0,
    stopped: 0,
    done: 1,
    },
  };
  // Carries its own estimate line too — the header's own widest natural content now
  // includes it, so this sweep still tests the tightest fit the header ever renders.
  readonly spendToday = fleetSpend({
    cost_usd: 12.34,
    cost_partial: false,
    estimated_cost_usd: 0.07,
  });
  // Partial, so the trailing `+` marker is part of the widest content the sweep fits.
  readonly spendYesterday = {
    ...this.spendToday,
    cost_usd: 56.78,
    cost_partial: true,
    estimated_cost_usd: 0.11,
  };
}

/**
 * The `bar` variant's collapse tiers, as content-column widths — each cell is hidden at a column of
 * this width or less. Mirrors `board-header.css`'s `@container board-header` rules scoped to `.bar`.
 */
const BAR_TIERS = { spendYesterday: 866, stats: 758, spend: 221 } as const;

// A wide monitor down to the narrowest common phone, plus the viewport pair straddling each bar
// tier once the sidebar takes its share of the row.
const WIDTHS = [1400, 1366, 1280, 1100, 1000, 900, 800, 768, 700, 640, 600, 480, 390, 320];
const straddling = (sidebar: number) =>
  Object.values(BAR_TIERS).flatMap((tier) => [sidebar + tier + 1, sidebar + tier]);

describe('hub shell sweep (web:shell-sweep, issue #163/#171)', () => {
  it('keeps the profile menu on-screen, hit-testable, and overflow-free at every width', async () => {
    const pageErrors: string[] = [];
    const onError = (e: ErrorEvent) => pageErrors.push(e.message);
    const onRejection = (e: PromiseRejectionEvent) => pageErrors.push(String(e.reason));
    window.addEventListener('error', onError);
    window.addEventListener('unhandledrejection', onRejection);

    const stub = stubHubClient({ 'GET /api/me': () => OPERATOR_ME_RESPONSE });
    await TestBed.configureTestingModule({
      imports: [TestHubShell],
      providers: [provideZonelessChangeDetection(), provideTanStackQuery(new QueryClient())],
    }).compileComponents();
    const fixture = TestBed.createComponent(TestHubShell);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      expect(
        root.querySelector('[data-testid="spend-yesterday-value"]')?.textContent?.trim(),
        'the partial-cost header cell renders its trailing + marker',
      ).toBe('~$56.89+');
      const sidebar = parseFloat(getComputedStyle(root).getPropertyValue('--side-nav-width'));
      expect(sidebar, 'the --side-nav-width token resolves').toBeGreaterThan(0);
      for (const width of [...WIDTHS, ...straddling(sidebar)]) {
        await page.viewport(width, 800);
        await new Promise((resolve) => requestAnimationFrame(resolve));

        const label = `width=${width}`;
        const menu = root.querySelector<HTMLElement>('[data-testid="app-nav-menu"]');
        expect(menu, `${label}: no profile menu trigger in the DOM`).not.toBeNull();
        const rect = menu!.getBoundingClientRect();

        expect(rect.width, `${label}: menu has zero width`).toBeGreaterThan(0);
        expect(rect.left, `${label}: menu's left edge is off-viewport (${rect.left})`).toBeGreaterThanOrEqual(0);
        expect(
          rect.right,
          `${label}: menu's right edge is past the viewport (${rect.right} > ${window.innerWidth})`,
        ).toBeLessThanOrEqual(window.innerWidth);

        const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
        expect(hit, `${label}: nothing hit-tests at the menu's own center`).not.toBeNull();
        expect(menu!.contains(hit), `${label}: the menu's center hit-tests to something outside it`).toBe(true);

        // Scoped to the header itself (this fixture mounts nothing else, but
        // matching the runner shell's own sweep keeps the two semantically
        // identical — see its comment for why it isn't document-wide).
        const header = root.querySelector<HTMLElement>('[data-testid="board-header"]')!;
        expect(
          header.scrollWidth,
          `${label}: the header overflows horizontally (${header.scrollWidth} > ${window.innerWidth})`,
        ).toBeLessThanOrEqual(window.innerWidth);

        const column = header.getBoundingClientRect().width;
        const shown = (selector: string) => {
          const el = header.querySelector<HTMLElement>(selector);
          return el !== null && getComputedStyle(el).display !== 'none';
        };
        expect(shown('.spend-yesterday'), `${label}: yesterday's spend at a ${column}px column`).toBe(
          column > BAR_TIERS.spendYesterday,
        );
        expect(shown('[data-testid="board-header-stats"]'), `${label}: the lane stats at a ${column}px column`).toBe(
          column > BAR_TIERS.stats,
        );
        expect(shown('[data-testid="spend-today"]'), `${label}: today's spend at a ${column}px column`).toBe(
          column > BAR_TIERS.spend,
        );
      }
    } finally {
      stub.restore();
      root.remove();
      window.removeEventListener('error', onError);
      window.removeEventListener('unhandledrejection', onRejection);
    }

    expect(pageErrors, `page errors fired during the sweep: ${pageErrors.join('; ')}`).toEqual([]);
  });
});

import type { HubRunner } from '../core/runners.domain';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { commands, page } from 'vitest/browser';

import type { RunnerInstanceVm } from './fleet-page.model';
import { RunnerInstanceDetail } from './runner-instance-detail';
import type { RunnerRow } from './runner-rows.model';

const REGISTRY: HubRunner = {
  agents: null,
  runner_id: '',
  runner_name: '',
  added_at: '',
  added_by: null,
  bindings: null,
  capabilities: [],
  connection: 'never_connected',
  declining: [],
  env_capacity: null,
  gates: [],
  unenforceable_gates: [],
  host_id: null,
  hub_paused: false,
  last_seen_at: null,
  locally_paused: false,
  locally_paused_by: null,
  locally_paused_reason: null,
  online: false,
  projects: [],
  registered_at: null,
  retired: false,
  retired_at: null,
  retired_by: null,
  subscription: null,
  subscription_unrostered: false,
  subscriptions: [],
  version: null,
  version_refusal: null,
  version_standing: null,
  workspace_id: null,
};

/** The design tokens are a global stylesheet, never loaded by a standalone component test —
 * inject the sheet's real text so the sections lay out at their real sizes. */
async function loadDesignTokens(): Promise<void> {
  const css = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
  const styleEl = document.createElement('style');
  styleEl.textContent = css;
  document.head.appendChild(styleEl);
}

/**
 * The runner-instance detail the phone's Fleet tab opens full-screen under `/fleet/:runnerId` —
 * the tooled half of `blizzard-context:/verification/blizzard.md`'s `web:shell-sweep` method: a
 * real, headless-Chromium proof that its one-line title bar — light, a long runner name, ref,
 * state, the "· on <host>" report with a long host name, and the Pause/Resume button — stays
 * inside the viewport at 390/320px, the button whole and clear of the title. jsdom never lays out
 * the bar's nowrap flex row, so this is a claim `web:unit-test` cannot make good on
 * (`bzh:narrow-viewport-tier-rule`).
 *
 * Excluded from the default `ng test hub` run (`angular.json`'s `test.exclude`) because it needs
 * `--browsers=ChromiumHeadless`, not jsdom — run it via `npm run shell-sweep`
 * (`web/scripts/shell-sweep.js`).
 */
const NOW = new Date().toISOString();
const RUNNER_NAME = 'runner-with-a-genuinely-long-operator-chosen-name';
const HOST_NAME = 'build-box-with-a-genuinely-long-operator-chosen-hostname.example.internal';

const ROW: RunnerRow = {
  ...REGISTRY,
  agents: 3,
  runner_id: 'rn_01KXKVVF1J3D6H6VYZ3XYNABF3',
  runner_name: RUNNER_NAME,
  added_at: NOW,
  connection: 'online',
  workspace_id: 'ws_a',
  registered_at: NOW,
  last_seen_at: NOW,
  online: true,
  host_id: 'hs_1',
  nowMs: Date.parse(NOW),
  served: [],
  unassigned: false,
  unresolved: [],
  bindingLines: [{ project: 'Blizzard', workspaceId: 'ws_a', agentsInUse: 1, unreported: false }],
  subscriptionName: null,
  claims: [],
  used: 0,
  subscriptionPaces: [
    {
      slug: 'anthropic-default',
      name: 'Anthropic (default)',
      paceBars: [{ window: '5h', utilizationPct: 40, elapsedPct: 20 }],
      condition: null,
      sampledAt: NOW,
      refreshedLabel: 'refreshed 0s ago',
      freshness: 'fresh',
      missReason: null,
    },
  ],
};

async function render(row: RunnerRow) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } });
  await TestBed.configureTestingModule({
    imports: [RunnerInstanceDetail],
    providers: [provideZonelessChangeDetection(), provideRouter([]), provideTanStackQuery(queryClient)],
  }).compileComponents();
  const fixture = TestBed.createComponent(RunnerInstanceDetail);
  const detail: RunnerInstanceVm = { kind: 'instance', row, ref: 'R-0001', hostName: HOST_NAME };
  fixture.componentRef.setInput('detail', detail);
  fixture.componentRef.setInput('canPause', true);
  await fixture.whenStable();
  return fixture;
}

describe('runner instance detail at phone width shell sweep (web:shell-sweep)', () => {
  describe.each([
    { state: 'running', row: ROW, verb: 'Pause' },
    { state: 'hub-paused', row: { ...ROW, hub_paused: true }, verb: 'Resume' },
  ])('a $state runner', ({ row, verb }) => {
    it.each([390, 320])('keeps its title bar and its %s button inside the viewport at %ipx', async (width) => {
      await loadDesignTokens();
      const fixture = await render(row);
      const root = fixture.nativeElement as HTMLElement;
      document.body.appendChild(root);
      await fixture.whenStable();

      try {
        await page.viewport(width, 900);
        await new Promise((resolve) => requestAnimationFrame(resolve));

        expect(document.documentElement.scrollWidth, `${width}px: the page overflows the viewport`).toBeLessThanOrEqual(width);
        expect(root.scrollWidth, `${width}px: the detail overflows horizontally`).toBeLessThanOrEqual(root.clientWidth);

        const bar = root.querySelector<HTMLElement>('[data-testid="fleet-detail-title"]')!;
        const barBox = bar.getBoundingClientRect();
        expect(barBox.right, `${width}px: the title bar leaves the viewport`).toBeLessThanOrEqual(width);
        expect(bar.scrollWidth, `${width}px: the title bar overflows`).toBeLessThanOrEqual(bar.clientWidth);

        const button = root.querySelector<HTMLElement>('[data-testid="runner-instance-toggle"]')!;
        expect(button.textContent).toContain(verb);
        const buttonBox = button.getBoundingClientRect();
        expect(buttonBox.left, `${width}px: the button is cut off on the left`).toBeGreaterThanOrEqual(barBox.left);
        expect(buttonBox.right, `${width}px: the button is cut off on the right`).toBeLessThanOrEqual(barBox.right + 1);
        expect(button.scrollWidth, `${width}px: the button's label is clipped`).toBeLessThanOrEqual(button.clientWidth);

        // The long name gives way rather than the bar.
        const name = root.querySelector<HTMLElement>('[data-testid="fleet-detail-name"]')!;
        expect(name.scrollWidth, `${width}px: the long name is not truncated`).toBeGreaterThan(name.clientWidth);

        // Nothing in the title overlaps the button.
        for (const testid of ['fleet-detail-name', 'fleet-detail-ref', 'fleet-detail-state', 'fleet-detail-report']) {
          const part = root.querySelector<HTMLElement>(`[data-testid="${testid}"]`)!.getBoundingClientRect();
          const apart =
            part.right <= buttonBox.left + 1 ||
            part.left >= buttonBox.right - 1 ||
            part.bottom <= buttonBox.top + 1 ||
            part.top >= buttonBox.bottom - 1;
          expect(apart, `${width}px: ${testid} overlaps the button`).toBe(true);
          expect(part.right, `${width}px: ${testid} leaves the viewport`).toBeLessThanOrEqual(width);
        }

        for (const sec of root.querySelectorAll<HTMLElement>('.sec')) {
          expect(sec.getBoundingClientRect().right, `${width}px: a section leaves the viewport`).toBeLessThanOrEqual(width);
        }
      } finally {
        root.remove();
      }
    });
  });
});

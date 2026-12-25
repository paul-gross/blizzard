import type { HubRunner } from '../core/runners.domain';
import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { NavigationStart, provideRouter, Router } from '@angular/router';
import { commands, page } from 'vitest/browser';

import type { HostCard } from './host-rows.model';
import type { RunnerRow } from './runner-rows.model';
import { RunnerPanelView } from './runner-view';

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


/** The design tokens are a global stylesheet loaded via each app's build `styles`,
 * never by a standalone component test (`board/hover-tint.shell-sweep.spec.ts`'s own
 * precedent) — read the sheet's real text server-side and inject it as a `<style>`
 * element, so the role colours in this file's assertions actually resolve. */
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
 * The board rail's compact runner panel, the tooled half of
 * `blizzard-context:/verification/blizzard.md`'s `web:shell-sweep` method — a real,
 * headless-Chromium proof that each runner's lines (light/name/pause marks/seen, then one agents
 * bar per binding, its name and cells on one line) genuinely stack inside the rail at its ~390px
 * width and at a desktop width with no horizontal overflow, and that the brake glyphs wear their
 * colours. jsdom never lays
 * these lines out, so this is a claim `web:unit-test` cannot make good on
 * (`bzh:narrow-viewport-tier-rule`).
 *
 * Excluded from the default `ng test hub` run (`angular.json`'s `test.exclude`) because it
 * needs `--browsers=ChromiumHeadless`, not jsdom — run it via `npm run shell-sweep`
 * (`web/scripts/shell-sweep.js`).
 */
const NOW = new Date().toISOString();
const NAME = 'runner-with-a-genuinely-long-operator-chosen-name';

const ROW: RunnerRow = {
  ...REGISTRY,
  agents: 5,
  runner_id: 'rn_01KXKVVF1J3D6H6VYZ3XYNABF3',
  runner_name: NAME,
  added_at: NOW,
  connection: 'online',
  workspace_id: 'ws_a',
  registered_at: NOW,
  last_seen_at: NOW,
  nowMs: Date.parse(NOW),
  served: [],
  unassigned: false,
  unresolved: [],
  bindingLines: [
    { project: 'Blizzard', workspaceId: 'ws_a', agentsInUse: 4, unreported: false },
    { project: 'Celestial Navigation Platform', workspaceId: 'ws_b', agentsInUse: 0, unreported: false },
  ],
  subscriptionName: null,
  online: true,
  hub_paused: true,
  locally_paused: true,
  locally_paused_reason: 'spend ceiling $5.00 reached over the trailing 24h (spend $7.00)',
  host_id: 'hs_1',
  claims: [],
  used: 0,
  subscriptionPaces: [],
};

const ROWS: readonly RunnerRow[] = [
  ROW,
  { ...ROW, runner_id: 'rn_01KXKVVF1J3D6H6VYZ3XYN7Q2M', hub_paused: false, locally_paused: false },
  {
    ...ROW,
    runner_id: 'rn_01KXKVVF1J3D6H6VYZ3XYNNEW1',
    connection: 'never_connected',
    online: false,
    workspace_id: null,
    registered_at: null,
    last_seen_at: null,
    bindingLines: [],
    agents: null,
    hub_paused: false,
    locally_paused: false,
  },
];

/** Two hosts with long names, each carrying a workspace whose environments draw a strip. */
const HOST_A = 'build-box-with-a-genuinely-long-operator-chosen-hostname.example.internal';
const HOST_B = 'second-builder-whose-hostname-also-runs-on-and-on.example.internal';
const card = (hostId: string, hostName: string, workspaceId: string): HostCard => ({
  hostId,
  hostName,
  online: true,
  connection: 'online',
  reportLabel: 'seen 4s ago',
  url: null,
  urls: [],
  enrolled: true,
  registeredAt: NOW,
  addedAt: NOW,
  addedBy: null,
  lastSeenLabel: '2026/10/22 20:39:19',
  reportedAgo: '4s ago',
  workspaces: [{ workspaceId, capacity: 6, inUse: 3, flag: null, environments: [] }],
  heldChunks: new Map(),
  subscriptionPaces: [],
});
const CARDS: readonly HostCard[] = [card('hs_1', HOST_A, 'ws_a'), card('hs_2', HOST_B, 'ws_b')];
const HOSTED_ROWS: readonly RunnerRow[] = [ROWS[0], { ...ROWS[1], host_id: 'hs_2', workspace_id: 'ws_b' }];

@Component({ template: '' })
class RoutePlaceholder {}

async function render(rows: readonly RunnerRow[] = ROWS, canPause = false, mobileOverview = false, cards: readonly HostCard[] = []) {
  await TestBed.configureTestingModule({
    imports: [RunnerPanelView],
    providers: [provideZonelessChangeDetection(), provideRouter([
      { path: '', component: RoutePlaceholder },
      { path: 'fleet/:id', component: RoutePlaceholder },
    ])],
  }).compileComponents();
  const fixture = TestBed.createComponent(RunnerPanelView);
  fixture.componentRef.setInput('now', Date.parse(NOW));
  fixture.componentRef.setInput('state', 'ready');
  fixture.componentRef.setInput('rows', rows);
  fixture.componentRef.setInput('canPause', canPause);
  fixture.componentRef.setInput('mobileOverview', mobileOverview);
  fixture.componentRef.setInput('cards', cards);
  await fixture.whenStable();
  return fixture;
}

describe('compact runner rail layout shell sweep (web:shell-sweep)', () => {
  it.each([390, 320])('keeps loading runner skeletons spaced and bounded at %ipx', async (width) => {
    await loadDesignTokens();
    const fixture = await render([], true, true);
    fixture.componentRef.setInput('state', 'loading');
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(width, 800);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      const panel = root.querySelector<HTMLElement>('[data-testid="runner-panel"]')!;
      const list = root.querySelector<HTMLElement>('.mobile-loading .runners')!;
      const rows = [...list.querySelectorAll<HTMLElement>(':scope > .runner')];
      expect(rows).toHaveLength(2);
      const boxes = rows.map((row) => row.getBoundingClientRect());
      const listBox = list.getBoundingClientRect();
      expect(boxes[1].top - boxes[0].bottom).toBeCloseTo(4);
      for (const [index, box] of boxes.entries()) {
        expect(box.width).toBeGreaterThan(0);
        expect(box.left).toBeGreaterThanOrEqual(listBox.left - 1);
        expect(box.right).toBeLessThanOrEqual(listBox.right + 1);
        expect(rows[index].scrollWidth).toBeLessThanOrEqual(rows[index].clientWidth);
      }
      expect(panel.scrollWidth).toBeLessThanOrEqual(panel.clientWidth);
      expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(width);
    } finally {
      root.remove();
    }
  });

  it.each([390, 1280])('stacks each row\'s lines inside the rail with no horizontal overflow at %ipx', async (width) => {
    await loadDesignTokens();
    const fixture = await render();
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(width, 800);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      const panel = root.querySelector<HTMLElement>('[data-testid="runner-panel"]')!;
      expect(panel.scrollWidth, `panel overflows horizontally at ${width}px`).toBeLessThanOrEqual(panel.clientWidth);

      const rows = Array.from(root.querySelectorAll<HTMLElement>('[data-testid="runner"]'));
      expect(rows).toHaveLength(3);
      for (const row of rows) {
        expect(row.scrollWidth, `runner row overflows horizontally at ${width}px`).toBeLessThanOrEqual(row.clientWidth);
      }

      const first = rows[0];
      const l1 = first.querySelector<HTMLElement>('.r1')!.getBoundingClientRect();
      const bars = first.querySelectorAll<HTMLElement>('[data-testid="runner-agents"]');
      expect(bars, 'one agents bar per runner, across its bindings').toHaveLength(1);
      const l2 = bars[bars.length - 1].getBoundingClientRect();
      expect(l2.top, 'agents line sits below the name line').toBeGreaterThanOrEqual(l1.bottom);
      for (const mark of first.querySelectorAll<HTMLElement>('fleet-kit-glyph')) {
        const box = mark.getBoundingClientRect();
        expect(box.top, 'pause marks sit on the name line').toBeGreaterThanOrEqual(l1.top - 1);
        expect(box.bottom, 'pause marks sit on the name line').toBeLessThanOrEqual(l1.bottom + 1);
      }
      for (const bar of bars) {
        const name = bar.querySelector<HTMLElement>('[data-testid="slot-bar-name"]')!.getBoundingClientRect();
        const gauge = bar.querySelector<HTMLElement>('[data-testid="slot-bar-gauge"]')!.getBoundingClientRect();
        expect(gauge.left, 'the cells sit right of the name, on one line').toBeGreaterThanOrEqual(name.right);
        expect(gauge.right).toBeLessThanOrEqual(panel.getBoundingClientRect().right + 1);
      }

      // A runner with no bindings draws no agents line.
      expect(rows[2].querySelector('[data-testid="runner-agents"]')).toBeNull();
    } finally {
      root.remove();
    }
  });

  it.each([390, 1280])('draws both brakes as warnings, each light in a fixed-width slot, at %ipx', async (width) => {
    await loadDesignTokens();
    const fixture = await render();
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(width, 800);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      const row = root.querySelector<HTMLElement>(`[data-runner="${ROW.runner_id}"]`)!;
      const local = row.querySelector<SVGElement>('[data-testid="runner-locally-paused"] svg')!;
      const hub = row.querySelector<SVGElement>('[data-testid="runner-hub-paused"] svg')!;
      expect(getComputedStyle(local).stroke).toBe(tokenColor('--c-warn'));
      expect(getComputedStyle(hub).stroke).toBe(tokenColor('--c-warn'));
      const lights = [...root.querySelectorAll<HTMLElement>('[data-testid="runner-light"]')].map((l) => l.getBoundingClientRect());
      expect(new Set(lights.map((l) => l.width)).size, 'every light slot is one width').toBe(1);
      expect(new Set(lights.map((l) => l.left)).size, 'every light starts at one column').toBe(1);
      for (const mark of [local, hub]) {
        expect(mark.getBoundingClientRect().width).toBeGreaterThan(0);
      }
    } finally {
      root.remove();
    }
  });

  it.each([390, 320])('holds a long runner name to one ellipsised line beside its seen tag at %ipx', async (width) => {
    await loadDesignTokens();
    const long = { ...ROW, runner_name: `${NAME}-${NAME}-${NAME}` };
    const fixture = await render([long]);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(width, 800);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      const row = root.querySelector<HTMLElement>('[data-testid="runner"]')!;
      const link = row.querySelector<HTMLElement>('[data-testid="runner-fleet-link"]')!;
      const lineHeight = parseFloat(getComputedStyle(link).lineHeight) || parseFloat(getComputedStyle(link).fontSize) * 1.5;
      expect(link.getBoundingClientRect().height, `${width}px: the name wraps`).toBeLessThanOrEqual(lineHeight + 1);
      expect(link.scrollWidth, `${width}px: the name is not clipped`).toBeGreaterThan(link.clientWidth);
      expect(getComputedStyle(link).textOverflow).toBe('ellipsis');
      const seen = row.querySelector<HTMLElement>('[data-testid="runner-seen"]')!;
      expect(seen.scrollWidth, `${width}px: the seen tag is clipped`).toBeLessThanOrEqual(seen.clientWidth);
      expect(seen.getBoundingClientRect().right, `${width}px: the seen tag overflows its row`).toBeLessThanOrEqual(row.getBoundingClientRect().right + 1);
      expect(row.scrollWidth, `${width}px: the row overflows horizontally`).toBeLessThanOrEqual(row.clientWidth);
    } finally {
      root.remove();
    }
  });

  it.each([390, 320])('spans each runner with its pause/resume toggle, where offered, at %ipx', async (width) => {
    await loadDesignTokens();
    const fixture = await render(ROWS, true);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(width, 800);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      for (const row of root.querySelectorAll<HTMLElement>('[data-testid="runner"]')) {
        const toggle = row.querySelector<HTMLElement>('[data-testid="runner-toggle"]')!.getBoundingClientRect();
        const inner = row.getBoundingClientRect();
        const pad = parseFloat(getComputedStyle(row).paddingLeft) + parseFloat(getComputedStyle(row).paddingRight);
        expect(toggle.width, `${width}px: the toggle does not span its runner`).toBeGreaterThanOrEqual(inner.width - pad - 1);
        expect(toggle.height, `${width}px: the toggle is not finger-sized`).toBeGreaterThanOrEqual(32);
        expect(toggle.right, `${width}px: the toggle overflows its runner`).toBeLessThanOrEqual(inner.right + 1);
      }
    } finally {
      root.remove();
    }
  });

  it.each([390, 320])('routes card whitespace and content, but not pause or resume, at %ipx', async (width) => {
    await loadDesignTokens();
    const fixture = await render(ROWS, true, true);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    const router = TestBed.inject(Router);
    const emitted: RunnerRow[] = [];
    fixture.componentInstance.togglePause.subscribe((row) => emitted.push(row));
    const navigations: string[] = [];
    const subscription = router.events.subscribe((event) => {
      if (event instanceof NavigationStart) navigations.push(event.url);
    });

    try {
      await page.viewport(width, 800);
      await router.navigateByUrl('/');
      await fixture.whenStable();
      const row = root.querySelector<HTMLElement>(`[data-runner="${ROW.runner_id}"]`)!;
      const link = row.querySelector<HTMLElement>('[data-testid="runner-card-link"]')!;
      const name = row.querySelector<HTMLElement>('[data-testid="runner-fleet-link"]')!;
      const runnerItems = root.querySelectorAll<HTMLElement>('[data-testid="runner-list"] > ul > li');
      expect(runnerItems.length).toBeGreaterThanOrEqual(2);
      for (const item of runnerItems) {
        expect(getComputedStyle(item).borderTopWidth).toBe('0px');
        expect(getComputedStyle(item).borderBottomWidth).toBe('0px');
        const card = item.querySelector<HTMLElement>('[data-testid="runner"]')!;
        expect(getComputedStyle(card).borderTopWidth).toBe('0px');
        expect(getComputedStyle(card).borderBottomWidth).toBe('0px');
      }
      const linkBox = link.getBoundingClientRect();
      const nameBox = name.getBoundingClientRect();
      const destination = `/fleet/${ROW.runner_id}`;

      await page.elementLocator(link).click();
      await fixture.whenStable();
      expect(router.url).toBe(destination);
      expect(emitted).toEqual([]);

      await router.navigateByUrl('/');
      await fixture.whenStable();
      await page.elementLocator(link).click({ position: { x: 2, y: 2 } });
      await fixture.whenStable();
      expect(router.url).toBe(destination);
      expect(emitted).toEqual([]);

      await router.navigateByUrl('/');
      await fixture.whenStable();
      await page.elementLocator(link).click({
        position: { x: nameBox.left - linkBox.left + 5, y: nameBox.top - linkBox.top + nameBox.height / 2 },
      });
      await fixture.whenStable();
      expect(router.url).toBe(destination);
      expect(emitted).toEqual([]);

      await router.navigateByUrl('/');
      await fixture.whenStable();
      const before = navigations.length;
      for (const expected of ROWS.slice(0, 2)) {
        const button = root.querySelector<HTMLElement>(`[data-runner="${expected.runner_id}"] [data-testid="runner-toggle"]`)!;
        expect(button.textContent).toContain(expected.hub_paused ? 'Resume' : 'Pause');
        await page.elementLocator(button).click();
        await fixture.whenStable();
        expect(router.url).toBe('/');
      }
      expect(emitted).toEqual(ROWS.slice(0, 2));
      expect(navigations).toHaveLength(before);
    } finally {
      subscription.unsubscribe();
      root.remove();
    }
  });

  describe.each([
    { surface: 'board rail', mobileOverview: false },
    { surface: 'mobile overview', mobileOverview: true },
  ])('grouped under long-named hosts in the $surface', ({ mobileOverview }) => {
    it.each([390, 320])('keeps every host heading, host link and environment strip inside the panel at %ipx', async (width) => {
      await loadDesignTokens();
      const fixture = await render(HOSTED_ROWS, true, mobileOverview, CARDS);
      const root = fixture.nativeElement as HTMLElement;
      document.body.appendChild(root);
      await fixture.whenStable();

      try {
        await page.viewport(width, 900);
        await new Promise((resolve) => requestAnimationFrame(resolve));

        const panel = root.querySelector<HTMLElement>('[data-testid="runner-panel"]')!;
        const edge = panel.getBoundingClientRect().right;
        expect(panel.scrollWidth, `${width}px: the panel overflows horizontally`).toBeLessThanOrEqual(panel.clientWidth);
        expect(document.documentElement.scrollWidth, `${width}px: the page overflows the viewport`).toBeLessThanOrEqual(width);

        const groups = root.querySelectorAll<HTMLElement>('[data-testid="runner-host-group"]');
        expect([...groups].map((group) => group.dataset['host'])).toEqual([HOST_A, HOST_B]);
        for (const group of groups) {
          const heading = group.querySelector<HTMLElement>('[data-testid="runner-host-heading"]')!;
          expect(heading.scrollWidth, `${width}px: a host heading overflows`).toBeLessThanOrEqual(heading.clientWidth);
          expect(heading.getBoundingClientRect().right, `${width}px: a host heading leaves the panel`).toBeLessThanOrEqual(edge + 1);

          const link = group.querySelector<HTMLElement>('[data-testid="runner-host-link"]');
          if (mobileOverview) {
            expect(link, `${width}px: the phone heading opens its host`).not.toBeNull();
            expect(link!.getBoundingClientRect().right, `${width}px: a host link leaves the panel`).toBeLessThanOrEqual(edge + 1);
          } else {
            expect(link, 'the board rail heading is plain text').toBeNull();
          }

          const strips = group.querySelectorAll<HTMLElement>('[data-testid="runner-env-strip"]');
          expect(strips, `${width}px: each host draws its environment strip`).toHaveLength(1);
          for (const strip of strips) {
            const box = strip.getBoundingClientRect();
            expect(box.right, `${width}px: an environment strip leaves the panel`).toBeLessThanOrEqual(edge + 1);
            expect(box.top, `${width}px: the strip sits under its host's runners`).toBeGreaterThanOrEqual(
              group.querySelector<HTMLElement>('[data-testid="runner-list"]')!.getBoundingClientRect().bottom - 1,
            );
          }
          for (const runner of group.querySelectorAll<HTMLElement>('[data-testid="runner"]')) {
            expect(runner.scrollWidth, `${width}px: a runner overflows its group`).toBeLessThanOrEqual(runner.clientWidth);
          }
        }
        expect(root.querySelector('[data-host="unhosted"]'), 'every runner sits under its host').toBeNull();

        const items = [...groups].map((group) => group.closest('li')!);
        expect(getComputedStyle(items[0]).borderTopWidth, `${width}px: no hairline above the first host`).toBe('0px');
        for (const item of items) expect(getComputedStyle(item).borderBottomWidth).toBe('0px');
        for (const item of items.slice(1)) {
          expect(getComputedStyle(item).borderTopWidth, `${width}px: one hairline between hosts`).toBe('1px');
          expect(getComputedStyle(item.querySelector('[data-testid="runner-host-group"]')!).borderTopWidth).toBe('0px');
        }
      } finally {
        root.remove();
      }
    });
  });

  it.each([
    { width: 1280, mobileOverview: false },
    { width: 390, mobileOverview: true },
  ])('uses the host heading and link color roles at $width px', async ({ width, mobileOverview }) => {
    await loadDesignTokens();
    const fixture = await render(HOSTED_ROWS, true, mobileOverview, CARDS);
    const root = fixture.nativeElement as HTMLElement;
    root.style.setProperty('--c-meta', 'rgb(40, 80, 120)');
    root.style.setProperty('--c-emphasis', 'rgb(180, 90, 10)');
    root.style.setProperty('--c-link', 'rgb(10, 140, 160)');
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(width, 800);
      const heading = root.querySelector<HTMLElement>('[data-testid="runner-host-heading"]')!;
      const link = heading.querySelector<HTMLElement>('[data-testid="runner-host-link"]');
      expect(getComputedStyle(heading).color).toBe('rgb(40, 80, 120)');
      if (mobileOverview) {
        expect(link).not.toBeNull();
        expect(getComputedStyle(link!).color).toBe('rgb(10, 140, 160)');
      } else {
        expect(link).toBeNull();
      }
    } finally {
      root.remove();
    }
  });
});

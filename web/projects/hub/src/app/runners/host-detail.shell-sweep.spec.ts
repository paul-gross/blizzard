import type { HubRunner } from '../core/runners.domain';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { commands, page, userEvent } from 'vitest/browser';

import { type HostDetailVm, resolveSelection } from './fleet-page.model';
import { HostDetail } from './host-detail';
import { selectHostOrigin } from './host-origin.model';
import type { HostCard } from './host-rows.model';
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
 * The host detail at phone width — the phone's Fleet tab opens it full-screen under `/fleet/:id`
 * — the tooled half of `blizzard-context:/verification/blizzard.md`'s `web:shell-sweep` method: a
 * real, headless-Chromium proof that the detail column's own `@container fleet-detail` breakpoint
 * stacks its connection facts, its environment lines and each runner's facts over its held
 * chunks, with no horizontal overflow at 390/320px, and that each held chunk is a finger-sized
 * link. jsdom never evaluates a `@container` rule, so this is a claim `web:unit-test` cannot make
 * good on (`bzh:narrow-viewport-tier-rule`).
 *
 * Excluded from the default `ng test hub` run (`angular.json`'s `test.exclude`) because it needs
 * `--browsers=ChromiumHeadless`, not jsdom — run it via `npm run shell-sweep`
 * (`web/scripts/shell-sweep.js`).
 */
const NOW = new Date().toISOString();
const WORKSPACE = 'workspace-with-a-long-operator-chosen-name';
const RUNNER_NAME = 'runner-with-a-genuinely-long-operator-chosen-name';
const HOST_URL = `https://${window.location.hostname}:8443`;

const CLAIMS = [
  { chunkId: 'ch_01KXKVVF1J3D6H6VYZ3XYNCL01', shortId: 'C-CL01', nodeId: 'nd_1', node: 'build', status: 'running' as const },
  { chunkId: 'ch_01KXKVVF1J3D6H6VYZ3XYNCL02', shortId: 'C-CL02', nodeId: 'nd_1', node: 'deliver', status: 'delivering' as const },
];

const ROW: RunnerRow = {
  ...REGISTRY,
  runner_id: 'rn_01KXKVVF1J3D6H6VYZ3XYNABF3',
  runner_name: RUNNER_NAME,
  added_at: NOW,
  connection: 'online',
  workspace_id: WORKSPACE,
  registered_at: NOW,
  last_seen_at: NOW,
  online: true,
  host_id: 'hs_1',
  nowMs: Date.parse(NOW),
  served: [],
  unassigned: false,
  unresolved: [],
  bindingLines: [{ project: 'Blizzard', workspaceId: WORKSPACE, agentsInUse: 2, unreported: false }],
  subscriptionName: null,
  claims: CLAIMS,
  used: 2,
  subscriptionPaces: [],
};

const CARD: HostCard = {
  hostId: 'hs_1',
  hostName: 'build-box-with-a-long-hostname',
  online: true,
  connection: 'online',
  reportLabel: 'seen 4s ago',
  url: HOST_URL,
  urls: ['https://other.example.internal:8443', HOST_URL, `http://${window.location.hostname}:8080`],
  enrolled: true,
  registeredAt: '2026-01-02T03:04:05Z',
  addedAt: '2026-01-01T00:00:00Z',
  addedBy: 'operator',
  lastSeenLabel: '2026/10/22 20:39:19',
  reportedAgo: '4s ago',
  workspaces: [{ workspaceId: WORKSPACE, capacity: 3, inUse: 2, flag: null, environments: [] }],
  heldChunks: new Map([
    [
      WORKSPACE,
      CLAIMS.map((claim) => ({ chunkId: claim.chunkId, shortRef: claim.shortId, nodeId: 'nd_1', step: claim.node, runnerId: 'rn_1', runnerName: RUNNER_NAME, environments: 1 })),
    ],
  ]),
  subscriptionPaces: [],
};

const PACE = {
  slug: 'anthropic-default',
  name: 'Anthropic (default)',
  paceBars: [{ window: '5h', utilizationPct: 40, elapsedPct: 20 }],
  condition: null,
  sampledAt: NOW,
  refreshedLabel: 'refreshed 0s ago',
  freshness: 'fresh' as const,
  missReason: null,
};

function detail(card: HostCard = CARD, rows: RunnerRow[] = [ROW]): HostDetailVm {
  const sel = resolveSelection({ cards: [{ card, rows }], hostless: [] }, card.hostId);
  if (sel?.kind !== 'host') throw new Error('expected a host');
  return sel;
}

async function render(card: HostCard = CARD, rows: RunnerRow[] = [ROW]) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
  await TestBed.configureTestingModule({
    imports: [HostDetail],
    providers: [provideZonelessChangeDetection(), provideRouter([]), provideTanStackQuery(queryClient)],
  }).compileComponents();
  const fixture = TestBed.createComponent(HostDetail);
  const selection = detail(card, rows);
  fixture.componentRef.setInput('detail', selection);
  fixture.componentRef.setInput('origin', selectHostOrigin(selection, window.location.hostname));
  fixture.componentRef.setInput('canPause', true);
  await fixture.whenStable();
  return fixture;
}

describe('host detail at phone width shell sweep (web:shell-sweep)', () => {
  it.each([1280, 390, 320])('divides nested runners, claims and environments without end borders at %ipx', async (width) => {
    await page.viewport(width, 900);
    await loadDesignTokens();
    const fixture = await render(CARD, [ROW, { ...ROW, runner_id: 'rn_second', runner_name: 'second runner' }]);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    try {
      expect(root.scrollWidth).toBeLessThanOrEqual(root.clientWidth);
      const lists = [
        root.querySelector<HTMLElement>('fleet-kit-divided-list.runner-rows')!,
        ...root.querySelectorAll<HTMLElement>('fleet-kit-divided-list.claims'),
        root.querySelector<HTMLElement>('fleet-kit-divided-list.workspace-envs')!,
      ];
      expect(lists).toHaveLength(4);
      for (const list of lists) {
        const items = [...list.querySelectorAll<HTMLElement>(':scope > ul > li')];
        expect(items.length).toBeGreaterThanOrEqual(2);
        for (const [index, item] of items.entries()) {
          const style = getComputedStyle(item);
          expect(style.borderTopWidth).toBe(index === 0 ? '0px' : '1px');
          expect(style.borderBottomWidth).toBe('0px');
          expect(item.getBoundingClientRect().right).toBeLessThanOrEqual(root.getBoundingClientRect().right + 1);
        }
      }
      const links = [...root.querySelectorAll<HTMLAnchorElement>('[data-testid="fleet-runner-claim-link"]')];
      expect(links).toHaveLength(4);
      for (const link of links) {
        expect(link.getAttribute('href')).toContain('/board/chunk/');
        const box = link.getBoundingClientRect();
        link.scrollIntoView({ block: 'center' });
        const visible = link.getBoundingClientRect();
        expect(box.width).toBeGreaterThan(0);
        expect(link.contains(document.elementFromPoint(visible.left + visible.width / 2, visible.top + visible.height / 2))).toBe(true);
      }
    } finally {
      root.remove();
    }
  });
  it.each([390, 320])('stacks every section inside the column with no horizontal overflow at %ipx', async (width) => {
    await loadDesignTokens();
    const fixture = await render();
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(width, 900);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      expect(root.scrollWidth, `${width}px: the detail overflows horizontally`).toBeLessThanOrEqual(root.clientWidth);

      const url = root.querySelector<HTMLAnchorElement>('[data-testid="fleet-fact-url"] a')!;
      const probe = document.createElement('span');
      root.appendChild(probe);
      root.style.setProperty('--c-link', 'rgb(10, 90, 180)');
      root.style.setProperty('--c-focus', 'rgb(160, 80, 30)');
      probe.style.color = 'var(--c-link)';
      expect(getComputedStyle(url).color).toBe(getComputedStyle(probe).color);
      expect(url.getAttribute('href')).toBe(HOST_URL);
      expect(url.getAttribute('rel')).toBe('noopener noreferrer');
      await userEvent.keyboard('{Tab}');
      url.focus();
      expect(document.activeElement).toBe(url);
      expect(url.matches(':focus-visible')).toBe(true);
      probe.style.color = 'var(--c-focus)';
      const focused = getComputedStyle(url);
      expect(focused.outlineColor).toBe(getComputedStyle(probe).color);
      expect(focused.outlineStyle).toBe('solid');
      expect(focused.outlineWidth).toBe('1px');
      probe.remove();
      url.blur();

      // The connection's two fact lists stack rather than share a row.
      const lists = root.querySelectorAll<HTMLElement>('[data-testid="fleet-connection"] fleet-kit-fact-list');
      expect(lists).toHaveLength(2);
      expect(lists[1].getBoundingClientRect().top, `${width}px: the connection facts share a row`).toBeGreaterThanOrEqual(
        lists[0].getBoundingClientRect().bottom - 1,
      );

      // Each held environment line stays inside its section.
      const section = root.querySelector<HTMLElement>('[data-testid="fleet-workspaces"]')!.getBoundingClientRect();
      const held = root.querySelectorAll<HTMLElement>('[data-testid="fleet-env-held"]');
      expect(held).toHaveLength(2);
      for (const line of held) {
        expect(line.getBoundingClientRect().right, `${width}px: an environment line overflows`).toBeLessThanOrEqual(section.right + 1);
        expect(line.scrollWidth, `${width}px: an environment line overflows`).toBeLessThanOrEqual(line.clientWidth);
      }

      // A runner's facts sit above its held chunks, each chunk a finger-sized link to its page.
      const runner = root.querySelector<HTMLElement>('[data-testid="fleet-runner"]')!;
      const facts = runner.querySelector<HTMLElement>('.facts')!.getBoundingClientRect();
      const claims = runner.querySelector<HTMLElement>('.held')!.getBoundingClientRect();
      expect(claims.top, `${width}px: the held chunks sit beside the facts, not under them`).toBeGreaterThanOrEqual(facts.bottom - 1);
      const links = runner.querySelectorAll<HTMLElement>('[data-testid="fleet-runner-claim-link"]');
      expect(links).toHaveLength(2);
      for (const link of links) {
        const box = link.getBoundingClientRect();
        expect(box.height, `${width}px: a held chunk is not finger-sized`).toBeGreaterThanOrEqual(32);
        expect(box.right, `${width}px: a held chunk overflows its runner`).toBeLessThanOrEqual(runner.getBoundingClientRect().right + 1);
      }
    } finally {
      root.remove();
    }
  });
  it.each([390, 1280])('uses emphasis for both runner names, ref for held chunks and metadata for versions at %ipx', async (width) => {
    await page.viewport(width, 900);
    await loadDesignTokens();
    const fixture = await render();
    const root = fixture.nativeElement as HTMLElement;
    root.style.setProperty('--c-emphasis', 'rgb(180, 90, 10)');
    root.style.setProperty('--c-meta', 'rgb(20, 80, 160)');
    root.style.setProperty('--c-ref', 'rgb(120, 30, 150)');
    document.body.appendChild(root);
    try {
      const offline = { ...ROW, runner_id: 'rn_offline', runner_name: 'offline', online: false, connection: 'offline' as const };
      const selection = resolveSelection({ cards: [{ card: CARD, rows: [{ ...ROW, version: '1.2.3' }, offline] }], hostless: [] }, CARD.hostId);
      fixture.componentRef.setInput('detail', selection);
      await fixture.whenStable();
      const names = root.querySelectorAll<HTMLElement>('[data-testid="fleet-runner-name"]');
      expect(names).toHaveLength(2);
      const probe = document.createElement('span');
      probe.style.color = 'var(--c-emphasis)';
      root.appendChild(probe);
      for (const name of names) expect(getComputedStyle(name).color).toBe(getComputedStyle(probe).color);
      probe.style.color = 'var(--c-ref)';
      expect(getComputedStyle(root.querySelector<HTMLElement>('.c-id')!).color).toBe(getComputedStyle(probe).color);
      probe.style.color = 'var(--c-meta)';
      expect(getComputedStyle(root.querySelector<HTMLElement>('[data-testid="fleet-runner-version-number"]')!).color)
        .toBe(getComputedStyle(probe).color);
    } finally {
      root.remove();
    }
  });
  it.each([390, 1280])('renders host dates as metadata without changing ordinary facts at %ipx', async (width) => {
    await page.viewport(width, 900);
    await loadDesignTokens();
    const fixture = await render();
    const root = fixture.nativeElement as HTMLElement;
    root.style.setProperty('--c-meta', 'rgb(20, 80, 160)');
    root.style.setProperty('--c-meta-dim', 'rgb(30, 40, 50)');
    root.style.setProperty('--c-body', 'rgb(160, 80, 20)');
    document.body.appendChild(root);
    try {
      await fixture.whenStable();
      const probe = document.createElement('span');
      root.appendChild(probe);
      probe.style.color = 'var(--c-meta)';
      for (const id of ['fleet-fact-last-report', 'fleet-fact-registered', 'fleet-fact-added']) {
        const fact = root.querySelector<HTMLElement>(`[data-testid="${id}"]`)!;
        expect(fact.textContent?.trim()).not.toBe('');
        expect(getComputedStyle(fact.querySelector<HTMLElement>('.date')!).color, id).toBe(getComputedStyle(probe).color);
      }
      expect(getComputedStyle(root.querySelector<HTMLElement>('[data-testid="fleet-fact-last-report"] .mut')!).color)
        .toBe(getComputedStyle(probe).color);
      probe.style.color = 'var(--c-body)';
      expect(getComputedStyle(root.querySelector<HTMLElement>('[data-testid="fleet-fact-agents"]')!).color)
        .toBe(getComputedStyle(probe).color);
    } finally {
      root.remove();
    }
  });
  it.each([1280, 390, 320])('renders every URL fact state inside its column at %ipx', async (width) => {
    await page.viewport(width, 900);
    await loadDesignTokens();
    const fixture = await render();
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    try {
      const states = [
        { kind: 'link', href: 'https://a-very-long-hostname-for-the-build-box.example.internal:8443/' },
        { kind: 'none' },
      ] as const;
      for (const origin of states) {
        fixture.componentRef.setInput('origin', origin);
        await fixture.whenStable();
        const fact = root.querySelector<HTMLElement>('[data-testid="fleet-fact-url"]')!;
        expect(fact.textContent, `${width}px: ${origin.kind}`).toContain(
          { link: 'example.internal', none: '—' }[origin.kind],
        );
        expect(root.scrollWidth, `${width}px: ${origin.kind} overflows`).toBeLessThanOrEqual(root.clientWidth);
        expect(fact.scrollWidth, `${width}px: ${origin.kind} fact overflows`).toBeLessThanOrEqual(fact.clientWidth + 1);
      }
    } finally {
      root.remove();
    }
  });

  it.each([390, 320])('stacks connection, subscription usage, runners, then workspaces in that order at %ipx', async (width) => {
    await loadDesignTokens();
    const fixture = await render({ ...CARD, subscriptionPaces: [PACE] });
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(width, 1400);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      expect(root.scrollWidth, `${width}px: the detail overflows horizontally`).toBeLessThanOrEqual(root.clientWidth);
      const order = ['fleet-connection', 'fleet-subscriptions', 'fleet-runners', 'fleet-workspaces'];
      const boxes = order.map((testid) => root.querySelector<HTMLElement>(`[data-testid="${testid}"]`)!.getBoundingClientRect());
      for (let i = 1; i < boxes.length; i++) {
        expect(boxes[i].top, `${width}px: ${order[i]} does not sit below ${order[i - 1]}`).toBeGreaterThanOrEqual(boxes[i - 1].bottom - 1);
      }
      for (const [i, box] of boxes.entries()) {
        expect(box.right, `${width}px: ${order[i]} leaves the viewport`).toBeLessThanOrEqual(width);
      }
    } finally {
      root.remove();
    }
  });
});

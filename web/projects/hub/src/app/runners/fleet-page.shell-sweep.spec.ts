import type { HubRunner } from '../core/runners.domain';
import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { commands, page, userEvent } from 'vitest/browser';

import { firstFleetId, fleetList, resolveSelection } from './fleet-page.model';
import { FleetView } from './fleet-view';
import { type HostCard, groupHostRows } from './host-rows.model';
import { NO_HOST_VERBS } from './host-verbs.model';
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


/**
 * The desktop Fleet tab (the tooled half of `blizzard-context:/verification/blizzard.md`'s
 * `web:shell-sweep` method) — a real, headless-Chromium proof that the host list and the selected
 * host's detail sit side by side at 1280px, the title-bar actions are on screen and hit-testable,
 * the detail pane scrolls inside itself, and nothing overflows horizontally at 1280px or 1024px.
 * jsdom never lays out the split, so this is a claim `web:unit-test` cannot make good on
 * (`bzh:visual-change-needs-a-render`).
 *
 * Excluded from the default `ng test hub` run — run it via `npm run shell-sweep`.
 */
async function loadDesignTokens(): Promise<void> {
  const css = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
  const styleEl = document.createElement('style');
  styleEl.textContent = css;
  document.head.appendChild(styleEl);
}

const NOW = new Date().toISOString();

const ROW: RunnerRow = {
  ...REGISTRY,
  runner_id: 'rn_base',
  runner_name: 'base',
  added_at: NOW,
  connection: 'online',
  workspace_id: 'ws_a',
  registered_at: NOW,
  last_seen_at: NOW,
  nowMs: Date.parse(NOW),
  served: ['Default'],
  unassigned: false,
  unresolved: [],
  bindingLines: [],
  subscriptionName: null,
  online: true,
  hub_paused: false,
  locally_paused: false,
  env_capacity: 4,
  used: 1,
  claims: [{ chunkId: 'ch_01claim000000000000000000000', shortId: 'C-01CLAIM0000000000000000', nodeId: 'nd_1', node: 'build', status: 'running' }],
  subscriptionPaces: [],
};

const LONG = 'workspace-with-a-genuinely-long-operator-chosen-identifier';
const card = (id: string, name: string, over: Partial<HostCard> = {}): HostCard => ({
  hostId: id,
  hostName: name,
  online: true,
  connection: 'online',
  reportLabel: 'seen 4s ago',
  url: 'https://build-host.example.com:8431',
  urls: ['https://build-host.example.com:8431'],
  enrolled: true,
  registeredAt: NOW,
  addedAt: NOW,
  addedBy: 'paul',
  lastSeenLabel: 'now',
  reportedAgo: '4s ago',
  heldChunks: new Map([
    [LONG, [{ chunkId: 'ch_1', shortRef: 'C-0001', nodeId: 'nd_1', step: 'build', runnerId: 'rn_1', runnerName: 'runner-alpha', environments: 1 }]],
  ]),
  workspaces: [{ workspaceId: LONG, capacity: 6, inUse: 1, flag: null, environments: [] }],
  subscriptionPaces: [],
  ...over,
});
const CARDS = [
  card('hs_01KXKVVF1J3D6H6VYZ3XYNONLN', 'build-host-with-a-genuinely-long-operator-chosen-name'),
  card('hs_01KXKVVF1J3D6H6VYZ3XYNOFFL', 'offline-box', { online: false, connection: 'offline' }),
];
const row = (id: string, name: string, hostId: string | null): RunnerRow => ({
  ...ROW,
  runner_id: id,
  runner_name: name,
  host_id: hostId,
  bindingLines: hostId ? [{ project: 'Blizzard', workspaceId: LONG, agentsInUse: 1, unreported: false }] : [],
});
const ROWS = [
  row('rn_01KXKVVF1J3D6H6VYZ3XYNALFA', 'runner-alpha', CARDS[0].hostId),
  row('rn_01KXKVVF1J3D6H6VYZ3XYNBRAV', 'runner-bravo', CARDS[0].hostId),
  row('rn_01KXKVVF1J3D6H6VYZ3XYNSOLO', 'solo', null),
];

function client(): QueryClient {
  return new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
}

describe('desktop Fleet tab layout shell sweep (web:shell-sweep)', () => {
  it.each([1280, 390, 320])('divides a selected hostless runner’s held chunks and keeps their links usable at %ipx', async (width) => {
    await page.viewport(width, 900);
    await loadDesignTokens();
    await TestBed.configureTestingModule({
      imports: [FleetView],
      providers: [provideZonelessChangeDetection(), provideRouter([]), provideTanStackQuery(client())],
    }).compileComponents();
    const solo = {
      ...row('rn_solo', 'solo', null),
      claims: [
        { chunkId: 'ch_first', shortId: 'C-FIRST', nodeId: 'nd_1', node: 'build', status: 'running' as const },
        { chunkId: 'ch_second', shortId: 'C-SECOND', nodeId: 'nd_1', node: 'deliver', status: 'delivering' as const },
      ],
    };
    const groups = groupHostRows([solo], []);
    const fixture = TestBed.createComponent(FleetView);
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('list', fleetList(groups));
    fixture.componentRef.setInput('selectedId', solo.runner_id);
    fixture.componentRef.setInput('selection', resolveSelection(groups, solo.runner_id));
    const root = fixture.nativeElement as HTMLElement;
    root.style.height = '700px';
    document.body.appendChild(root);
    await fixture.whenStable();
    try {
      const detail = root.querySelector<HTMLElement>('app-hostless-runner-detail')!;
      expect(detail).not.toBeNull();
      const runnerItems = detail.querySelectorAll<HTMLElement>('fleet-kit-divided-list.runner-rows > ul > li');
      expect(runnerItems).toHaveLength(1);
      expect(getComputedStyle(runnerItems[0]).borderTopWidth).toBe('0px');
      expect(getComputedStyle(runnerItems[0]).borderBottomWidth).toBe('0px');
      const claims = detail.querySelectorAll<HTMLElement>('fleet-kit-divided-list.claims > ul > li');
      expect(claims).toHaveLength(2);
      for (const [index, item] of [...claims].entries()) {
        expect(getComputedStyle(item).borderTopWidth).toBe(index === 0 ? '0px' : '1px');
        expect(getComputedStyle(item).borderBottomWidth).toBe('0px');
        const link = item.querySelector<HTMLAnchorElement>('[data-testid="fleet-runner-claim-link"]')!;
        expect(link.getAttribute('href')).toContain(index === 0 ? '/board/chunk/ch_first' : '/board/chunk/ch_second');
        link.scrollIntoView({ block: 'center', inline: 'nearest' });
        const box = link.getBoundingClientRect();
        expect(box.width).toBeGreaterThan(0);
        expect(box.right).toBeLessThanOrEqual(detail.getBoundingClientRect().right + 1);
        if (width < 720) expect(box.height).toBeGreaterThanOrEqual(32);
        expect(link.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2))).toBe(true);
      }
      expect(detail.scrollWidth).toBeLessThanOrEqual(detail.clientWidth);
    } finally {
      root.remove();
    }
  });
  it.each([390, 1280])('renders hostless runner dates as metadata and workspace as body at %ipx', async (width) => {
    await page.viewport(width, 900);
    await loadDesignTokens();
    await TestBed.configureTestingModule({
      imports: [FleetView],
      providers: [provideZonelessChangeDetection(), provideRouter([]), provideTanStackQuery(client())],
    }).compileComponents();
    const solo = row('rn_solo', 'solo', null);
    const groups = groupHostRows([solo], []);
    const fixture = TestBed.createComponent(FleetView);
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('list', fleetList(groups));
    fixture.componentRef.setInput('selectedId', solo.runner_id);
    fixture.componentRef.setInput('selection', resolveSelection(groups, solo.runner_id));
    const root = fixture.nativeElement as HTMLElement;
    root.style.setProperty('--c-meta', 'rgb(20, 80, 160)');
    root.style.setProperty('--c-body', 'rgb(160, 80, 20)');
    document.body.appendChild(root);
    try {
      await fixture.whenStable();
      const probe = document.createElement('span');
      root.appendChild(probe);
      probe.style.color = 'var(--c-meta)';
      for (const id of ['fleet-fact-registered', 'fleet-fact-added']) {
        const fact = root.querySelector<HTMLElement>(`[data-testid="${id}"]`)!;
        expect(fact.textContent?.trim()).not.toBe('');
        expect(getComputedStyle(fact.querySelector<HTMLElement>('.date')!).color, id).toBe(getComputedStyle(probe).color);
      }
      probe.style.color = 'var(--c-body)';
      const workspace = root.querySelector<HTMLElement>('[data-testid="fleet-fact-workspace"]')!;
      expect(workspace.textContent).toBe('ws_a');
      expect(getComputedStyle(workspace).color).toBe(getComputedStyle(probe).color);
    } finally {
      root.remove();
    }
  });
  it.each([390, 1280])('keeps online and offline hostless runner subjects in emphasis at %ipx', async (width) => {
    await page.viewport(width, 900);
    await loadDesignTokens();
    await TestBed.configureTestingModule({
      imports: [FleetView],
      providers: [provideZonelessChangeDetection(), provideRouter([]), provideTanStackQuery(client())],
    }).compileComponents();
    const online = row('rn_online', 'online runner', null);
    const offline = { ...row('rn_offline', 'offline runner', null), online: false, connection: 'offline' as const };
    const groups = groupHostRows([online, offline], []);
    const list = fleetList(groups);
    const fixture = TestBed.createComponent(FleetView);
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('list', list);
    fixture.componentRef.setInput('selectedId', firstFleetId(list));
    fixture.componentRef.setInput('selection', resolveSelection(groups, firstFleetId(list)));
    const root = fixture.nativeElement as HTMLElement;
    root.style.setProperty('--c-emphasis', 'rgb(180, 90, 10)');
    root.style.setProperty('--c-meta', 'rgb(20, 80, 160)');
    document.body.appendChild(root);
    try {
      await fixture.whenStable();
      const names = root.querySelectorAll<HTMLElement>('[data-testid="fleet-card-name"]');
      expect(names).toHaveLength(2);
      const probe = document.createElement('span');
      probe.style.color = 'var(--c-emphasis)';
      root.appendChild(probe);
      for (const name of names) expect(getComputedStyle(name).color).toBe(getComputedStyle(probe).color);
    } finally {
      root.remove();
    }
  });

  it.each([1280, 1024])('lays the split out without horizontal overflow at %ipx', async (width) => {
    await loadDesignTokens();
    await TestBed.configureTestingModule({
      imports: [FleetView],
      providers: [provideZonelessChangeDetection(), provideRouter([]), provideTanStackQuery(client())],
    }).compileComponents();
    const groups = groupHostRows(ROWS, CARDS);
    const list = fleetList(groups);
    const fixture = TestBed.createComponent(FleetView);
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('list', list);
    fixture.componentRef.setInput('selectedId', firstFleetId(list));
    fixture.componentRef.setInput('selection', resolveSelection(groups, firstFleetId(list)));
    fixture.componentRef.setInput('canPause', true);
    fixture.componentRef.setInput('hostVerbs', { ...NO_HOST_VERBS, canAdd: true, canRetire: true });
    const root = fixture.nativeElement as HTMLElement;
    root.style.display = 'block';
    root.style.height = '700px';
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(width, 900);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      const listPane = root.querySelector<HTMLElement>('[data-testid="fleet-list"]')!;
      const detail = root.querySelector<HTMLElement>('[data-testid="fleet-detail"]')!;
      expect(detail.getBoundingClientRect().left, 'detail sits beside the list').toBeGreaterThanOrEqual(
        listPane.getBoundingClientRect().right - 1,
      );
      expect(root.scrollWidth, `page overflows horizontally at ${width}px`).toBeLessThanOrEqual(root.clientWidth);
      expect(detail.scrollWidth, `detail overflows horizontally at ${width}px`).toBeLessThanOrEqual(detail.clientWidth);

      for (const testid of ['host-enroll', 'host-revoke-token', 'host-retire']) {
        const button = root.querySelector<HTMLElement>(`[data-testid="${testid}"]`)!;
        const rect = button.getBoundingClientRect();
        expect(rect.right, `${testid} is off screen at ${width}px`).toBeLessThanOrEqual(window.innerWidth);
        const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
        expect(button.contains(hit), `${testid} is not hit-testable at ${width}px`).toBe(true);
      }

      expect(root.querySelectorAll('[data-testid="fleet-runner"]')).toHaveLength(2);
      expect(root.querySelector('[data-testid="fleet-hostless-heading"]')).not.toBeNull();
    } finally {
      root.remove();
    }
  });

  it.each([1280, 1024])('seats a selected host-less runner\'s slot bar and pace bars inside the detail at %ipx', async (width) => {
    await loadDesignTokens();
    await TestBed.configureTestingModule({
      imports: [FleetView],
      providers: [provideZonelessChangeDetection(), provideRouter([]), provideTanStackQuery(client())],
    }).compileComponents();
    const pace = (slug: string, freshness: 'aging' | 'stale', label: string, tag: string) => ({
      slug,
      name: `${slug} — a genuinely long subscription display name`,
      condition: null,
      paceBars: [
        { window: '5h', utilizationPct: 40, elapsedPct: 20 },
        { window: '7d', utilizationPct: 70, elapsedPct: 55 },
      ],
      sampledAt: NOW,
      refreshedLabel: label,
      refreshedTag: tag,
      freshness,
      missReason: null,
    });
    const solo: RunnerRow = {
      ...row('rn_01KXKVVF1J3D6H6VYZ3XYNSOLO', 'solo', null),
      subscriptionPaces: [pace('aging', 'aging', 'refreshed 30m ago', '[30m]'), pace('stale', 'stale', 'refreshed 2h ago', '[2h]')],
    };
    const groups = groupHostRows([solo], []);
    const list = fleetList(groups);
    const fixture = TestBed.createComponent(FleetView);
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('list', list);
    fixture.componentRef.setInput('selectedId', solo.runner_id);
    fixture.componentRef.setInput('selection', resolveSelection(groups, solo.runner_id));
    fixture.componentRef.setInput('canPause', true);
    const root = fixture.nativeElement as HTMLElement;
    root.style.display = 'block';
    root.style.height = '700px';
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(width, 900);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      const detail = root.querySelector<HTMLElement>('[data-testid="fleet-detail"]')!;
      const bar = root.querySelector<HTMLElement>('[data-testid="fleet-runner-slot-bar"]')!;
      expect(bar.getBoundingClientRect().right, 'slot bar is past the detail').toBeLessThanOrEqual(detail.getBoundingClientRect().right + 1);
      const bars = root.querySelectorAll<HTMLElement>('[data-testid="fleet-runner-subscription-groups"] [data-testid="runner-pace-bar"]');
      expect(bars).toHaveLength(4);
      for (const b of bars) {
        expect(b.getBoundingClientRect().right, 'a pace bar is past the detail').toBeLessThanOrEqual(detail.getBoundingClientRect().right + 1);
      }
      expect(detail.scrollWidth, `detail overflows horizontally at ${width}px`).toBeLessThanOrEqual(detail.clientWidth);
      const aging = root.querySelector<HTMLElement>('[data-subscription-slug="aging"] [data-testid="subscription-pace-group-refreshed"]')!;
      const stale = root.querySelector<HTMLElement>('[data-subscription-slug="stale"] [data-testid="subscription-pace-group-refreshed"]')!;
      expect(getComputedStyle(aging).color).not.toBe(getComputedStyle(stale).color);
      expect(getComputedStyle(aging).color).not.toBe(getComputedStyle(root).color);
    } finally {
      root.remove();
    }
  });

  it.each([1280, 390])("starts an idle runner's status line on its own heading's line at %ipx", async (width) => {
    await page.viewport(width, 900);
    await loadDesignTokens();
    await TestBed.configureTestingModule({
      imports: [FleetView],
      providers: [provideZonelessChangeDetection(), provideRouter([]), provideTanStackQuery(client())],
    }).compileComponents();
    const groups = groupHostRows(ROWS.map((r) => ({ ...r, used: 0, claims: [] })), CARDS);
    const list = fleetList(groups);
    const fixture = TestBed.createComponent(FleetView);
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('list', list);
    fixture.componentRef.setInput('selectedId', firstFleetId(list));
    fixture.componentRef.setInput('selection', resolveSelection(groups, firstFleetId(list)));
    const root = fixture.nativeElement as HTMLElement;
    root.style.display = 'block';
    root.style.height = '700px';
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      const textLeft = (el: Element): number => {
        const range = document.createRange();
        range.selectNodeContents(el);
        return range.getBoundingClientRect().left;
      };
      const held = [...root.querySelectorAll<HTMLElement>('[data-testid="fleet-runner"] .held')];
      expect(held).toHaveLength(2);
      for (const box of held) {
        const status = box.querySelector('[data-testid="fleet-runner-no-claims"]')!;
        expect(textLeft(status)).toBeCloseTo(box.getBoundingClientRect().left, 0);
      }
    } finally {
      root.remove();
    }
  });

  it('rings a keyboard-focused bare card, and not a clicked one', async () => {
    await loadDesignTokens();
    await TestBed.configureTestingModule({
      imports: [FleetView],
      providers: [provideZonelessChangeDetection(), provideRouter([]), provideTanStackQuery(client())],
    }).compileComponents();
    const groups = groupHostRows(ROWS, CARDS);
    const list = fleetList(groups);
    const fixture = TestBed.createComponent(FleetView);
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('list', list);
    fixture.componentRef.setInput('selectedId', firstFleetId(list));
    fixture.componentRef.setInput('selection', resolveSelection(groups, firstFleetId(list)));
    fixture.componentRef.setInput('canPause', true);
    const root = fixture.nativeElement as HTMLElement;
    root.style.display = 'block';
    root.style.height = '700px';
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(1280, 900);
      const listbox = root.querySelector<HTMLElement>('[role="listbox"]')!;
      const cards = root.querySelectorAll<HTMLElement>('fleet-kit-select-row');
      const outline = (el: HTMLElement) => getComputedStyle(el).outlineStyle;

      await userEvent.click(cards[1]);
      expect(document.activeElement).toBe(listbox);
      expect(cards[1].getAttribute('data-active')).toBe('true');
      expect(outline(cards[1])).toBe('none');

      await userEvent.keyboard('{ArrowUp}');
      expect(cards[0].getAttribute('data-active')).toBe('true');
      expect(outline(cards[0])).toBe('solid');
      expect(outline(cards[1])).toBe('none');
      expect(outline(listbox)).toBe('none');
      listbox.blur();
      expect(outline(cards[0])).toBe('none');
    } finally {
      root.remove();
    }
  });
});

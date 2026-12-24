import { runnerCapability } from '../core/runners.builders';
import type { HubRunner } from '../core/runners.domain';
import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { FLEET_MARKS, NO_FLEET_MARKS } from 'fleet/core';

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


const NOW = new Date().toISOString();

const row = (id: string, over: Partial<RunnerRow> = {}): RunnerRow => ({
  ...REGISTRY,
  runner_id: id,
  runner_name: `${id}-name`,
  added_at: NOW,
  connection: over.online === false ? 'offline' : 'online',
  workspace_id: 'ws_a',
  registered_at: NOW,
  last_seen_at: NOW,
  online: true,
  hub_paused: false,
  locally_paused: false,
  claims: [],
  used: 0,
  subscriptionPaces: [],
  nowMs: Date.parse(NOW),
  served: [],
  unassigned: false,
  unresolved: [],
  bindingLines: [],
  subscriptionName: null,
  ...over,
});


const CARD: HostCard = {
  hostId: 'h1',
  hostName: 'build-box',
  online: true,
  connection: 'online',
  reportLabel: 'seen 4s ago',
  url: null,
  urls: [],
  enrolled: true,
  registeredAt: null,
  addedAt: '2026-01-01T00:00:00Z',
  addedBy: null,
  lastSeenLabel: 'never',
  reportedAgo: null,
  heldChunks: new Map(),
  workspaces: [
    { workspaceId: 'ws-1', capacity: 3, inUse: 2, flag: null, environments: [] },
    { workspaceId: 'ws-2', capacity: null, inUse: 0, flag: null, environments: [] },
  ],
  subscriptionPaces: [],
};

const binding = (agentsInUse: number, project = 'Blizzard') => ({
  project,
  workspaceId: 'ws-1',
  agentsInUse,
  unreported: false,
});

describe('RunnerPanelView', () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [RunnerPanelView],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
  });

  async function render(rows: readonly RunnerRow[], cards: readonly HostCard[] = []): Promise<HTMLElement> {
    const fixture = TestBed.createComponent(RunnerPanelView);
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('rows', rows);
    fixture.componentRef.setInput('cards', cards);
    await fixture.whenStable();
    return fixture.nativeElement as HTMLElement;
  }

  const label = (el: Element | null) => el?.querySelector('[data-testid="slot-bar-gauge"]')?.getAttribute('title');

  it('renders each row with its name, liveness and paused state — off plain inputs alone', async () => {
    const el = await render([row('rn_online'), row('rn_paused', { hub_paused: true }), row('rn_local', { locally_paused: true })]);

    expect(el.querySelectorAll('[data-testid="runner"]')).toHaveLength(3);
    const online = el.querySelector('[data-runner="rn_online"]')!;
    expect(online.getAttribute('data-online')).toBe('true');
    expect(online.querySelector('[data-testid="runner-name"]')?.textContent).toContain('rn_online-name');
    expect(el.querySelector('[data-runner="rn_paused"] [data-testid="runner-hub-paused"]')).not.toBeNull();
    expect(el.querySelector('[data-runner="rn_local"] [data-testid="runner-locally-paused"]')).not.toBeNull();
  });

  it('glyphs each brake after the name, outside its link — pause for the runner, stop for the hub', async () => {
    const el = await render([row('rn_free'), row('rn_both', { hub_paused: true, locally_paused: true })]);

    expect(el.querySelector('[data-runner="rn_free"] fleet-kit-glyph')).toBeNull();
    const name = el.querySelector('[data-runner="rn_both"] [data-testid="runner-name"]')!;
    const hub = name.querySelector('[data-testid="runner-hub-paused"]');
    const local = name.querySelector('[data-testid="runner-locally-paused"]');
    expect(hub?.getAttribute('data-glyph')).toBe('stop');
    expect(local?.getAttribute('data-glyph')).toBe('pause');
    expect(hub?.getAttribute('title')).toBe('Paused by the hub — no new claims');
    expect(name.querySelector('[data-testid="runner-fleet-link"] fleet-kit-glyph')).toBeNull();
    expect(el.querySelector('fleet-kit-badge')).toBeNull();
  });

  it('lights each runner — steady green online, steady yellow when either brake holds it, blinking red offline', async () => {
    const el = await render([
      row('rn_up'),
      row('rn_held', { locally_paused: true }),
      row('rn_stopped', { hub_paused: true }),
      row('rn_down', { online: false, hub_paused: true }),
    ]);

    const tone = (id: string) => el.querySelector(`[data-runner="${id}"] [data-testid="runner-light"]`)?.getAttribute('data-tone');
    expect(['rn_up', 'rn_held', 'rn_stopped', 'rn_down'].map(tone)).toEqual(['green', 'amber', 'amber', 'red']);
    expect(el.querySelector('[data-runner="rn_up"] .beacon')?.classList.contains('hold')).toBe(true);
    expect(['rn_up', 'rn_held', 'rn_stopped'].map((id) => el.querySelector(`[data-runner="${id}"]`)?.classList.contains('paused'))).toEqual([
      false,
      true,
      true,
    ]);
    expect(el.querySelector('[data-runner="rn_down"] .beacon')?.classList.contains('step')).toBe(true);
  });

  it('names a spend-ceiling escalation reason on the locally-paused badge', async () => {
    const el = await render([row('rn_ceiling', { locally_paused: true, locally_paused_reason: 'spend ceiling $5.00 reached' })]);

    expect(el.querySelector('[data-testid="runner-locally-paused"]')?.getAttribute('title')).toBe('spend ceiling $5.00 reached');
  });

  it('shows a never-connected runner with a hollow mark and the seen label, not a beacon or a badge', async () => {
    const el = await render([
      row('rn_new', { connection: 'never_connected', online: false, workspace_id: null, registered_at: null, last_seen_at: null }),
      row('rn_gone', { online: false }),
    ]);

    const fresh = el.querySelector('[data-runner="rn_new"]')!;
    expect(fresh.getAttribute('data-connection')).toBe('never_connected');
    expect(fresh.classList.contains('offline')).toBe(false);
    expect(fresh.querySelector('[data-testid="runner-light"] .hollow')).not.toBeNull();
    expect(fresh.querySelector('fleet-kit-beacon')).toBeNull();
    expect(fresh.querySelector('[data-testid="runner-seen"]')?.textContent).toBe('[never]');
    expect(fresh.querySelector('[data-testid="runner-seen"]')?.getAttribute('title')).toBe('never connected');
    expect(fresh.querySelector('[data-testid="runner-never-connected"]')).toBeNull();
    expect(el.querySelector('[data-runner="rn_gone"]')?.classList.contains('offline')).toBe(true);
  });

  it('drops everything the Fleet tab owns: id, projects, claims, bars and buttons', async () => {
    const el = await render(
      [
        row('rn_full', {
          claims: [{ chunkId: 'ch_01', shortId: 'C-01', nodeId: 'nd_1', node: 'build', status: 'running' }],
          served: ['Blizzard'],
          env_capacity: 4,
          used: 2,
          gates: ['build'],
          capabilities: [runnerCapability({ harness_id: 'claude', version: '1', tiers: [], default: true, available: true })],
          bindingLines: [binding(1)],
        }),
      ],
      [CARD],
    );

    for (const testid of [
      'runner-id',
      'runner-claim',
      'runner-claims',
      'runner-slot-bar',
      'runner-subscription-groups',
      'runner-capabilities-group',
      'runner-gates-group',
      'runner-toggle',
      'host-card',
    ]) {
      expect(el.querySelector(`[data-testid="${testid}"]`), testid).toBeNull();
    }
    expect(el.querySelector('fleet-kit-button')).toBeNull();
  });

  it('draws one env strip per pool — each host workspace reporting a capacity, then each host-less pool', async () => {
    const el = await render(
      [row('rn_hosted', { host_id: 'h1', bindingLines: [binding(1)] }), row('rn_solo', { env_capacity: 4, used: 1 })],
      [CARD],
    );

    const strips = [...el.querySelectorAll('[data-testid="runner-env-strip"]')];
    expect(strips.map((strip) => strip.querySelector('[data-testid="slot-bar-name"]')?.textContent?.trim())).toEqual(['ws-1', 'ws_a']);
    expect(strips.map(label)).toEqual(['2/3 envs', '1/4 envs']);
  });

  it('omits the env strip when nothing reports a capacity', async () => {
    const el = await render([row('rn_solo', { env_capacity: null })]);

    expect(el.querySelector('[data-testid="runner-env-strip"]')).toBeNull();
  });

  it('draws one agents bar per runner, and none for a runner declaring none', async () => {
    const el = await render(
      [row('rn_bound', { host_id: 'h1', agents: 3, bindingLines: [binding(2, 'blizzard'), binding(0, 'winter')] }), row('rn_solo')],
      [CARD],
    );

    const bars = [...el.querySelectorAll('[data-runner="rn_bound"] [data-testid="runner-agents"]')];
    expect(bars.map((bar) => bar.querySelector('[data-testid="slot-bar-name"]')?.textContent?.trim())).toEqual(['agents']);
    expect(bars.map(label)).toEqual(['2/3 agents']);
    expect(el.querySelector('[data-runner="rn_solo"] [data-testid="runner-agents"]')).toBeNull();
  });

  it('groups the runners and env strips under a heading per host, the host-less last, with no host repeated on a row', async () => {
    const other: HostCard = { ...CARD, hostId: 'h2', hostName: 'xps', workspaces: [] };
    const el = await render([row('rn_solo'), row('rn_xps', { host_id: 'h2' }), row('rn_hosted', { host_id: 'h1' })], [CARD, other]);

    const groups = [...el.querySelectorAll('[data-testid="runner-host-group"]')];
    expect(groups.map((group) => group.querySelector('[data-testid="runner-host-heading"]')?.textContent?.trim())).toEqual([
      'build-box',
      'xps',
      'unhosted',
    ]);
    expect(groups.map((group) => [...group.querySelectorAll('[data-testid="runner"]')].map((r) => r.getAttribute('data-runner')))).toEqual([
      ['rn_hosted'],
      ['rn_xps'],
      ['rn_solo'],
    ]);
    expect(groups[0].querySelectorAll('[data-testid="runner-env-strip"]')).toHaveLength(1);
    expect(groups[1].querySelector('[data-testid="runner-env-strip"]')).toBeNull();
    expect(el.querySelector('[data-testid="runner-host"]')).toBeNull();
    expect(el.querySelector('[data-testid="runner-host-link"]')).toBeNull();
  });

  it('labels the panel the fleet registry', async () => {
    const el = await render([row('rn_solo')]);

    expect(el.querySelector('[data-testid="runner-panel"]')?.textContent).toMatch(/fleet registry/i);
  });

  it('on the phone, links each host heading to its host and each runner card to the runner itself', async () => {
    const fixture = TestBed.createComponent(RunnerPanelView);
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('mobileOverview', true);
    fixture.componentRef.setInput('rows', [row('rn_hosted', { host_id: 'h1' }), row('rn_solo')]);
    fixture.componentRef.setInput('cards', [CARD]);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    const links = [...el.querySelectorAll('[data-testid="runner-host-link"]')];
    expect(links.map((link) => [link.textContent?.trim(), link.getAttribute('href')])).toEqual([['build-box', '/fleet/h1']]);
    expect(el.querySelector('[data-runner="rn_hosted"] [data-testid="runner-card-link"]')?.getAttribute('href')).toBe('/fleet/rn_hosted');
  });

  it('links each name to the Fleet tab — a hosted runner to its host, a host-less one to itself — with no footer link', async () => {
    const el = await render([row('rn_hosted', { host_id: 'h1' }), row('rn_solo')], [CARD]);

    const href = (id: string) => el.querySelector(`[data-runner="${id}"] [data-testid="runner-fleet-link"]`)?.getAttribute('href');
    expect(href('rn_hosted')).toBe('/fleet/h1');
    expect(href('rn_solo')).toBe('/fleet/rn_solo');
    expect(el.querySelector('[data-runner="rn_solo"] [data-testid="runner-fleet-link"]')?.textContent?.trim()).toBe('rn_solo-name');
    expect(el.querySelectorAll('[data-testid="runner-fleet-link"]')).toHaveLength(2);
  });

  it('leads with one pace line per distinct subscription, its reading’s age under its name and its figures in each window’s tooltip, then the runners, then the env strips', async () => {
    const paces = [
      {
        slug: 'claude',
        name: 'Claude Max',
        paceBars: [{ window: '5h', utilizationPct: 90, elapsedPct: 40 }],
        condition: null,
        sampledAt: NOW,
        refreshedLabel: 'refreshed 50s ago',
        refreshedTag: '[50s]',
        freshness: 'fresh' as const,
        missReason: null,
      },
    ];
    const el = await render([row('rn_hosted', { host_id: 'h1' })], [{ ...CARD, subscriptionPaces: paces }]);

    const order = [...el.querySelectorAll('[data-testid="runner-subscriptions"], [data-testid="runner-list"], .envs')].map((n) =>
      n.getAttribute('data-testid') ?? 'envs',
    );
    expect(order).toEqual(['runner-subscriptions', 'runner-list', 'envs']);
    const subs = el.querySelectorAll('[data-testid="runner-subscription"]');
    expect(subs).toHaveLength(1);
    expect(subs[0].querySelector('[data-testid="subscription-blocks-name"]')?.textContent?.trim()).toBe('Claude Max');
    expect(subs[0].querySelector('[data-testid="subscription-blocks-age"]')?.textContent?.trim()).toBe('[50s]');
    const window = subs[0].querySelector('[data-testid="subscription-blocks-window"]')!;
    expect(window.querySelector('[role="img"]')?.getAttribute('title')).toBe('5h · 90% used · 40% of window');
    expect(window.classList.contains('ahead')).toBe(true);
    expect(window.querySelectorAll('.cell.on')).toHaveLength(9);
  });

  it('folds the pace lines of hosts sharing an account fingerprint into one, counting its runners', async () => {
    const pace = {
      slug: 'claude',
      name: 'Claude Max',
      paceBars: [],
      condition: null,
      sampledAt: NOW,
      refreshedLabel: 'refreshed 50s ago',
      refreshedTag: '[50s]',
      freshness: 'fresh' as const,
      missReason: null,
    };
    const other: HostCard = { ...CARD, hostId: 'h2', hostName: 'xps', subscriptionPaces: [pace] };
    const fixture = TestBed.createComponent(RunnerPanelView);
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('rows', [row('rn_a', { host_id: 'h1' }), row('rn_b', { host_id: 'h2' })]);
    fixture.componentRef.setInput('cards', [{ ...CARD, subscriptionPaces: [pace] }, other]);
    fixture.componentRef.setInput('subscriptions', [
      {
        fingerprint: 'fp',
        members: [
          { hostId: 'h1', hostName: 'build-box', runnerId: null, slug: 'claude' },
          { hostId: 'h2', hostName: 'xps', runnerId: null, slug: 'claude' },
        ],
        runnerCount: 2,
        sampledAt: NOW,
        windows: [],
        lapsed: false,
      },
    ]);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    const names = [...el.querySelectorAll('[data-testid="subscription-blocks-name"]')].map((n) => n.textContent?.trim());
    expect(names).toEqual(['Claude Max (2)']);
    expect(el.querySelector('[data-testid="runner-subscription"]')?.getAttribute('data-host')).toBe('build-box, xps');
  });

  it('shows the empty state for no rows once loaded', async () => {
    const fixture = TestBed.createComponent(RunnerPanelView);
    fixture.componentRef.setInput('state', 'empty');
    fixture.componentRef.setInput('rows', []);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="runners-empty"]')).not.toBeNull();
    expect(el.querySelector('[data-testid="runner-env-strip"]')).toBeNull();
  });

  it('withholds the empty copy while the registry read is pending, and shows an error when it fails', async () => {
    const pending = TestBed.createComponent(RunnerPanelView);
    pending.componentRef.setInput('state', 'loading');
    pending.componentRef.setInput('rows', []);
    await pending.whenStable();
    expect((pending.nativeElement as HTMLElement).querySelector('[data-testid="runners-empty"]')).toBeNull();
    expect((pending.nativeElement as HTMLElement).querySelector('[data-testid="runners-loading"]')).not.toBeNull();

    const failed = TestBed.createComponent(RunnerPanelView);
    failed.componentRef.setInput('state', 'error');
    failed.componentRef.setInput('rows', []);
    await failed.whenStable();
    expect((failed.nativeElement as HTMLElement).querySelector('[data-testid="runners-error"]')).not.toBeNull();
  });

  describe('seen tag (bzh:utc-instants)', () => {
    const REF = Date.parse('2026-07-16T12:00:00.000Z');

    it('reads a fresh heartbeat as a bracketed age, the words in its tooltip', async () => {
      const el = await render([row('r1', { last_seen_at: '2026-07-16T11:59:55.000Z', nowMs: REF })]);

      const seen = el.querySelector('[data-testid="runner-seen"]');
      expect(seen?.textContent).toBe('[5s]');
      expect(seen?.getAttribute('title')).toBe('seen 5s ago');
    });

    it('does not render a confident 0s for a stamp hours in the future — a dash, offline in its tooltip', async () => {
      const el = await render([row('r1', { last_seen_at: '2026-07-16T17:00:00.000Z', online: false, nowMs: REF })]);

      const seen = el.querySelector('[data-testid="runner-seen"]');
      expect(seen?.textContent).toBe('[—]');
      expect(seen?.getAttribute('title')).toBe('offline');
    });
  });

  /*
   * The hub brake the phone's Fleet tab turns on (`canPause`) — off by default, so the board
   * rail stays a glance with no buttons (above).
   */
  describe('pause/resume toggle', () => {
    async function renderToggles(over: Partial<Record<'pendingRunnerIds' | 'actionError', unknown>> = {}) {
      const fixture = TestBed.createComponent(RunnerPanelView);
      fixture.componentRef.setInput('state', 'ready');
      fixture.componentRef.setInput('rows', [row('rn_live'), row('rn_held', { hub_paused: true })]);
      fixture.componentRef.setInput('canPause', true);
      for (const [name, value] of Object.entries(over)) fixture.componentRef.setInput(name, value);
      await fixture.whenStable();
      return { fixture, el: fixture.nativeElement as HTMLElement };
    }

    const toggle = (el: HTMLElement, id: string) =>
      el.querySelector<HTMLButtonElement>(`[data-runner="${id}"] [data-testid="runner-toggle"]`);

    it("labels each runner's toggle by its hub brake — Pause while it runs, Resume once held", async () => {
      const { el } = await renderToggles();

      expect(toggle(el, 'rn_live')?.textContent?.trim()).toBe('Pause');
      expect(toggle(el, 'rn_live')?.getAttribute('aria-label')).toBe('Pause rn_live-name (rn_live) at the hub');
      expect(toggle(el, 'rn_held')?.textContent?.trim()).toBe('Resume');
    });

    it('emits togglePause with the tapped runner\'s row', async () => {
      const { fixture, el } = await renderToggles();
      const emitted: RunnerRow[] = [];
      fixture.componentInstance.togglePause.subscribe((r) => emitted.push(r));

      toggle(el, 'rn_held')?.click();

      expect(emitted.map((r) => r.runner_id)).toEqual(['rn_held']);
    });

    it('disables only a runner whose pause/resume is in flight', async () => {
      const { el } = await renderToggles({ pendingRunnerIds: ['rn_live'] });

      expect(toggle(el, 'rn_live')?.disabled).toBe(true);
      expect(toggle(el, 'rn_held')?.disabled).toBe(false);
    });

    it('reports a failure in a visible notice above the runners, and none without one', async () => {
      const failed = await renderToggles({ actionError: 'runner already paused' });
      expect(failed.el.querySelector('[data-testid="runner-action-error"]')?.textContent).toBe('runner already paused');

      const quiet = await renderToggles();
      expect(quiet.el.querySelector('[data-testid="runner-action-error"]')).toBeNull();
    });
  });

  it.each([false, true])("draws a host's and a runner's marks beside their names, mobile overview %s", async (mobileOverview) => {
    TestBed.overrideProvider(FLEET_MARKS, { useValue: signal({
      ...NO_FLEET_MARKS,
      host: new Map([['h1', { emoji: '🏠', iconUrl: null }]]),
      runner: new Map([['rn_1', { emoji: '🤖', iconUrl: null }]]),
    }) });
    const fixture = TestBed.createComponent(RunnerPanelView);
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('mobileOverview', mobileOverview);
    fixture.componentRef.setInput('rows', [row('rn_1', { host_id: 'h1' })]);
    fixture.componentRef.setInput('cards', [CARD]);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('[data-testid="runner-host-link"]') !== null).toBe(mobileOverview);
    expect(el.querySelector('[data-testid="runner-host-heading"]')?.textContent?.trim()).toBe('🏠build-box');
    expect(el.querySelector('[data-testid="runner-fleet-link"]')?.textContent).toBe('🤖rn_1-name');
  });
});

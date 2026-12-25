import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { FLEET_MARKS, NO_FLEET_MARKS } from 'fleet/core';

import type { WorkspaceRow } from 'fleet/host';
import { stubHubClient, type RequestClientStub } from 'fleet/testing';
import { type HostDetailVm, resolveSelection } from './fleet-page.model';
import { HostDetail } from './host-detail';
import type { HostCard } from './host-rows.model';
import type { RunnerRow } from './runner-rows.model';
import { hubRunner } from '../core/runners.builders';

function card(over: Partial<HostCard> = {}): HostCard {
  return {
    hostId: 'hs_AAAA1111',
    hostName: 'atlas',
    online: true,
    connection: 'online',
    reportLabel: 'seen 4s ago',
    workspaces: [],
    subscriptionPaces: [],
    url: 'https://atlas.example',
    urls: ['https://atlas.example'],
    enrolled: true,
    registeredAt: '2026-01-02T03:04:05Z',
    addedAt: '2026-01-01T00:00:00Z',
    addedBy: 'paul',
    lastSeenLabel: 'Jul 16 11:59',
    reportedAgo: '[4s]',
    heldChunks: new Map(),
    ...over,
  };
}

function row(id: string, agents: number, agentsInUse: number): RunnerRow {
  return {
    ...hubRunner({ runner_id: id, runner_name: `name-${id}`, agents }),
    claims: [],
    used: 0,
    nowMs: 0,
    served: [],
    unresolved: [],
    unassigned: false,
    subscriptionPaces: [],
    subscriptionName: null,
    bindingLines: [{ project: 'p', workspaceId: 'ws_a', unreported: false, agentsInUse }],
  };
}

function vm(c: HostCard, rows: readonly RunnerRow[] = []): HostDetailVm {
  const sel = resolveSelection({ cards: [{ card: c, rows }], hostless: [] }, c.hostId);
  if (sel?.kind !== 'host') throw new Error('expected a host');
  return sel;
}

const ws = (id: string, capacity: number | null, inUse: number): WorkspaceRow => ({
  workspaceId: id,
  capacity,
  inUse,
  flag: null,
  environments: [],
});

const text = (el: HTMLElement, testid: string) =>
  el.querySelector(`[data-testid="${testid}"]`)?.textContent?.replace(/\s+/g, ' ').trim();

describe('HostDetail', () => {
  let client: RequestClientStub;

  beforeEach(async () => {
    client = stubHubClient({});
    await TestBed.configureTestingModule({
      imports: [HostDetail],
      providers: [provideZonelessChangeDetection(), provideRouter([]), provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } }))],
    }).compileComponents();
  });

  afterEach(() => client.restore());

  async function render(detail: HostDetailVm): Promise<HTMLElement> {
    const fixture = TestBed.createComponent(HostDetail);
    fixture.componentRef.setInput('detail', detail);
    fixture.componentRef.setInput('origin', detail.card.url ? { kind: 'link', href: detail.card.url } : { kind: 'none' });
    await fixture.whenStable();
    return fixture.nativeElement as HTMLElement;
  }

  it('titles a live host with its state and the age of its last report', async () => {
    const el = await render(vm(card()));

    expect(text(el, 'fleet-detail-state')).toBe('ONLINE');
    expect(text(el, 'fleet-detail-report')).toBe('[4s]');
  });

  it('renders the distinct registered and added record values, including never registered', async () => {
    const base = vm(card());
    const facts = [
      { label: 'Registered', value: 'Jan 2 03:04', dateRole: 'registered' as const, testid: 'fleet-fact-registered' },
      { label: 'Added', value: 'Jan 1 00:00 by paul', dateRole: 'added' as const, testid: 'fleet-fact-added' },
    ];
    const el = await render({ ...base, facts });
    expect(text(el, 'fleet-fact-registered')).toBe('Jan 2 03:04');
    expect(text(el, 'fleet-fact-added')).toBe('Jan 1 00:00 by paul');

    const unregistered = await render(vm(card({ registeredAt: null })));
    expect(text(unregistered, 'fleet-fact-registered')).toBe('never');
  });

  it('says never reported only for a never-connected host, and states no age it cannot read', async () => {
    const never = await render(vm(card({ online: false, connection: 'never_connected', reportedAgo: null })));
    expect(text(never, 'fleet-detail-state')).toBe('NEVER CONNECTED');
    expect(text(never, 'fleet-detail-report')).toBe('never reported');

    const skewed = await render(vm(card({ reportedAgo: null })));
    expect(text(skewed, 'fleet-detail-state')).toBe('ONLINE');
    expect(skewed.querySelector('[data-testid="fleet-detail-report"]')).toBeNull();
    expect(text(skewed, 'fleet-fact-last-report')).toBe('Jul 16 11:59');
  });

  it('states the connection: last report with its age, URL, token enrollment as plain text, and its agents busy of declared', async () => {
    const el = await render(vm(card(), [row('rn_1', 2, 1), row('rn_2', 3, 2)]));

    expect(text(el, 'fleet-fact-last-report')).toBe('Jul 16 11:59 [4s]');
    expect(text(el, 'fleet-fact-url')).toBe('https://atlas.example');
    const link = el.querySelector('[data-testid="fleet-fact-url"] a');
    expect(link?.getAttribute('href')).toBe('https://atlas.example');
    expect(link?.getAttribute('target')).toBe('_blank');
    expect(link?.getAttribute('rel')).toBe('noopener noreferrer');
    expect(text(el, 'fleet-fact-token')).toBe('ENROLLED');
    expect(el.querySelector('[data-testid="fleet-fact-token"] fleet-kit-badge')?.getAttribute('data-tone')).toBe('done');
    expect(el.querySelector('[data-testid="fleet-fact-token"] .badge.pill')).toBeNull();
    expect(text(el, 'fleet-fact-agents')).toBe('3 / 5');

    const hostless = await render(vm(card({ url: null })));
    expect(text(hostless, 'fleet-fact-url')).toBe('—');
    expect(hostless.querySelector('[data-testid="fleet-fact-url"] a')).toBeNull();

    const unenrolled = await render(vm(card({ enrolled: false })));
    expect(text(unenrolled, 'fleet-fact-token')).toBe('UNENROLLED');
    expect(unenrolled.querySelector('[data-testid="fleet-fact-token"] fleet-kit-badge')?.getAttribute('data-tone')).toBe('needs');
  });

  it('orders its sections as the board rail does: connection, subscription usage, runners, then workspaces', async () => {
    const pace = {
      slug: 'claude',
      name: 'Claude Max',
      paceBars: [],
      condition: null,
      sampledAt: null,
      refreshedLabel: '',
      refreshedTag: '',
      freshness: 'fresh' as const,
      missReason: null,
    };
    const el = await render(vm(card({ subscriptionPaces: [pace] }), [row('rn_1', 2, 1)]));

    const order = [...el.querySelectorAll('fleet-kit-panel[data-testid]')].map((panel) => panel.getAttribute('data-testid'));
    expect(order).toEqual(['fleet-connection', 'fleet-subscriptions', 'fleet-runners', 'fleet-workspaces']);
  });

  it('counts environments in use over capacity, says when a section has nothing reported, and leaves out a usage panel with no subscription', async () => {
    const el = await render(vm(card({ workspaces: [ws('ws_a', 3, 1), ws('ws_b', 2, 1)] })));
    expect(text(el, 'fleet-workspaces')).toContain('2 / 5 in use');
    expect(el.querySelectorAll('[data-testid="fleet-env-free"]')).toHaveLength(3);

    const bare = await render(vm(card()));
    expect(text(bare, 'fleet-workspaces-empty')).toBe('NO WORKSPACES REPORTED');
    expect(bare.querySelector('[data-testid="fleet-subscriptions"]')).toBeNull();
    expect(text(bare, 'fleet-runners-empty')).toBe('NO RUNNERS UNDER THIS HOST');
  });

  it('owns runner items and a separate environment list for each workspace', async () => {
    const el = await render(vm(card({ workspaces: [ws('ws_a', 3, 1), ws('ws_b', 2, 1)] }), [row('rn_1', 2, 1), row('rn_2', 2, 0)]));
    const runners = el.querySelector('[data-testid="fleet-runners"] ul[aria-label="Runners"]')!;
    expect(runners.querySelectorAll(':scope > li')).toHaveLength(2);
    expect(runners.querySelectorAll(':scope > li > app-fleet-runner-row article')).toHaveLength(2);
    expect(runners.querySelector('[role="listitem"]')).toBeNull();
    const environments = el.querySelectorAll('[data-testid="fleet-workspaces"] ul');
    expect([...environments].map((list) => list.getAttribute('aria-label'))).toEqual(['Environments in ws_a', 'Environments in ws_b']);
    expect([...environments].map((list) => list.querySelectorAll(':scope > li').length)).toEqual([2, 1]);
  });

  it("draws the marks of a held environment's node and runner beside their names", async () => {
    TestBed.overrideProvider(FLEET_MARKS, { useValue: signal({
      ...NO_FLEET_MARKS,
      node: new Map([['nd_1', { emoji: '🔨', iconUrl: null }]]),
      runner: new Map([['rn_1', { emoji: '🤖', iconUrl: null }]]),
    }) });
    const held = { chunkId: 'ch_1', shortRef: 'C-0001', nodeId: 'nd_1', step: 'build', runnerId: 'rn_1', runnerName: 'r-claude', environments: 1 };
    const el = await render(vm(card({ workspaces: [ws('ws_a', 1, 1)], heldChunks: new Map([['ws_a', [held]]]) })));
    expect(el.querySelector('[data-testid="fleet-env-held"] .node')?.textContent).toBe('🔨build');
    expect(el.querySelector('[data-testid="fleet-env-held"] .holder')?.textContent).toBe('🤖r-claude');
  });
});

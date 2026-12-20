import type { HubRunner } from '../core/runners.domain';

import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';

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


const NOW = new Date().toISOString();

const row = (id: string, over: Partial<RunnerRow> = {}): RunnerRow => ({
  ...REGISTRY,
  runner_id: id,
  runner_name: `${id}-name`,
  added_at: NOW,
  connection: 'online',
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

const detail = (r: RunnerRow): RunnerInstanceVm => ({ kind: 'instance', row: r, ref: 'R-0001', hostName: 'build-box' });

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

describe('RunnerInstanceDetail', () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [RunnerInstanceDetail],
      providers: [
        provideZonelessChangeDetection(), provideRouter([]),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })),
      ],
    }).compileComponents();
  });

  async function render(r: RunnerRow, canPause = false, pausePending = false) {
    const fixture = TestBed.createComponent(RunnerInstanceDetail);
    fixture.componentRef.setInput('detail', detail(r));
    fixture.componentRef.setInput('canPause', canPause);
    fixture.componentRef.setInput('pausePending', pausePending);
    await fixture.whenStable();
    return { fixture, el: fixture.nativeElement as HTMLElement };
  }

  const text = (el: HTMLElement, testid: string) => el.querySelector(`[data-testid="${testid}"]`)?.textContent?.replace(/\s+/g, ' ').trim();

  it('titles the runner by name and ref, its state, and the host it runs on', async () => {
    const { el } = await render(row('rn_1'));

    expect(text(el, 'fleet-detail-name')).toBe('rn_1-name');
    expect(text(el, 'fleet-detail-ref')).toBe('R-0001');
    expect(text(el, 'fleet-detail-report')).toMatch(/ · on build-box$/);

    const { el: never } = await render(row('rn_new', { connection: 'never_connected', online: false, last_seen_at: null }));
    expect(text(never, 'fleet-detail-report')).toBe('on build-box');
  });

  it('shows its own subscription usage, then its runner row — and no connection or workspaces', async () => {
    const { el } = await render(row('rn_1', { subscriptionPaces: [PACE] }));

    const order = [...el.querySelectorAll('[data-testid="fleet-subscriptions"], [data-testid="fleet-runner-detail"]')].map((panel) => panel.getAttribute('data-testid'));
    expect(order).toEqual(['fleet-subscriptions', 'fleet-runner-detail']);
    expect(el.querySelector('[data-testid="fleet-runner-detail"] [data-runner="rn_1"]')).not.toBeNull();
    expect(el.querySelector('[data-testid="fleet-runner-detail"] [data-testid="runner-toggle"]')).toBeNull();
    expect(el.querySelector('[data-testid="fleet-connection"]')).toBeNull();
    expect(el.querySelector('[data-testid="fleet-workspaces"]')).toBeNull();
  });

  it('leaves out the usage panel for a runner reporting no subscription', async () => {
    const { el } = await render(row('rn_1'));

    expect(el.querySelector('[data-testid="fleet-subscriptions"]')).toBeNull();
  });

  it('carries the hub brake in its title bar only with runner:pause, labelled by the brake and emitting the row', async () => {
    const { el: none } = await render(row('rn_1'));
    expect(none.querySelector('[data-testid="runner-instance-toggle"]')).toBeNull();

    const { fixture, el } = await render(row('rn_1'), true);
    const toggle = el.querySelector<HTMLButtonElement>('[data-testid="fleet-detail-title"] [data-testid="runner-instance-toggle"]')!;
    expect(toggle.textContent?.trim()).toBe('Pause');
    const emitted: RunnerRow[] = [];
    fixture.componentInstance.togglePause.subscribe((r) => emitted.push(r));
    toggle.click();
    expect(emitted.map((r) => r.runner_id)).toEqual(['rn_1']);

    const { el: held } = await render(row('rn_2', { hub_paused: true }), true);
    expect(text(held, 'runner-instance-toggle')).toBe('Resume');
  });

  it('disables the brake while its pause/resume is in flight', async () => {
    const { el } = await render(row('rn_1'), true, true);

    expect(el.querySelector<HTMLButtonElement>('[data-testid="runner-instance-toggle"]')?.disabled).toBe(true);
  });
});

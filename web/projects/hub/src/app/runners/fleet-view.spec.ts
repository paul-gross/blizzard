import type { HubRunner } from '../core/runners.domain';

import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';

import type { RunnerInstanceVm } from './fleet-page.model';
import { FleetView } from './fleet-view';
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

describe('FleetView', () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [FleetView],
      providers: [
        provideZonelessChangeDetection(), provideRouter([]),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })),
      ],
    }).compileComponents();
  });

  it('opens a runner standing under a host in the detail pane, headed with the host it runs on', async () => {
    const selection: RunnerInstanceVm = { kind: 'instance', row: row('rn_1'), ref: 'R-0001', hostName: 'build-box' };
    const fixture = TestBed.createComponent(FleetView);
    fixture.componentRef.setInput('list', { hosts: [], hostless: [] });
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('selection', selection);
    fixture.componentRef.setInput('selectedId', 'rn_1');
    await fixture.whenStable();
    const pane = (fixture.nativeElement as HTMLElement).querySelector('[data-testid="fleet-detail"]');

    expect(pane?.querySelector('app-runner-instance-detail')).not.toBeNull();
    expect(pane?.querySelector('[data-testid="fleet-detail-name"]')?.textContent?.trim()).toBe('rn_1-name');
    expect(pane?.textContent).toContain('Runner · build-box');
    expect(pane?.textContent).toContain('R-0001');
  });
});

import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';

import { type RequestClientStub, meResponse, settle, stubHubClient } from 'fleet/testing';
import { SettingsShell } from './settings-shell';

@Component({ template: '<p data-testid="routed-view">view</p>' })
class RoutedView {}

describe('SettingsShell', () => {
  let stub: RequestClientStub;
  afterEach(() => stub?.restore());

  it('renders the Settings tab row over the routed view', async () => {
    stub = stubHubClient({ 'GET /api/me': () => meResponse(), 'GET /api/auth/providers': () => [] });
    TestBed.configureTestingModule({
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        provideRouter([{ path: 'settings', component: SettingsShell, children: [{ path: 'account', component: RoutedView }] }]),
      ],
    });
    const harness = await RouterTestingHarness.create();
    await harness.navigateByUrl('/settings/account');
    await settle(harness.fixture);
    const el = harness.routeNativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="settings-subnav"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="settings-tab-account"]')?.classList).toContain('active');
    expect(el.querySelector('[data-testid="routed-view"]')).toBeTruthy();
  });
});

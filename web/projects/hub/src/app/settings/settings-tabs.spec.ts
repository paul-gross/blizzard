import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';

import { APP_SCOPE, type InAppLink } from 'fleet/shell';
import { type RequestClientStub, meResponse, meTenant, providerSummary, settle, stubHubClient } from 'fleet/testing';
import { memberWire } from './members/members-fixture.translate';
import { member } from './members/members.builders';
import { SettingsTabs } from './settings-tabs';

type Permissions = NonNullable<Parameters<typeof meResponse>[0]>['permissions'];

describe('SettingsTabs', () => {
  let stub: RequestClientStub;
  afterEach(() => stub?.restore());

  async function mount(permissions: Permissions, opts: { authEnabled?: boolean; lens?: (link: InAppLink) => InAppLink } = {}) {
    const tenant = meTenant({ permissions });
    stub = stubHubClient({
      'GET /api/me': () => meResponse({ permissions, tenants: [tenant] }),
      'GET /api/auth/providers': () => (opts.authEnabled === false ? [] : [providerSummary()]),
      'GET /api/members': () => [member({ userId: 'usr_a' }), member({ userId: 'usr_b' })].map(memberWire),
    });
    TestBed.configureTestingModule({
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        provideRouter([]),
        ...(opts.lens ? [{ provide: APP_SCOPE, useValue: { path: opts.lens, query: () => ({}) } }] : []),
      ],
    });
    const fixture = TestBed.createComponent(SettingsTabs);
    await settle(fixture);
    return { fixture, el: fixture.nativeElement as HTMLElement };
  }

  const tabs = (el: HTMLElement) =>
    Array.from(el.querySelectorAll('[data-testid^="settings-tab-"]')).map((a) => a.getAttribute('data-testid'));

  it('offers only Account to a caller with neither admin permission', async () => {
    const { el } = await mount(['fleet:view']);

    expect(el.querySelector('[data-testid="settings-subnav"]')).toBeTruthy();
    expect(tabs(el)).toEqual(['settings-tab-account']);
  });

  it('offers Hub settings for settings:admin', async () => {
    const { el } = await mount(['settings:admin']);

    expect(tabs(el)).toEqual(['settings-tab-account', 'settings-tab-hub-settings']);
  });

  it('offers Members, counted, for user:manage with a login configured', async () => {
    const { el } = await mount(['user:manage']);

    expect(tabs(el)).toEqual(['settings-tab-account', 'settings-tab-members']);
    expect(el.querySelector('[data-testid="settings-tab-members"]')?.textContent).toContain('2');
  });

  it('hides Members under auth.mode = "none", as the sidebar does, and never reads the members', async () => {
    const { el } = await mount(['user:manage'], { authEnabled: false });

    expect(tabs(el)).toEqual(['settings-tab-account']);
    expect(stub.forRoute('/api/members', 'GET')).toHaveLength(0);
  });

  it("keeps the project lens in each tab's link", async () => {
    const { el } = await mount(['settings:admin'], { lens: (link) => (typeof link === 'string' ? `/p/core${link}` : link) });

    expect(el.querySelector('[data-testid="settings-tab-account"]')?.getAttribute('href')).toBe('/p/core/settings/account');
    expect(el.querySelector('[data-testid="settings-tab-hub-settings"]')?.getAttribute('href')).toBe('/p/core/settings/hub');
  });
});

import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';

import { type RequestClientStub, meResponse, meTenant, settle, stubError, stubHubClient } from 'fleet/testing';
import { AccountPage } from './account-page';

type Routes = Parameters<typeof stubHubClient>[0];

describe('AccountPage', () => {
  let stub: RequestClientStub;
  afterEach(() => stub?.restore());

  async function mount(routes: Routes) {
    stub = stubHubClient(routes);
    TestBed.configureTestingModule({
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
      ],
    });
    const fixture = TestBed.createComponent(AccountPage);
    await settle(fixture);
    return { fixture, el: fixture.nativeElement as HTMLElement };
  }

  it('shows a loading state while /api/me is in flight', async () => {
    const { el } = await mount({ 'GET /api/me': () => new Promise(() => undefined) });

    expect(el.querySelector('[data-testid="account-loading"]')).toBeTruthy();
    expect(el.querySelector('app-account-view')).toBeNull();
  });

  it('shows an error state when /api/me fails', async () => {
    const { el } = await mount({ 'GET /api/me': () => stubError(500, { detail: 'boom' }) });

    expect(el.querySelector('[data-testid="account-error"]')).toBeTruthy();
    expect(el.querySelector('app-account-view')).toBeNull();
  });

  it('hands the session and its memberships to the view', async () => {
    const tenant = meTenant({ tenant_id: 'ten_acme', name: 'Acme' });
    const { el } = await mount({ 'GET /api/me': () => meResponse({ display_name: 'Ada', tenants: [tenant] }) });

    expect(el.querySelector('[data-testid="account-profile"]')?.textContent).toContain('Ada');
    expect(el.querySelectorAll('[data-testid="account-tenant"]')).toHaveLength(1);
  });

  it('logs out through POST /api/auth/logout when the view asks', async () => {
    const { fixture, el } = await mount({
      'GET /api/me': () => meResponse(),
      'POST /api/auth/logout': () => undefined,
    });

    el.querySelector<HTMLButtonElement>('[data-testid="account-logout"]')!.click();
    await settle(fixture);

    expect(stub.forRoute('/api/auth/logout', 'POST')).toHaveLength(1);
  });

  it('says why when the log out fails, leaving the user signed in', async () => {
    const { fixture, el } = await mount({
      'GET /api/me': () => meResponse(),
      'POST /api/auth/logout': () => stubError(503, { detail: 'session store down' }),
    });
    expect(el.querySelector('[data-testid="account-logout-error"]')).toBeNull();

    el.querySelector<HTMLButtonElement>('[data-testid="account-logout"]')!.click();
    await settle(fixture);

    expect(el.querySelector('[data-testid="account-logout-error"]')?.textContent).toContain('session store down');
    expect(el.querySelector<HTMLButtonElement>('[data-testid="account-logout"]')!.disabled).toBe(false);
  });
});

import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { Router, provideRouter } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { vi } from 'vitest';

import { OPERATOR_ME_RESPONSE, meResponse, meTenant, projectView, type RequestClientStub, settle, stubHubClient } from 'fleet/testing';
import { LAST_TENANT_KEY, PAGE_RELOAD, TAB_TENANT_KEY } from '../../core/auth/tenant-context';
import { provideProjectLens } from '../../core/project-lens';
import { MobileTitlebar } from './mobile-titlebar';

@Component({ selector: 'app-test-titlebar-view', template: '' })
class TestView {}

const GLACIER = projectView({ project_id: 'proj_glacier', slug: 'glacier', name: 'Glacier', created_at: '2026-10-01T00:00:00Z' });

/** A caller holding two memberships — the only caller the switcher is offered to. */
const TWO_TENANTS = meResponse({
  ...OPERATOR_ME_RESPONSE,
  tenants: [
    meTenant({ tenant_id: 'ten_acme', name: 'Acme', role: 'admin', permissions: ['fleet:view'] }),
    meTenant({ tenant_id: 'ten_globex', name: 'Globex', role: 'guest', permissions: ['fleet:view'] }),
  ],
});

/** The CDK renders each menu into an overlay on `document.body`, outside the
 * fixture's own element. */
const inOverlay = (selector: string) => document.body.querySelector<HTMLElement>(selector);

describe('MobileTitlebar', () => {
  let me: typeof OPERATOR_ME_RESPONSE;
  let stub: RequestClientStub;
  let reload: ReturnType<typeof vi.fn>;

  beforeEach(async () => {
    localStorage.clear();
    sessionStorage.clear();
    me = OPERATOR_ME_RESPONSE;
    stub = stubHubClient({
      'GET /api/me': () => me,
      'GET /api/projects': () => ({ projects: [GLACIER] }),
    });
    reload = vi.fn();
    await TestBed.configureTestingModule({
      imports: [MobileTitlebar],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        { provide: PAGE_RELOAD, useValue: reload },
        provideProjectLens(),
        provideRouter([
          { path: 'p/:projectSlug', children: [{ path: '**', component: TestView }] },
          { path: '**', component: TestView },
        ]),
      ],
    }).compileComponents();
  });
  afterEach(() => stub.restore());

  /** Mounts the titlebar in `ten_acme` for `identity`. */
  async function mountIn(identity: typeof OPERATOR_ME_RESPONSE) {
    me = identity;
    sessionStorage.setItem(TAB_TENANT_KEY, 'ten_acme');
    const fixture = TestBed.createComponent(MobileTitlebar);
    fixture.componentRef.setInput('live', true);
    await settle(fixture);
    return fixture;
  }

  it('renders the brand and no board/graphs nav — navigation lives in the bottom tab bar', async () => {
    const fixture = TestBed.createComponent(MobileTitlebar);
    fixture.componentRef.setInput('live', true);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="mobile-titlebar"]')?.textContent).toContain('winter hub');
    expect(el.querySelector('[data-testid="nav-board"]')).toBeNull();
    expect(el.querySelector('[data-testid="nav-graphs"]')).toBeNull();
  });

  it('reflects the live input on the live dot', async () => {
    const fixture = TestBed.createComponent(MobileTitlebar);
    fixture.componentRef.setInput('live', false);
    await fixture.whenStable();
    let el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('[data-testid="mobile-titlebar-livedot"] .beacon')?.classList.contains('active')).toBe(false);

    fixture.componentRef.setInput('live', true);
    await fixture.whenStable();
    el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('[data-testid="mobile-titlebar-livedot"] .beacon')?.classList.contains('active')).toBe(true);
  });

  it('buries the appearance switcher behind the overflow menu, closed by default', async () => {
    const fixture = TestBed.createComponent(MobileTitlebar);
    fixture.componentRef.setInput('live', true);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(inOverlay('[data-testid="mobile-titlebar-appearance"]')).toBeNull();

    el.querySelector<HTMLElement>('[data-testid="mobile-titlebar-menu"]')?.click();
    await fixture.whenStable();

    expect(
      inOverlay('[data-testid="mobile-titlebar-menu-panel"] [data-testid="mobile-titlebar-appearance"]'),
    ).not.toBeNull();

    inOverlay('[data-testid="mobile-titlebar-appearance"]')?.click();
    await fixture.whenStable();

    expect(
      inOverlay('[data-testid="mobile-titlebar-appearance-panel"] [data-testid="viewport-menu-auto"]'),
    ).not.toBeNull();
  });

  it('names the project the lens is on beside the wordmark, linking to the picker under that lens', async () => {
    await TestBed.inject(Router).navigateByUrl('/p/glacier/fleet');
    const fixture = await mountIn(TWO_TENANTS);
    const el = fixture.nativeElement as HTMLElement;

    const lens = el.querySelector<HTMLAnchorElement>('[data-testid="mobile-titlebar-lens"]');
    expect(lens?.querySelector('.name')?.textContent?.trim()).toBe('Glacier');
    expect(lens?.getAttribute('href')).toBe('/p/glacier/lens?from=%2Ffleet');
    // The tenant is no longer named in the bar; the switcher stays in the menu.
    expect(el.querySelector('[data-testid="mobile-titlebar-caption"]')).toBeNull();
  });

  it('carries the whole unlensed location it is on to the picker', async () => {
    await TestBed.inject(Router).navigateByUrl('/p/glacier/board/chunk/chk_1?layout=list#x');
    const fixture = await mountIn(TWO_TENANTS);
    const lens = (fixture.nativeElement as HTMLElement).querySelector<HTMLAnchorElement>('[data-testid="mobile-titlebar-lens"]');

    expect(lens?.getAttribute('href')).toBe('/p/glacier/lens?from=%2Fboard%2Fchunk%2Fchk_1%3Flayout%3Dlist%23x');
  });

  it('names All projects on All, linking to the unlensed picker, and reads no projects there', async () => {
    await TestBed.inject(Router).navigateByUrl('/board');
    const fixture = await mountIn(TWO_TENANTS);
    const lens = (fixture.nativeElement as HTMLElement).querySelector<HTMLAnchorElement>('[data-testid="mobile-titlebar-lens"]');

    expect(lens?.querySelector('.name')?.textContent?.trim()).toBe('All projects');
    expect(lens?.getAttribute('href')).toBe('/lens?from=%2Fboard');
    expect(stub.forRoute('/api/projects', 'GET')).toHaveLength(0);
  });

  it('shows the spend today beside the live dot once it resolves, and nothing before', async () => {
    const fixture = await mountIn(TWO_TENANTS);
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('[data-testid="mobile-titlebar-spend"]')).toBeNull();

    fixture.componentRef.setInput('spendToday', {
      since: '2026-07-20T00:00:00Z',
      until: '2026-07-20T12:00:00Z',
      input_tokens: 0,
      output_tokens: 0,
      cache_read_tokens: 0,
      cache_create_tokens: 0,
      cost_usd: 4.2,
      cost_partial: true,
      estimated_cost_usd: null,
    });
    await settle(fixture);
    expect(el.querySelector('[data-testid="mobile-titlebar-spend"]')?.textContent?.trim()).toBe('$4.20+');
  });

  it('offers no tenant switcher to a caller with one membership', async () => {
    const fixture = await mountIn({
      ...OPERATOR_ME_RESPONSE,
      tenants: [meTenant({ tenant_id: 'ten_acme', name: 'Acme', role: 'admin', permissions: ['fleet:view'] })],
    });
    (fixture.nativeElement as HTMLElement).querySelector<HTMLElement>('[data-testid="mobile-titlebar-menu"]')?.click();
    await settle(fixture);

    expect(inOverlay('[data-testid="mobile-titlebar-appearance"]')).not.toBeNull();
    expect(inOverlay('[data-testid="mobile-titlebar-tenant"]')).toBeNull();
  });

  it('switches tenant from the overflow menu: tab tenant and last choice set, the view reloaded', async () => {
    const fixture = await mountIn(TWO_TENANTS);
    (fixture.nativeElement as HTMLElement).querySelector<HTMLElement>('[data-testid="mobile-titlebar-menu"]')?.click();
    await settle(fixture);
    inOverlay('[data-testid="mobile-titlebar-tenant"]')?.click();
    await settle(fixture);

    expect(inOverlay('[data-testid="mobile-titlebar-tenant-panel-ten_acme"]')?.getAttribute('aria-checked')).toBe('true');
    inOverlay('[data-testid="mobile-titlebar-tenant-panel-ten_globex"]')?.click();

    expect(sessionStorage.getItem(TAB_TENANT_KEY)).toBe('ten_globex');
    expect(localStorage.getItem(LAST_TENANT_KEY)).toBe('ten_globex');
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('opens Settings from the overflow menu under the lens, and offers no Setup without access', async () => {
    const router = TestBed.inject(Router);
    await router.navigateByUrl('/p/glacier/board');
    const fixture = await mountIn(TWO_TENANTS);
    (fixture.nativeElement as HTMLElement).querySelector<HTMLElement>('[data-testid="mobile-titlebar-menu"]')?.click();
    await settle(fixture);

    expect(inOverlay('[data-testid="mobile-titlebar-setup"]')).toBeNull();
    inOverlay('[data-testid="mobile-titlebar-settings"]')?.click();
    await settle(fixture);

    expect(router.url).toBe('/p/glacier/settings/account');
  });

  it('opens Setup from the overflow menu for a caller the access lets in', async () => {
    const router = TestBed.inject(Router);
    await router.navigateByUrl('/board');
    const fixture = await mountIn(TWO_TENANTS);
    fixture.componentRef.setInput('access', { setup: true, hubSettings: true, members: false });
    await settle(fixture);
    (fixture.nativeElement as HTMLElement).querySelector<HTMLElement>('[data-testid="mobile-titlebar-menu"]')?.click();
    await settle(fixture);
    inOverlay('[data-testid="mobile-titlebar-setup"]')?.click();
    await settle(fixture);

    expect(router.url).toBe('/setup/projects');
  });
});

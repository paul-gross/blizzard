import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import type { Membership, Session } from '../../core/auth/session.domain';
import { AccountView } from './account-view';

const ACME: Membership = { tenant_id: 'ten_01KXKVVF1J3D6H6VYZ3XYN3ACM', name: 'Acme', permissions: ['fleet:view'] };
const GLOBEX: Membership = { tenant_id: 'ten_01KXKVVF1J3D6H6VYZ3XYN3GLX', name: 'Globex', permissions: [] };

const ME: Session = {
  user_id: 'usr_01KXKVVF1J3D6H6VYZ3XYN3ADA',
  username: 'ada',
  display_name: 'Ada Lovelace',
  permissions: ['fleet:view', 'user:manage'],
  tenants: [ACME, GLOBEX],
  tenant_resolved: true,
  public_url: 'https://hub.example.invalid',
};

describe('AccountView', () => {
  async function mount(inputs: Partial<{ me: Session; currentTenantId: string | null; logoutPending: boolean }> = {}) {
    TestBed.configureTestingModule({ providers: [provideZonelessChangeDetection()] });
    const fixture = TestBed.createComponent(AccountView);
    const me = inputs.me ?? ME;
    fixture.componentRef.setInput('me', me);
    fixture.componentRef.setInput('memberships', me.tenants);
    fixture.componentRef.setInput('currentTenantId', inputs.currentTenantId === undefined ? ACME.tenant_id : inputs.currentTenantId);
    fixture.componentRef.setInput('logoutPending', inputs.logoutPending ?? false);
    await fixture.whenStable();
    return { fixture, el: fixture.nativeElement as HTMLElement };
  }

  it('lays out the profile, with the user id shortened and the full id as its tooltip', async () => {
    const { el } = await mount();

    const profile = el.querySelector('[data-testid="account-profile"]')!;
    expect(profile.textContent).toContain('Ada Lovelace');
    expect(profile.textContent).toContain('ada');
    const id = profile.querySelector('[data-testid="account-user-id"] [title]')!;
    expect(id.textContent?.trim()).not.toBe(ME.user_id);
    expect(ME.user_id.endsWith(id.textContent!.trim().split('-')[1])).toBe(true);
    expect(id.getAttribute('title')).toBe(ME.user_id);
  });

  it('lists every tenant, shortening its id, and marks the current one', async () => {
    const { el } = await mount();

    const rows = Array.from(el.querySelectorAll<HTMLElement>('[data-testid="account-tenant"]'));
    expect(rows.map((r) => r.querySelector('.name')?.textContent)).toEqual(['Acme', 'Globex']);
    const acmeId = rows[0].querySelector('[data-testid="account-tenant-id"]')!;
    expect(acmeId.getAttribute('title')).toBe(ACME.tenant_id);
    expect(acmeId.textContent).not.toContain(ACME.tenant_id);
    expect(rows[0].classList).toContain('current');
    expect(rows[0].textContent).toContain('current');
    expect(rows[1].classList).not.toContain('current');
    expect(rows[1].textContent).not.toContain('current');
  });

  it('lists the permissions held in the current tenant, or None', async () => {
    const { el } = await mount();
    expect(el.querySelector('[data-testid="account-permissions"]')?.textContent).toContain('user:manage');

    const { el: none } = await remount({ me: { ...ME, permissions: [] } });
    expect(none.querySelector('[data-testid="account-permissions"]')?.textContent).toContain('None');
  });

  it('emits logout when Log out is pressed, and disables it while one is in flight', async () => {
    const { fixture, el } = await mount();
    let fired = 0;
    fixture.componentInstance.logout.subscribe(() => fired++);

    el.querySelector<HTMLButtonElement>('[data-testid="account-logout"]')!.click();
    expect(fired).toBe(1);

    fixture.componentRef.setInput('logoutPending', true);
    await fixture.whenStable();
    expect(el.querySelector<HTMLButtonElement>('[data-testid="account-logout"]')!.disabled).toBe(true);
  });

  async function remount(inputs: Parameters<typeof mount>[0]) {
    TestBed.resetTestingModule();
    return mount(inputs);
  }
});

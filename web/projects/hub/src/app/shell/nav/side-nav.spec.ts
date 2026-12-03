import { Component, inject, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { Router, provideRouter } from '@angular/router';
import { APP_SCOPE } from 'fleet/shell';
import { meTenant, settle } from 'fleet/testing';

import type { NavAccess } from '../../core/auth/nav-access.model';
import { ProjectLens, lensScope } from '../../core/project-lens';
import { SideNav } from './side-nav';
import { SIDE_NAV_COLLAPSED_KEY, SideNavState } from './side-nav-state';

@Component({ selector: 'app-test-side-nav-view', template: '' })
class TestView {}

const ALL: NavAccess = { setup: true, hubSettings: true, members: true };
const NONE: NavAccess = { setup: false, hubSettings: false, members: false };

describe('SideNav', () => {
  beforeEach(async () => {
    localStorage.clear();
    await TestBed.configureTestingModule({
      imports: [SideNav],
      providers: [
        provideZonelessChangeDetection(),
        provideRouter([
          { path: 'p/:projectSlug', children: [{ path: '**', component: TestView }] },
          { path: '**', component: TestView },
        ]),
        { provide: APP_SCOPE, useFactory: () => lensScope(inject(ProjectLens)) },
      ],
    }).compileComponents();
  });
  afterEach(() => localStorage.clear());

  async function render(url: string, access: NavAccess = ALL) {
    await TestBed.inject(Router).navigateByUrl(url);
    const fixture = TestBed.createComponent(SideNav);
    fixture.componentRef.setInput('access', access);
    await settle(fixture);
    const el = fixture.nativeElement as HTMLElement;
    const testids = (selector: string) =>
      [...el.querySelectorAll(selector)].map((node) => node.getAttribute('data-testid'));
    return { fixture, el, testids };
  }

  it('lists the route entries in order, then Setup, with Settings pinned to the foot', async () => {
    const { testids } = await render('/board');
    expect(testids('.scroll > a.item')).toEqual([
      'nav-board', 'nav-delivery', 'nav-fleet', 'nav-graphs', 'nav-gardening', 'nav-events', 'nav-setup',
    ]);
    expect(testids('.foot > a.item')).toEqual(['nav-settings']);
  });

  it('shows Setup only for access.setup', async () => {
    const { el } = await render('/board', NONE);
    expect(el.querySelector('[data-testid="nav-setup"]')).toBeNull();
  });

  it.each([
    [NONE, ['nav-settings-account']],
    [{ setup: true, hubSettings: true, members: false }, ['nav-settings-account', 'nav-settings-hub-settings']],
    [{ setup: true, hubSettings: false, members: true }, ['nav-settings-account', 'nav-settings-members']],
    [ALL, ['nav-settings-account', 'nav-settings-hub-settings', 'nav-settings-members']],
  ])('filters the Settings subs by access %o', async (access, subs) => {
    const { testids } = await render('/settings/account', access);
    expect(testids('[data-testid^="nav-settings-"]')).toEqual(subs);
  });

  it.each(['/setup/projects/blizzard', '/p/blizzard/setup/work-sources'])(
    'marks Setup, alone of the shared-parent entries, active on %s, and lists its subs',
    async (url) => {
      const { el } = await render(url);
      expect(el.querySelector('[data-testid="nav-setup"]')?.classList.contains('active')).toBe(true);
      expect(el.querySelector('[data-testid="nav-settings"]')?.classList.contains('active')).toBe(false);
      expect(el.querySelectorAll('[data-testid^="nav-setup-"]')).toHaveLength(8);
    },
  );

  it('marks Settings active under the lens, its current sub aria-current', async () => {
    const { el } = await render('/p/blizzard/settings/members');
    const settings = el.querySelector('[data-testid="nav-settings"]');
    expect(settings?.classList.contains('active')).toBe(true);
    expect(settings?.getAttribute('aria-current')).toBe('page');
    expect(settings?.getAttribute('href')).toBe('/p/blizzard/settings/account');
    expect(el.querySelector('[data-testid="nav-settings-members"]')?.getAttribute('aria-current')).toBe('page');
    expect(el.querySelector('[data-testid="nav-settings-account"]')?.hasAttribute('aria-current')).toBe(false);
    expect(el.querySelector('[data-testid="nav-setup"]')?.hasAttribute('aria-current')).toBe(false);
  });

  it('marks the active route entry aria-current="page"', async () => {
    const { el } = await render('/graphs');
    expect(el.querySelector('[data-testid="nav-graphs"]')?.getAttribute('aria-current')).toBe('page');
    expect(el.querySelector('[data-testid="nav-board"]')?.hasAttribute('aria-current')).toBe(false);
  });

  it('keeps every entry named in the collapsed rail, with no title tooltips', async () => {
    localStorage.setItem(SIDE_NAV_COLLAPSED_KEY, '1');
    const { el } = await render('/board');
    expect(el.classList.contains('collapsed')).toBe(true);
    for (const item of el.querySelectorAll<HTMLElement>('a.item')) {
      expect(item.querySelector('.label')?.textContent?.trim(), item.dataset['testid']).toBeTruthy();
      expect(item.hasAttribute('title')).toBe(false);
    }
    const toggle = el.querySelector('[data-testid="side-nav-toggle"]');
    expect(toggle?.getAttribute('aria-label')).toBe('Expand sidebar');
    expect(toggle?.getAttribute('aria-expanded')).toBe('false');
  });

  it('lists the Gardening subs on All and under a lens', async () => {
    const subs = [
      'nav-gardening-scopes', 'nav-gardening-routines', 'nav-gardening-cadences',
      'nav-gardening-runs', 'nav-gardening-findings', 'nav-gardening-proposals',
    ];
    const all = await render('/gardening/scopes');
    expect(all.el.querySelector('[data-testid="nav-gardening"]')?.classList.contains('active')).toBe(true);
    expect(all.testids('[data-testid^="nav-gardening-"]')).toEqual(subs);
    expect(all.el.querySelector('[data-testid="nav-gardening-scopes"]')?.getAttribute('href')).toBe('/gardening/scopes');

    const lensed = await render('/p/blizzard/gardening/scopes');
    lensed.fixture.componentRef.setInput('lensCurrent', 'blizzard');
    await settle(lensed.fixture);
    expect(lensed.testids('[data-testid^="nav-gardening-"]')).toEqual(subs);
    expect(lensed.el.querySelector('[data-testid="nav-gardening-scopes"]')?.getAttribute('href')).toBe('/p/blizzard/gardening/scopes');
  });

  it('toggles on the button and on Ctrl+[ on every platform, never on Cmd+[ or a bare [', async () => {
    const { fixture, el } = await render('/board');
    const state = TestBed.inject(SideNavState);
    const press = async (init: KeyboardEventInit, target: EventTarget = document.body) => {
      target.dispatchEvent(new KeyboardEvent('keydown', { key: '[', bubbles: true, ...init }));
      await settle(fixture);
    };

    await press({});
    expect(state.collapsed()).toBe(false);
    await press({ ctrlKey: true });
    expect(state.collapsed()).toBe(true);
    expect(el.classList.contains('collapsed')).toBe(true);
    await press({ metaKey: true });
    expect(state.collapsed()).toBe(true);
    await press({ ctrlKey: true, metaKey: true });
    expect(state.collapsed()).toBe(true);
    expect(el.querySelector('[data-testid="side-nav-toggle"]')?.getAttribute('aria-keyshortcuts')).toBe('Control+[');
    await press({ ctrlKey: true });
    expect(state.collapsed()).toBe(false);
    el.querySelector<HTMLElement>('[data-testid="side-nav-toggle"]')!.click();
    await settle(fixture);
    expect(state.collapsed()).toBe(true);
  });

  it('ignores the shortcut in a text field and in contenteditable', async () => {
    const { fixture } = await render('/board');
    const host = document.createElement('div');
    host.innerHTML = '<input /><div contenteditable="true"></div>';
    document.body.appendChild(host);
    try {
      for (const target of [host.querySelector('input')!, host.querySelector('div')!]) {
        target.dispatchEvent(new KeyboardEvent('keydown', { key: '[', ctrlKey: true, bubbles: true }));
        await settle(fixture);
      }
      expect(TestBed.inject(SideNavState).collapsed()).toBe(false);
    } finally {
      host.remove();
    }
  });

  it('offers the tenant switcher only with several memberships, and emits a chosen tenant', async () => {
    const { fixture, el } = await render('/board');
    const acme = meTenant({ tenant_id: 'ten_a', name: 'Acme', role: 'admin', permissions: [] });
    const beta = meTenant({ tenant_id: 'ten_b', name: 'Beta', role: 'guest', permissions: [] });
    fixture.componentRef.setInput('memberships', [acme]);
    fixture.componentRef.setInput('tenantId', 'ten_a');
    await settle(fixture);
    expect(el.querySelector('[data-testid="tenant-switcher"]')).toBeNull();
    expect(el.querySelector('[data-testid="tenant-switcher-current"]')?.textContent).toContain('Acme');

    const chosen: string[] = [];
    fixture.componentInstance.tenantChoose.subscribe((id) => chosen.push(id));
    fixture.componentRef.setInput('memberships', [acme, beta]);
    await settle(fixture);
    el.querySelector<HTMLElement>('[data-testid="tenant-switcher"]')!.click();
    await settle(fixture);
    document.body.querySelector<HTMLElement>('[data-testid="tenant-option-ten_b"]')!.click();
    await settle(fixture);
    expect(chosen).toEqual(['ten_b']);
  });
});

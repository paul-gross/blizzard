import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { Router, RouterOutlet, provideRouter } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { OPERATOR_ME_RESPONSE, stubHubClient } from 'fleet/testing';
import { AppShell } from 'fleet/shell';
import { page, userEvent } from 'vitest/browser';

import { TAB_TENANT_KEY } from '../../core/auth/tenant-context';
import { SettingsShell } from '../settings-shell';
import { memberWire } from './members-fixture.translate';
import { MembersPage } from './members-page';

import { member } from './members.builders';
import type { Member } from './members.domain';
import { MembersList } from './members-list';
import { memberRows } from './members-page.model';

/**
 * The members list's real-render proof (the tooled half of `blizzard-context:/verification/blizzard.md`'s
 * `web:shell-sweep` method): at every width, with member details of any length, the cards wrap
 * rather than scroll — neither the page nor the list scrolls sideways — and the role select and revoke button stay
 * on screen. A real CSS layout claim jsdom cannot make.
 *
 * It also drives the keyboard with real keys: each card's role select and revoke button are ordinary Tab stops, a
 * pending card's disabled controls are skipped, choosing a role by keyboard emits `changeRole` once, and Enter or Space
 * on revoke emits `revoke` once. A role pick whose card goes pending and back leaves focus on that card's role select.
 *
 * Excluded from the default `ng test hub` run (`angular.json`'s `test.exclude`) because it needs
 * `--browsers=ChromiumHeadless`, not jsdom — run it via `npm run shell-sweep` (`web/scripts/shell-sweep.js`).
 */
/** A name with no break opportunity, so a card cannot wrap its way out of the width by spaces alone. */
const LONG = 'averylongnamethatapersonoratenantmightreallycarryandthatmustnotpushthepagesideways';
const MEMBERS: readonly Member[] = [
  member({
    userId: 'usr_admin',
    username: 'ada',
    displayName: 'Ada',
    email: 'ada@example.com',
    role: 'admin',
    hubAdmin: true,
    createdAt: '2026-07-21T00:00:00Z',
    identities: [{ providerName: 'github', handle: 'ada' }],
    assignableRoles: [],
    revocable: false,
  }),
  member({
    userId: 'usr_long',
    username: LONG,
    displayName: LONG,
    email: `${LONG}@example.com`,
    role: { kind: 'unknown', raw: LONG },
    hubAdmin: true,
    createdAt: '2026-07-21T00:00:00Z',
    identities: [{ providerName: 'github', handle: LONG }],
    assignableRoles: ['guest', 'contributor', 'admin'],
    revocable: true,
  }),
];

async function sweep(width: number) {
  const pageErrors: string[] = [];
  const onError = (e: ErrorEvent) => pageErrors.push(e.message);
  window.addEventListener('error', onError);

  await TestBed.configureTestingModule({
    imports: [MembersList],
    providers: [provideZonelessChangeDetection()],
  }).compileComponents();
  const fixture = TestBed.createComponent(MembersList);
  fixture.componentRef.setInput('members', memberRows(MEMBERS, []));
  fixture.componentRef.setInput('state', 'loading');
  fixture.componentRef.setInput('label', `Members ${LONG}`);
  fixture.componentRef.setInput('currentUserId', 'usr_admin');
  const root = fixture.nativeElement as HTMLElement;
  document.body.appendChild(root);
  await fixture.whenStable();
  expect(root.querySelector('[data-testid="members-page-loading"]')).not.toBeNull();
  fixture.componentRef.setInput('state', 'ready');
  await fixture.whenStable();
  try {
    await page.viewport(width, 900);
    await new Promise((resolve) => requestAnimationFrame(resolve));

    expect(
      document.documentElement.scrollWidth,
      `the page scrolls sideways at ${width}px (${document.documentElement.scrollWidth} > ${width})`,
    ).toBeLessThanOrEqual(width);
    const panel = root.querySelector<HTMLElement>('[data-testid="members-list"]')!;
    expect(panel.getBoundingClientRect().right, `the panel overruns ${width}px`).toBeLessThanOrEqual(width);
    expect(panel.scrollWidth, `the list scrolls sideways at ${width}px`).toBeLessThanOrEqual(panel.clientWidth);

    for (const testid of ['members-list-role-select', 'members-list-revoke']) {
      const box = root.querySelector<HTMLElement>(`[data-testid="${testid}"]`)!.getBoundingClientRect();
      expect(box.width, `${testid} has no width`).toBeGreaterThan(0);
      expect(box.left, `${testid} is outside the screen at ${width}px`).toBeGreaterThanOrEqual(0);
      expect(box.right, `${testid} is outside the screen at ${width}px`).toBeLessThanOrEqual(width);
    }
  } finally {
    root.remove();
    window.removeEventListener('error', onError);
  }
  expect(pageErrors, `page errors fired during the sweep: ${pageErrors.join('; ')}`).toEqual([]);
}

describe('members list shell sweep (web:shell-sweep)', () => {
  for (const width of [320, 360, 390, 768, 1280]) {
    it(`never scrolls sideways at ${width}px`, async () => {
      await sweep(width);
    });
  }
});

/** The hub app's frame as `app.html` lays it out on desktop: the real `fleet-app-shell` with its sidebar, routing into its clipping main column. */
@Component({
  imports: [AppShell, RouterOutlet],
  template:
    '<fleet-app-shell [sidebar]="true"><nav shell-sidebar style="width: 216px"></nav><header shell-header style="height: 48px; flex: none"></header><router-outlet /></fleet-app-shell>',
  styles: ':host { display: block; height: 100vh; } router-outlet { display: none; }',
})
class ShellMain {}

/**
 * The routed `/settings/members` page inside the real Settings shell, beneath a clipping main area at a short desktop
 * viewport: with more members than fit, the list itself scrolls, so the last member can be scrolled into view.
 */
describe('members page scroll sweep (web:shell-sweep)', () => {
  it('scrolls the last of many members into view at a short desktop viewport', async () => {
    const many = Array.from({ length: 40 }, (_, i) =>
      memberWire(member({ userId: `usr_${i}`, username: `member${i}`, displayName: `Member ${i}` })),
    );
    sessionStorage.setItem(TAB_TENANT_KEY, 'ten_operator');
    const stub = stubHubClient({
      'GET /api/me': () => OPERATOR_ME_RESPONSE,
      'GET /api/members': () => many,
    });
    await TestBed.configureTestingModule({
      imports: [ShellMain],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        provideRouter([{ path: 'settings', component: SettingsShell, children: [{ path: 'members', component: MembersPage }] }]),
      ],
    }).compileComponents();
    await page.viewport(1400, 600);
    const fixture = TestBed.createComponent(ShellMain);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    try {
      await TestBed.inject(Router).navigateByUrl('/settings/members');
      await fixture.whenStable();
      await new Promise((resolve) => setTimeout(resolve, 50));
      await fixture.whenStable();

      const rows = root.querySelectorAll<HTMLElement>('[data-testid="members-list-row"]');
      expect(rows.length, 'the members did not render').toBe(40);
      const main = root.querySelector<HTMLElement>('fleet-app-shell .main')!.getBoundingClientRect();
      const last = rows[rows.length - 1];
      expect(last.getBoundingClientRect().top, 'the last member already fits; the sweep proves nothing').toBeGreaterThan(
        main.bottom,
      );
      last.scrollIntoView({ block: 'end' });
      await new Promise((resolve) => requestAnimationFrame(resolve));
      const box = last.getBoundingClientRect();
      expect(box.bottom, 'the last member cannot be scrolled into view').toBeLessThanOrEqual(main.bottom + 1);
      expect(box.top, 'the last member cannot be scrolled into view').toBeGreaterThanOrEqual(main.top);
      // A clipping ancestor scrolls programmatically but never for a user: the scroll must land in a user scroller.
      for (let el: HTMLElement | null = last.parentElement; el !== null && el !== document.body; el = el.parentElement) {
        if (el.scrollTop > 0) {
          expect(getComputedStyle(el).overflowY, `${el.className || el.tagName} scrolled while clipping`).toMatch(/auto|scroll/);
        }
      }
      const list = root.querySelector<HTMLElement>('[data-testid="members-list"]')!;
      expect(list.scrollTop, 'the members list is not the scroller').toBeGreaterThan(0);
    } finally {
      stub.restore();
      root.remove();
      sessionStorage.clear();
    }
  });
});

const SELF = MEMBERS[0];
const ASSIGNABLE: Member = { ...MEMBERS[1], userId: 'usr_grace', username: 'grace', displayName: 'Grace', email: null, identities: [], role: 'guest' };
const PENDING: Member = { ...ASSIGNABLE, userId: 'usr_otto', username: 'otto', displayName: 'Otto' };

describe('members list keyboard sweep (web:shell-sweep)', () => {
  const settle = () => new Promise<void>((done) => setTimeout(done, 80));
  const press = async (keys: string) => {
    await userEvent.keyboard(keys);
    await settle();
  };

  async function mount() {
    await TestBed.configureTestingModule({
      imports: [MembersList],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    const before = document.createElement('button');
    const after = document.createElement('button');
    before.textContent = 'before';
    after.textContent = 'after';
    document.body.append(before);
    const fixture = TestBed.createComponent(MembersList);
    fixture.componentRef.setInput('members', memberRows([SELF, ASSIGNABLE, PENDING], []));
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('currentUserId', SELF.userId);
    fixture.componentRef.setInput('pendingUserIds', [PENDING.userId]);
    const root = fixture.nativeElement as HTMLElement;
    document.body.append(root, after);
    await page.viewport(1280, 900);
    await fixture.whenStable();
    const changes: { userId: string; role: string }[] = [];
    const revokes: string[] = [];
    fixture.componentInstance.changeRole.subscribe((e) => changes.push(e));
    fixture.componentInstance.revoke.subscribe((m) => revokes.push(m.userId));
    const cleanup = () => {
      fixture.destroy();
      root.remove();
      before.remove();
      after.remove();
    };
    return { fixture, root, before, after, changes, revokes, cleanup };
  }

  const control = (root: HTMLElement, testid: string, userId: string) =>
    root.querySelector<HTMLElement>(`[data-user-id="${userId}"] [data-testid="${testid}"]`)!;

  async function run(body: (ctx: Awaited<ReturnType<typeof mount>>) => Promise<void>) {
    const ctx = await mount();
    try {
      await body(ctx);
    } finally {
      ctx.cleanup();
    }
  }

  it("tabs through each card's role select and revoke button, skipping a pending card's disabled controls", () =>
    run(async ({ root, before, after }) => {
      before.focus();
      await press('{Tab}');
      expect(document.activeElement).toBe(control(root, 'members-list-role-select', 'usr_grace'));
      await press('{Tab}');
      expect(document.activeElement).toBe(control(root, 'members-list-revoke', 'usr_grace'));
      await press('{Tab}');
      expect(document.activeElement).toBe(after);
    }));

  it('chooses a role by keyboard and emits changeRole once', () =>
    run(async ({ root, before, changes }) => {
      before.focus();
      await press('{Tab}');
      const select = control(root, 'members-list-role-select', 'usr_grace');
      await press(' ');
      expect(document.querySelectorAll('[role="listbox"]')).toHaveLength(1);
      await press('{ArrowDown}');
      await press('{Enter}');
      expect(changes).toEqual([{ userId: 'usr_grace', role: 'contributor' }]);
      expect(document.querySelector('[role="listbox"]')).toBeNull();
      expect(document.activeElement).toBe(select);
    }));

  it('keeps keyboard focus on the role select through a pick whose row goes pending and back', () =>
    run(async ({ fixture, root, before }) => {
      before.focus();
      await press('{Tab}');
      const select = control(root, 'members-list-role-select', 'usr_grace');
      fixture.componentInstance.changeRole.subscribe(() =>
        fixture.componentRef.setInput('pendingUserIds', [PENDING.userId, 'usr_grace']),
      );
      await press(' ');
      await press('{ArrowDown}');
      await press('{Enter}');
      expect((select as HTMLButtonElement).disabled).toBe(true);
      fixture.componentRef.setInput('pendingUserIds', [PENDING.userId]);
      await settle();
      expect(document.activeElement).toBe(select);
      await press('{Tab}');
      expect(document.activeElement).toBe(control(root, 'members-list-revoke', 'usr_grace'));
    }));

  for (const [name, key] of [['Enter', '{Enter}'], ['Space', ' ']] as const) {
    it(`${name} on revoke emits revoke once`, () =>
      run(async ({ root, before, revokes }) => {
        before.focus();
        await press('{Tab}{Tab}');
        expect(document.activeElement).toBe(control(root, 'members-list-revoke', 'usr_grace'));
        await press(key);
        expect(revokes).toEqual(['usr_grace']);
      }));
  }
});

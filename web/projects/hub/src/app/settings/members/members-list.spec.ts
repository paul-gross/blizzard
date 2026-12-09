import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { member } from './members.builders';
import type { Member } from './members.domain';
import { MembersList } from './members-list';
import { memberRows } from './members-page.model';

/** The rows of `GET /api/members` as a tenant admin (`usr_admin`) reads them: the hub's own per-row
 * `assignableRoles` and `revocable`. */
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
    userId: 'usr_guest',
    username: 'grace',
    displayName: 'Grace',
    email: null,
    role: 'guest',
    hubAdmin: false,
    createdAt: '2026-07-21T00:00:00Z',
    identities: [],
    assignableRoles: ['guest', 'contributor', 'admin'],
    revocable: true,
  }),
  member({
    userId: 'usr_last',
    username: 'lin',
    displayName: 'Lin',
    email: null,
    role: 'admin',
    hubAdmin: false,
    createdAt: '2026-07-21T00:00:00Z',
    identities: [],
    assignableRoles: ['admin'],
    revocable: false,
  }),
];

describe('MembersList', () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [MembersList],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
  });

  async function mount(inputs: Partial<{ members: readonly Member[]; currentUserId: string | null; label: string }> = {}) {
    const fixture = TestBed.createComponent(MembersList);
    fixture.componentRef.setInput('members', memberRows(inputs.members ?? MEMBERS, []));
    fixture.componentRef.setInput('state', inputs.members?.length === 0 ? 'empty' : 'ready');
    fixture.componentRef.setInput('currentUserId', inputs.currentUserId === undefined ? 'usr_admin' : inputs.currentUserId);
    if (inputs.label !== undefined) fixture.componentRef.setInput('label', inputs.label);
    await fixture.whenStable();
    return { fixture, el: fixture.nativeElement as HTMLElement };
  }

  const row = (el: HTMLElement, id: string) => el.querySelector(`[data-user-id="${id}"]`);

  it('renders one row per member with its username, email, identities, and created date', async () => {
    const { el } = await mount();

    expect(el.querySelectorAll('[data-testid="members-list-row"]')).toHaveLength(3);
    const ada = row(el, 'usr_admin');
    expect(ada?.querySelector('[data-testid="members-list-username"]')?.textContent).toContain('ada');
    expect(ada?.querySelector('[data-testid="members-list-email"]')?.textContent).toContain('ada@example.com');
    expect(ada?.querySelector('[data-testid="members-list-identities"]')?.textContent).toContain('github');
    const when = ada?.querySelector('fleet-when[data-testid="members-list-created-at"]');
    expect(when).toBeTruthy();
    expect(when?.textContent?.trim()).not.toBe(MEMBERS[0].createdAt);
  });

  it('names the list once, on its section', async () => {
    const { el } = await mount({ label: 'Members' });

    expect(el.querySelector('[data-testid="members-list"]')?.getAttribute('aria-label')).toBe('Members');
    expect(el.querySelector('ul[role="list"]')?.hasAttribute('aria-label')).toBe(false);
  });

  it.each(['loading', 'error', 'empty'] as const)('renders %s within the labeled panel instead of rows', async (state) => {
    const { fixture, el } = await mount();
    fixture.componentRef.setInput('state', state);
    await fixture.whenStable();
    const testid = state === 'empty' ? 'members-list-empty' : `members-page-${state}`;
    const panel = el.querySelector('[data-testid="members-list"]');
    expect(panel?.getAttribute('aria-label')).toBe('Members');
    expect(panel?.querySelector(`[data-testid="${testid}"]`)).toBeTruthy();
    expect(panel?.querySelector('[data-testid="members-list-row"]')).toBeNull();
  });

  it('tags a member who is a hub administrator', async () => {
    const { el } = await mount();

    expect(row(el, 'usr_admin')?.querySelector('[data-testid="members-list-hub-admin"]')).toBeTruthy();
    expect(row(el, 'usr_guest')?.querySelector('[data-testid="members-list-hub-admin"]')).toBeNull();
  });

  it('shows an empty state with no members', async () => {
    const { el } = await mount({ members: [] });

    expect(el.querySelector('[data-testid="members-list-empty"]')).toBeTruthy();
  });

  it("renders the actor's own row as static text with no revoke button", async () => {
    const { el } = await mount();

    const own = row(el, 'usr_admin');
    expect(own?.querySelector('[data-testid="members-list-username"]')?.textContent).toContain('(you)');
    expect(own?.querySelector('[data-testid="members-list-role-static"]')?.textContent?.trim()).toBe('admin');
    expect(own?.querySelector('[data-testid="members-list-role-select"]')).toBeNull();
    expect(own?.querySelector('[data-testid="members-list-revoke"]')).toBeNull();
  });

  it('renders a row the hub offers no other role for as static text, without a revoke it does not allow', async () => {
    const { el } = await mount();

    const last = row(el, 'usr_last');
    expect(last?.querySelector('[data-testid="members-list-role-static"]')?.textContent?.trim()).toBe('admin');
    expect(last?.querySelector('[data-testid="members-list-role-select"]')).toBeNull();
    expect(last?.querySelector('[data-testid="members-list-revoke"]')).toBeNull();
  });

  it("offers exactly the hub's assignable roles, in its order", async () => {
    const { fixture, el } = await mount();

    row(el, 'usr_guest')?.querySelector<HTMLButtonElement>('[data-testid="members-list-role-select"]')?.click();
    await fixture.whenStable();
    const options = Array.from(document.querySelectorAll('[role="listbox"] [role="option"]'));
    expect(options.map((o) => o.textContent?.trim())).toEqual(['guest', 'contributor', 'admin']);
    expect(row(el, 'usr_guest')?.querySelector('[data-testid="members-list-role-select"]')?.getAttribute('aria-label')).toBe(
      'Role for grace: guest',
    );
  });

  it('shows an unlisted held role without allowing it to be assigned', async () => {
    const unknown = member({ userId: 'usr_unknown', role: { kind: 'unknown', raw: 'future' }, assignableRoles: ['guest'] });
    const { fixture, el } = await mount({ members: [unknown] });
    const emitted: { userId: string; role: string }[] = [];
    fixture.componentInstance.changeRole.subscribe((event) => emitted.push(event));
    const select = row(el, 'usr_unknown')!.querySelector<HTMLButtonElement>('[data-testid="members-list-role-select"]')!;
    expect(select.getAttribute('aria-label')).toContain('future');
    expect(select.closest('fleet-kit-select')?.getAttribute('title')).toBe('future');
    select.click();
    await fixture.whenStable();
    document.querySelector<HTMLElement>('[role="listbox"] [role="option"][title="future"]')!.click();
    await fixture.whenStable();
    expect(emitted).toEqual([]);
    select.click();
    await fixture.whenStable();
    document.querySelector<HTMLElement>('[role="listbox"] [role="option"][title="guest"]')!.click();
    await fixture.whenStable();
    expect(emitted).toEqual([{ userId: 'usr_unknown', role: 'guest' }]);
  });

  it('emits changeRole with the member and the chosen role', async () => {
    const { fixture, el } = await mount();
    const emitted: { userId: string; role: string }[] = [];
    fixture.componentInstance.changeRole.subscribe((event) => emitted.push(event));

    row(el, 'usr_guest')?.querySelector<HTMLButtonElement>('[data-testid="members-list-role-select"]')?.click();
    await fixture.whenStable();
    document.querySelector<HTMLElement>('[role="listbox"] [role="option"][title="contributor"]')?.click();
    await fixture.whenStable();

    expect(emitted).toEqual([{ userId: 'usr_guest', role: 'contributor' }]);
  });

  it('emits revoke with the member whose button was pressed', async () => {
    const { fixture, el } = await mount();
    const emitted: Member[] = [];
    fixture.componentInstance.revoke.subscribe((member) => emitted.push(member));

    row(el, 'usr_guest')?.querySelector<HTMLElement>('[data-testid="members-list-revoke"]')?.click();
    await fixture.whenStable();

    expect(emitted.map((m) => m.userId)).toEqual(['usr_guest']);
  });

  it("disables only the controls of a row whose own change is in flight", async () => {
    const pendingRow = { ...MEMBERS[1], userId: 'usr_other', username: 'otto' };
    const { fixture, el } = await mount({ members: [...MEMBERS, pendingRow] });
    fixture.componentRef.setInput('pendingUserIds', ['usr_guest']);
    await fixture.whenStable();

    const guest = row(el, 'usr_guest');
    expect(guest?.querySelector<HTMLButtonElement>('[data-testid="members-list-role-select"]')?.disabled).toBe(true);
    expect(guest?.querySelector<HTMLButtonElement>('[data-testid="members-list-revoke"]')?.disabled).toBe(true);
    const other = row(el, 'usr_other');
    expect(other?.querySelector<HTMLButtonElement>('[data-testid="members-list-role-select"]')?.disabled).toBe(false);
    expect(other?.querySelector<HTMLButtonElement>('[data-testid="members-list-revoke"]')?.disabled).toBe(false);
  });

  it('renders the body as a labelled list of cards, one per member', async () => {
    const { el } = await mount();

    const list = el.querySelector('ul[role="list"]');
    expect(list?.querySelectorAll(':scope > li[data-testid="members-list-row"]')).toHaveLength(3);
    expect(el.querySelector('table')).toBeNull();
  });
});

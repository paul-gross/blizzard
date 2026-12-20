import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { OPERATOR_ME_RESPONSE, settle, stubError, stubHubClient, type RequestClientStub } from 'fleet/testing';
import { HubSettingsPage } from './hub-settings-page';
import { SettingsTabs } from '../settings-tabs';

describe('HubSettingsPage', () => {
  let stub: RequestClientStub;
  afterEach(() => { stub?.restore(); sessionStorage.clear(); document.body.innerHTML = ''; });

  it('does not read or render settings for a tenant superuser', async () => {
    const permissions = OPERATOR_ME_RESPONSE.permissions.filter((p) => p !== 'settings:admin');
    const me = { ...OPERATOR_ME_RESPONSE, role: 'superuser' as const, hub_admin: false, permissions,
      tenants: OPERATOR_ME_RESPONSE.tenants.map((tenant) => ({ ...tenant, role: 'superuser' as const, permissions })) };
    stub = stubHubClient({ 'GET /api/me': () => me });
    await TestBed.configureTestingModule({ imports: [HubSettingsPage], providers: [provideZonelessChangeDetection(), provideRouter([]),
      provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } }))] }).compileComponents();
    const fixture = TestBed.createComponent(HubSettingsPage);
    await settle(fixture);
    expect((fixture.nativeElement as HTMLElement).textContent).toContain('Hub settings are not available');
    expect(stub.forRoute('/api/admin/settings', 'GET')).toHaveLength(0);
    expect(stub.forRoute('/api/admin/settings/changes', 'GET')).toHaveLength(0);
    const tabs = TestBed.createComponent(SettingsTabs);
    await settle(tabs);
    expect((tabs.nativeElement as HTMLElement).querySelector('[data-testid="settings-tab-hub-settings"]')).toBeNull();
  });

  it('does not read settings or history while identity is pending', async () => {
    stub = stubHubClient({ 'GET /api/me': () => new Promise<never>(() => undefined) });
    await TestBed.configureTestingModule({ imports: [HubSettingsPage], providers: [provideZonelessChangeDetection(), provideRouter([]),
      provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } }))] }).compileComponents();
    const fixture = TestBed.createComponent(HubSettingsPage);
    fixture.detectChanges();
    await new Promise((resolve) => setTimeout(resolve, 0));
    fixture.detectChanges();
    expect(stub.forRoute('/api/admin/settings', 'GET')).toHaveLength(0);
    expect(stub.forRoute('/api/admin/settings/changes', 'GET')).toHaveLength(0);
  });

  const change = (id: number) => ({ id, revision: id, op: 'edit' as const, door: 'api' as const, actor: 'pgross', recorded_at: '2026-01-02T00:00:00Z',
    apply_id: null, diff: [{ field: 'produces_mode', old: 'warn', new: 'enforce', old_label: null, new_label: null }] });

  async function mountAuthorized(
    patch: NonNullable<Parameters<typeof stubHubClient>[0]['PATCH /api/admin/settings']>,
    changes: ReturnType<typeof change>[] = [],
    cadence = 61,
  ) {
    const permissions = [...OPERATOR_ME_RESPONSE.permissions, 'settings:admin' as const];
    const me = { ...OPERATOR_ME_RESPONSE, permissions, tenants: OPERATOR_ME_RESPONSE.tenants.map((t) => ({ ...t, permissions })) };
    const rows = () => [
      { key: 'sweeps.cadence.interval_seconds', value: cadence, default: 60, lifetime: 'pass' as const, source: 'entry' as const, revision: 1, written_at: null, written_by: 'seed' },
      { key: 'produces_mode', value: 'warn', default: 'warn', lifetime: 'pass' as const, source: 'default' as const, revision: null, written_at: null, written_by: null },
      { key: 'route_token_mode', value: 'enforce', default: 'warn', lifetime: 'pass' as const, source: 'entry' as const, revision: 1, written_at: null, written_by: 'seed' },
      { key: 'action_pass_seconds', value: revision === 9 ? 600 : 300, default: 300, lifetime: 'pass' as const, source: 'default' as const, revision: null, written_at: null, written_by: null },
    ];
    let revision = 7;
    stub = stubHubClient({ 'GET /api/me': () => me, 'GET /api/admin/settings': () => ({ revision, settings: rows() }),
      'GET /api/admin/settings/changes': () => ({ changes, next_before: null }), 'PATCH /api/admin/settings': patch });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    await TestBed.configureTestingModule({ imports: [HubSettingsPage], providers: [provideZonelessChangeDetection(), provideRouter([]),
      provideTanStackQuery(client)] }).compileComponents();
    const fixture = TestBed.createComponent(HubSettingsPage);
    document.body.appendChild(fixture.nativeElement);
    await settle(fixture);
    const refetchAt = async (next: number) => {
      revision = next;
      await client.invalidateQueries();
      await settle(fixture);
    };
    return { fixture, el: fixture.nativeElement as HTMLElement, refetchAt };
  }

  const written = () => stub.forRoute('/api/admin/settings', 'PATCH');
  const byId = <E extends HTMLElement>(id: string) => document.querySelector<E>(`[data-testid="${id}"]`);
  const text = (id: string) => byId(id)?.textContent?.replace(/\s+/g, ' ').trim();
  const typeSeconds = (value: string) => {
    const input = byId<HTMLInputElement>('hub-setting-action_pass_seconds-input')!;
    input.value = value;
    input.dispatchEvent(new Event('input'));
  };
  /** Edits one key, resets another, and types into a third. */
  async function editThree(fixture: { detectChanges(): void }, seconds = '10') {
    byId<HTMLInputElement>('hub-setting-produces_mode-input-enforce')!.click();
    byId<HTMLButtonElement>('hub-setting-route_token_mode-reset')!.click();
    typeSeconds(seconds);
    await settle(fixture as never);
  }

  it('lays the settings out with their status', async () => {
    await mountAuthorized(() => ({ revision: 8, settings: [] }));
    expect(stub.forRoute('/api/admin/settings', 'GET')).toHaveLength(1);
    expect(stub.forRoute('/api/admin/settings/changes', 'GET')).toHaveLength(1);
    expect(text('hub-setting-produces_mode-status')).toBe('Default');
    expect(text('hub-setting-route_token_mode-status')).toBe('Custom');
    expect(text('hub-setting-route_token_mode-source')).toContain('Custom value. The default is Warn.');
    expect(text('hub-settings-unsaved')).toBe('No unsaved changes');
    expect(byId<HTMLButtonElement>('hub-settings-save')!.disabled).toBe(true);
    const tabs = TestBed.createComponent(SettingsTabs);
    await settle(tabs);
    expect((tabs.nativeElement as HTMLElement).querySelector('[data-testid="settings-tab-hub-settings"]')).not.toBeNull();
  });

  it('sends every change in one PATCH at the read revision, then clears the drafts', async () => {
    const { fixture } = await mountAuthorized(() => ({ revision: 8, settings: [] }));
    await editThree(fixture);
    expect(text('hub-settings-unsaved')).toBe('3 unsaved changes');
    byId<HTMLButtonElement>('hub-settings-save')!.click();
    await settle(fixture);
    expect(written()).toHaveLength(1);
    expect(written()[0].body).toEqual({ set: { produces_mode: 'enforce', action_pass_seconds: 600 }, unset: ['route_token_mode'] });
    expect(written()[0].headers['if-match']).toBe('7');
    expect(text('hub-settings-unsaved')).toBe('No unsaved changes');
  });

  it('discards every draft without a write', async () => {
    const { fixture } = await mountAuthorized(() => ({ revision: 8, settings: [] }));
    await editThree(fixture);
    byId<HTMLButtonElement>('hub-settings-discard')!.click();
    await settle(fixture);
    expect(text('hub-settings-unsaved')).toBe('No unsaved changes');
    expect(text('hub-setting-route_token_mode-status')).toBe('Custom');
    expect(written()).toHaveLength(0);
  });

  it('holds the save while a change does not parse', async () => {
    const { fixture } = await mountAuthorized(() => ({ revision: 8, settings: [] }));
    typeSeconds('x');
    await settle(fixture);
    expect(text('hub-settings-unsaved')).toContain('1 to fix');
    expect(byId<HTMLButtonElement>('hub-settings-save')!.disabled).toBe(true);
  });

  it("shows the hub's settings-invalid refusal on the save bar and keeps the drafts", async () => {
    const message = 'action_pass_seconds must be at most 86400';
    const { fixture } = await mountAuthorized(() => stubError(422, { type: 'urn:blizzard:problem:settings-invalid', status: 422,
      detail: `config: ${message}`, errors: { config: message } }));
    await editThree(fixture);
    byId<HTMLButtonElement>('hub-settings-save')!.click();
    await settle(fixture);
    expect(text('hub-settings-save-error')).toContain(message);
    typeSeconds('11');
    await settle(fixture);
    expect(text('hub-settings-unsaved')).toBe('3 unsaved changes');
  });

  it('switches a unit through the picker without a draft, keeping the unit shown', async () => {
    const { fixture } = await mountAuthorized(() => ({ revision: 8, settings: [] }));
    byId<HTMLButtonElement>('hub-setting-action_pass_seconds-input-unit')!.click();
    await settle(fixture);
    byId<HTMLElement>('hub-setting-action_pass_seconds-input-unit-1')!.click();
    await settle(fixture);
    expect(byId<HTMLInputElement>('hub-setting-action_pass_seconds-input')!.value).toBe('300');
    expect(text('hub-settings-unsaved')).toBe('No unsaved changes');
    expect(text('hub-setting-action_pass_seconds-status')).toBe('Default');
    expect(byId<HTMLButtonElement>('hub-settings-save')!.disabled).toBe(true);
  });

  it.each([61, 2 ** 53])('keeps %s seconds unchanged across a minutes round trip and saves only the unrelated edit', async (cadence) => {
    const { fixture } = await mountAuthorized(() => ({ revision: 8, settings: [] }), [], cadence);
    const id = 'hub-setting-sweeps.cadence.interval_seconds';
    for (const unit of [60, 1]) {
      byId<HTMLButtonElement>(`${id}-input-unit`)!.click();
      await settle(fixture);
      byId<HTMLElement>(`${id}-input-unit-${unit}`)!.click();
      await settle(fixture);
      if (Number.isSafeInteger(cadence)) {
        expect(byId<HTMLInputElement>(`${id}-input`)!.value).toBe(String(cadence / unit));
        expect(text(`${id}-error`)).toBeFalsy();
      } else {
        expect(byId<HTMLInputElement>(`${id}-input`)!.value).toBe('');
        expect(text(`${id}-error`)).toContain('blizzard hub admin settings set sweeps.cadence.interval_seconds');
      }
      expect(text('hub-settings-unsaved')).toBe('No unsaved changes');
    }
    typeSeconds('10');
    await settle(fixture);
    byId<HTMLButtonElement>('hub-settings-save')!.click();
    await settle(fixture);
    expect(written()[0].body).toEqual({ set: { action_pass_seconds: 600 }, unset: [] });
  });

  it.each(['replace', 'reset'])('can deliberately %s an oversized cadence', async (action) => {
    const { fixture } = await mountAuthorized(() => ({ revision: 8, settings: [] }), [], 2 ** 53);
    const key = 'sweeps.cadence.interval_seconds';
    if (action === 'reset') {
      byId<HTMLButtonElement>(`hub-setting-${key}-reset`)!.click();
    } else {
      const input = byId<HTMLInputElement>(`hub-setting-${key}-input`)!;
      input.value = '90';
      input.dispatchEvent(new Event('input'));
    }
    await settle(fixture);
    byId<HTMLButtonElement>('hub-settings-save')!.click();
    await settle(fixture);
    expect(written()[0].body).toEqual(action === 'reset' ? { set: {}, unset: [key] } : { set: { [key]: 90 }, unset: [] });
  });

  it('lets go of the read once an edit is reverted, so a refetch shows and saves against the new one', async () => {
    const { fixture, refetchAt } = await mountAuthorized(() => ({ revision: 10, settings: [] }));
    typeSeconds('10');
    await settle(fixture);
    typeSeconds('5');
    await settle(fixture);
    expect(text('hub-settings-unsaved')).toBe('No unsaved changes');
    await refetchAt(9);
    expect(byId<HTMLInputElement>('hub-setting-action_pass_seconds-input')!.value).toBe('10');
    byId<HTMLInputElement>('hub-setting-produces_mode-input-enforce')!.click();
    await settle(fixture);
    byId<HTMLButtonElement>('hub-settings-save')!.click();
    await settle(fixture);
    expect(written()[0].headers['if-match']).toBe('9');
    expect(written()[0].body).toEqual({ set: { produces_mode: 'enforce' }, unset: [] });
  });

  it('saves at the revision the drafts started from, even after a refetch', async () => {
    const { fixture, refetchAt } = await mountAuthorized(() => stubError(409, { type: 'urn:blizzard:problem:revision-conflict', status: 409, detail: 'conflict' }));
    await editThree(fixture);
    await refetchAt(9);
    byId<HTMLButtonElement>('hub-settings-save')!.click();
    await settle(fixture);
    expect(written()[0].headers['if-match']).toBe('7');
    expect(text('hub-settings-save-error')).toContain('Someone else changed the settings');
  });

  it('answers a 409 on the save bar and keeps the drafts', async () => {
    const { fixture } = await mountAuthorized(() => stubError(409, { type: 'urn:blizzard:problem:revision-conflict', status: 409, detail: 'conflict' }));
    await editThree(fixture);
    byId<HTMLButtonElement>('hub-settings-save')!.click();
    await settle(fixture);
    expect(text('hub-settings-save-error')).toContain('Someone else changed the settings');
    expect(written()).toHaveLength(1);
    expect(text('hub-setting-produces_mode-status')).toBe('Unsaved');
  });

  it('lists each history change as a revision row on the Revisions tab', async () => {
    const { fixture } = await mountAuthorized(() => ({ revision: 8, settings: [] }), [change(2), change(1)]);
    byId('hub-settings-tab-revisions')!.click();
    await settle(fixture);
    const revisions = byId('hub-settings-revisions')!;
    expect(revisions.querySelectorAll('[data-testid^="hub-settings-revision-"]:not([data-testid$="-number"]):not([data-testid$="-op"])')).toHaveLength(2);
    expect(byId('hub-settings-revision-2')!.closest('li')!.getAttribute('aria-label')).toBe('Revision 2');
    expect(text('hub-settings-revision-2-number')).toBe('r2');
    expect(revisions.textContent).toContain('Enforce');
  });
});

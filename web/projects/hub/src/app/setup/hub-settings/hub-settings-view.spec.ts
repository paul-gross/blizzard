import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';

import type { HubSettingRow } from './hub-settings.domain';
import { groupsOf, type SettingDraft } from './hub-settings-draft.model';
import { HubSettingsView } from './hub-settings-view';

const row = (key: string, value: unknown): HubSettingRow => ({
  key, value, default: value, lifetime: 'pass', source: 'default', revision: null, written_at: null, written_by: null,
});

function mount(inputs: { allowed?: boolean; drafts?: Record<string, SettingDraft>; formError?: string | null } = {}) {
  TestBed.configureTestingModule({ providers: [provideZonelessChangeDetection(), provideRouter([])] });
  const fixture = TestBed.createComponent(HubSettingsView);
  const set = (name: string, value: unknown) => fixture.componentRef.setInput(name, value);
  set('allowed', inputs.allowed ?? true);
  set('identityPending', false);
  set('state', 'ready');
  set('groups', groupsOf([row('produces_mode', 'warn'), row('action_pass_seconds', 300)], inputs.drafts ?? {}));
  set('saving', false);
  set('fieldErrors', {});
  set('formError', inputs.formError ?? null);
  set('revisions', []);
  set('historyState', 'empty');
  set('entries', []);
  set('hasNext', false);
  set('loadingNext', false);
  fixture.detectChanges();
  const el = fixture.nativeElement as HTMLElement;
  return { el, q: <E extends HTMLElement>(id: string) => el.querySelector<E>(`[data-testid="${id}"]`) };
}

describe('HubSettingsView', () => {
  it('groups the settings into titled sections', () => {
    const { q } = mount();
    expect(q('hub-settings-section-work-checks')?.textContent).toContain('produces_mode');
    expect(q('hub-settings-section-actions')?.textContent).toContain('action_pass_seconds');
  });

  it('counts unsaved changes and those still to fix, and holds Save while any must be fixed', () => {
    const { q } = mount({ drafts: { produces_mode: { text: 'enforce', unit: 1, reset: false }, action_pass_seconds: { text: 'x', unit: 60, reset: false } } });
    expect(q('hub-settings-unsaved')?.textContent?.replace(/\s+/g, ' ')).toContain('2 unsaved changes · 1 to fix');
    expect(q<HTMLButtonElement>('hub-settings-save')!.disabled).toBe(true);
    expect(q<HTMLButtonElement>('hub-settings-discard')!.disabled).toBe(false);
  });

  it('shows a page-level refusal on the save bar', () => {
    expect(mount({ formError: 'conflict' }).q('hub-settings-save-error')?.textContent).toContain('conflict');
  });

  it('says the page is unavailable without the permission', () => {
    expect(mount({ allowed: false }).el.textContent).toContain('Hub settings are not available.');
  });
});

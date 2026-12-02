import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import type { HubSettingRow } from './hub-settings.domain';
import { groupsOf, type SettingDraft } from './hub-settings-draft.model';
import { HubSettingField } from './hub-setting-field';

const row = (key: string, value: unknown, extra: Partial<HubSettingRow> = {}): HubSettingRow => ({
  key, value, default: value, lifetime: 'pass', source: 'default', revision: null, written_at: null, written_by: null, ...extra,
});

function mount(r: HubSettingRow, opts: { draft?: SettingDraft; disabled?: boolean; serverError?: string } = {}) {
  TestBed.configureTestingModule({ providers: [provideZonelessChangeDetection()] });
  const fixture = TestBed.createComponent(HubSettingField);
  const field = groupsOf([r], opts.draft ? { [r.key]: opts.draft } : {})[0].fields[0];
  fixture.componentRef.setInput('field', field);
  fixture.componentRef.setInput('disabled', opts.disabled ?? false);
  fixture.componentRef.setInput('serverError', opts.serverError ?? null);
  const drafts: SettingDraft[] = [];
  fixture.componentInstance.draftChange.subscribe((d) => drafts.push(d));
  fixture.detectChanges();
  const el = fixture.nativeElement as HTMLElement;
  const q = <E extends HTMLElement>(id: string) => el.querySelector<E>(`[data-testid="${id}"]`);
  return { el, q, drafts };
}

describe('HubSettingField', () => {
  it('shows the title, key, default status and source line', () => {
    const { el, q } = mount(row('produces_mode', 'warn'));
    expect(el.querySelector('.title')?.textContent).toBeTruthy();
    expect(el.querySelector('.key')?.textContent).toBe('produces_mode');
    expect(q('hub-setting-produces_mode-status')?.textContent?.trim()).toBe('Default');
    expect(q('hub-setting-produces_mode-source')?.textContent).toContain('Using the default.');
  });

  it('words a custom value against its default with who set it, and resets it', () => {
    const { q, drafts } = mount(row('produces_mode', 'enforce', { default: 'warn', source: 'entry', revision: 1, written_by: 'seed' }));
    expect(q('hub-setting-produces_mode-status')?.textContent?.trim()).toBe('Custom');
    const source = q('hub-setting-produces_mode-source')?.textContent?.replace(/\s+/g, ' ');
    expect(source).toContain('Custom value. The default is Warn.');
    expect(source).toContain('changed by seed, revision 1');
    q<HTMLButtonElement>('hub-setting-produces_mode-reset')!.click();
    expect(drafts).toEqual([{ text: 'warn', unit: 1, reset: true }]);
  });

  it('marks a pending reset and hides the reset action when disabled', () => {
    const r = row('produces_mode', 'enforce', { default: 'warn', source: 'entry' });
    const pending = mount(r, { draft: { text: 'warn', unit: 1, reset: true } });
    expect(pending.q('hub-setting-produces_mode-status')?.textContent?.trim()).toBe('Unsaved · back to default');
    expect(pending.q('hub-setting-produces_mode-source')?.textContent).toContain('Returns to the default (Warn) when you save.');
    TestBed.resetTestingModule();
    expect(mount(r, { disabled: true }).q('hub-setting-produces_mode-reset')).toBeNull();
  });

  it('emits drafts from a radio card, a switch, and a number with its unit', () => {
    const radio = mount(row('produces_mode', 'warn'));
    radio.q<HTMLInputElement>('hub-setting-produces_mode-input-enforce')!.click();
    expect(radio.drafts.at(-1)).toEqual({ text: 'enforce', unit: 1, reset: false });
    TestBed.resetTestingModule();

    const sw = mount(row('close_forge_writes_enabled', true));
    const button = sw.q<HTMLButtonElement>('hub-setting-close_forge_writes_enabled-input')!;
    expect(button.getAttribute('aria-checked')).toBe('true');
    button.click();
    expect(sw.drafts.at(-1)).toEqual({ text: 'false', unit: 1, reset: false });
    TestBed.resetTestingModule();

    const num = mount(row('action_pass_seconds', 300));
    const input = num.q<HTMLInputElement>('hub-setting-action_pass_seconds-input')!;
    expect(input.value).toBe('5');
    input.value = '10';
    input.dispatchEvent(new Event('input'));
    expect(num.drafts.at(-1)).toEqual({ text: '10', unit: 60, reset: false });
  });

  it("shows a parse error, else the hub's refusal for the key", () => {
    const bad = mount(row('action_pass_seconds', 300), { draft: { text: 'x', unit: 60, reset: false }, serverError: 'too small' });
    expect(bad.q('hub-setting-action_pass_seconds-error')?.textContent).toContain('Enter a number.');
    TestBed.resetTestingModule();
    const refused = mount(row('action_pass_seconds', 300), { serverError: 'too small' });
    expect(refused.q('hub-setting-action_pass_seconds-error')?.textContent).toContain('too small');
  });
});

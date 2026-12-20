import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';

import type { HubSettingRow } from './hub-settings.domain';
import { groupsOf, type SettingDraft } from './hub-settings-draft.model';
import { HubSettingsView } from './hub-settings-view';
import type { RevisionRowVm } from '../../core/config-history/config-history.model';

const row = (key: string, value: unknown): HubSettingRow => ({
  key, value, default: value, lifetime: 'pass', source: 'default', revision: null, written_at: null, written_by: null,
});

function mount(inputs: { allowed?: boolean; drafts?: Record<string, SettingDraft>; formError?: string | null; revisions?: readonly RevisionRowVm[] } = {}) {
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
  set('revisions', inputs.revisions ?? []);
  set('historyState', inputs.revisions?.length ? 'ready' : 'empty');
  set('hasNext', false);
  set('loadingNext', false);
  fixture.detectChanges();
  const el = fixture.nativeElement as HTMLElement;
  return { fixture, el, q: <E extends HTMLElement>(id: string) => el.querySelector<E>(`[data-testid="${id}"]`) };
}

describe('HubSettingsView', () => {
  it('groups the settings into titled sections', () => {
    const { q } = mount();
    expect(q('hub-settings-section-work-checks')?.textContent).toContain('produces_mode');
    expect(q('hub-settings-section-actions')?.textContent).toContain('action_pass_seconds');
  });

  it('counts unsaved changes and those still to fix, and holds Save while any must be fixed', () => {
    const { q } = mount({ drafts: { produces_mode: { text: 'enforce', unit: 1, reset: false }, action_pass_seconds: { text: 'x', unit: 60, reset: false } } });
    expect(q('hub-settings-unsaved')?.textContent?.replace(/[\s\u2060]+/g, ' ')).toContain('2 unsaved changes · 1 to fix');
    expect(q<HTMLButtonElement>('hub-settings-save')!.disabled).toBe(true);
    expect(q<HTMLButtonElement>('hub-settings-discard')!.disabled).toBe(false);
  });

  it('shows a page-level refusal on the save bar', () => {
    expect(mount({ formError: 'conflict' }).q('hub-settings-save-error')?.textContent).toContain('conflict');
  });

  it('says the page is unavailable without the permission', () => {
    expect(mount({ allowed: false }).el.textContent).toContain('Hub settings are not available.');
  });

  it('opens with an Overview panel and one titled section panel per group', () => {
    const { el, q } = mount();
    expect(el.textContent).toContain('Settings that apply across the whole hub.');
    expect(q('hub-settings-section-work-checks')?.getAttribute('role')).toBe('region');
  });

  it('heads each group with an h2 that names its region, above the field h3s', () => {
    const { el, q } = mount();
    const section = q('hub-settings-section-work-checks')!;
    const heading = section.querySelector('h2')!;
    expect(heading.textContent?.trim()).toBe('Checks on submitted work');
    expect(section.getAttribute('aria-labelledby')).toBe(heading.id);
    expect(el.ownerDocument.getElementById(heading.id)).toBe(heading);
    expect(heading.compareDocumentPosition(section.querySelector('h3')!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("lists each group's fields as one labelled list, and keeps a field's input and focus while its draft changes", async () => {
    const { fixture, el, q } = mount();
    document.body.appendChild(el);
    try {
      const list = q('hub-settings-section-actions')!.querySelector('ul')!;
      expect(list.getAttribute('aria-label')).toBe('Hub actions');
      expect(list.textContent).toContain('action_pass_seconds');

      const input = list.querySelector('input')!;
      input.focus();
      fixture.componentRef.setInput(
        'groups',
        groupsOf([row('produces_mode', 'warn'), row('action_pass_seconds', 300)], { action_pass_seconds: { text: '30', unit: 60, reset: false } }),
      );
      fixture.detectChanges();
      await fixture.whenStable();

      expect(list.querySelector('input')).toBe(input);
      expect(document.activeElement).toBe(input);
    } finally {
      el.remove();
    }
  });

  it('shows a quiet save bar with nothing unsaved', () => {
    const { q } = mount();
    expect(q('hub-settings-unsaved')?.textContent).toContain('No unsaved changes');
    expect(q<HTMLButtonElement>('hub-settings-save')!.disabled).toBe(true);
  });

  it('lists every group under "On this page", the first marked current', () => {
    const { el } = mount();
    const toc = el.querySelector('nav.toc')!;
    expect(toc.textContent).toContain('On this page');
    const links = Array.from(toc.querySelectorAll<HTMLAnchorElement>('.toc-link'));
    expect(links.map((a) => a.getAttribute('href'))).toEqual(['#hub-settings-group-work-checks', '#hub-settings-group-actions']);
    expect(links[0].getAttribute('aria-current')).toBe('true');
    expect(links[1].getAttribute('aria-current')).toBeNull();
  });

  it('lists the revisions on the Revisions tab, without the save bar or the page list', async () => {
    const revision: RevisionRowVm = {
      id: 4, revision: 2, op: 'edit', fields: '', at: '2026-01-01T00:00:00Z', actor: 'a', door: 'api', applyId: null, created: false,
      changes: [{ field: 'Work checks', old: 'Warn', new: 'Enforce' }],
    };
    const { fixture, el, q } = mount({ revisions: [revision] });
    q('hub-settings-tab-revisions')!.click();
    await fixture.whenStable();
    expect(q('hub-settings-revisions')?.textContent).toContain('Enforce');
    expect(q('hub-settings-unsaved')).toBeNull();
    expect(el.querySelector('nav.toc')).toBeNull();
  });
});

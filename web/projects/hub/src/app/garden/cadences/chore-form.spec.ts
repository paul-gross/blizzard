import { Component, input, provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { form } from '@angular/forms/signals';

import type { Urgency } from 'fleet/core';
import type { KitAsyncStateValue } from 'fleet/kit';
import { type ChoreDraft, EMPTY_CHORE_DRAFT } from '../core/cadence.domain';
import { choreEditRules } from './chore.form';
import { FleetChoreForm } from './chore-form';

const DRAFT: ChoreDraft = { ...EMPTY_CHORE_DRAFT, key: 'nightly', routine: 'nightly' };
const URGENT = { id: 'u', slug: 'urgent', name: 'Urgent', default: false, retired: false } as Urgency;

@Component({
  selector: 'app-test-chore-form-host',
  imports: [FleetChoreForm],
  template: `<app-chore-form
    [form]="editTree"
    [scopeOptions]="scopeOptions()"
    [scopesState]="scopesState()"
    [urgencies]="urgencies()"
    [heldMode]="heldMode()"
    (save)="saves = saves + 1"
    (cancel)="cancels = cancels + 1"
  />`,
})
class Host {
  readonly scopeOptions = input<readonly string[]>([]);
  readonly scopesState = input<KitAsyncStateValue>('ready');
  readonly urgencies = input<readonly Urgency[]>([]);
  readonly heldMode = input<string | null>(null);
  readonly draft = signal<ChoreDraft>(EMPTY_CHORE_DRAFT);
  readonly editTree = form(this.draft, choreEditRules);
  saves = 0;
  cancels = 0;
}

describe('FleetChoreForm', () => {
  async function mount(inputs: { draft?: ChoreDraft; heldMode?: string | null; scopeOptions?: readonly string[]; scopesState?: KitAsyncStateValue } = {}) {
    await TestBed.configureTestingModule({
      imports: [Host],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    const fixture = TestBed.createComponent(Host);
    fixture.componentRef.setInput('scopeOptions', inputs.scopeOptions ?? []);
    fixture.componentRef.setInput('scopesState', inputs.scopesState ?? 'ready');
    fixture.componentRef.setInput('heldMode', inputs.heldMode ?? null);
    fixture.componentInstance.draft.set(inputs.draft ?? DRAFT);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;
    const q = (suffix: string) => el.querySelector<HTMLElement>(`[data-testid="gardening-chore-form-${suffix}"]`);
    return { fixture, host: fixture.componentInstance, el, q };
  }

  it('binds the mode, promote, and note fields into the draft it is handed', async () => {
    const { fixture, host, q } = await mount();

    q('mode-delta')!.click();
    q('promote')!.click();
    const note = q('note') as HTMLTextAreaElement;
    note.value = 'line one\nline two';
    note.dispatchEvent(new Event('input', { bubbles: true }));
    await fixture.whenStable();

    expect(host.draft()).toMatchObject({ mode: 'delta', promote: false, note: 'line one\nline two' });
  });

  it('renders no key field, and the note as a multiline box', async () => {
    const { q } = await mount();
    expect(q('key')).toBeNull();
    expect(q('note')?.tagName).toBe('TEXTAREA');
  });

  it('offers the scopes as the routine default, all linked, or chosen', async () => {
    const { fixture, host, q } = await mount({ scopeOptions: ['web', 'hub'] });

    expect(host.draft().scopesMode).toBe('all');
    expect(q('scope-web')).toBeNull();
    q('scopes-default')!.click();
    await fixture.whenStable();
    expect(host.draft().scopesMode).toBe('default');
    q('scopes-chosen')!.click();
    await fixture.whenStable();
    expect(host.draft().scopesMode).toBe('chosen');
    expect(q('scope-web')).not.toBeNull();
    expect(q('scope-hub')).not.toBeNull();
  });

  it('checks the chosen scopes and toggles one in and out of the draft', async () => {
    const { fixture, host, q } = await mount({ draft: { ...DRAFT, scopesMode: 'chosen', scopes: ['old'] }, scopeOptions: ['web', 'old'] });

    const box = (slug: string) => q(`scope-${slug}`) as HTMLInputElement;
    expect(box('old').checked).toBe(true);
    expect(box('web').checked).toBe(false);
    box('web').click();
    await fixture.whenStable();
    expect(host.draft().scopes).toEqual(['old', 'web']);
    box('old').click();
    await fixture.whenStable();
    expect(host.draft().scopes).toEqual(['web']);
    expect(host.editTree.scopes().touched()).toBe(true);
  });

  it('says so when the routine links no scope to choose from', async () => {
    const { q } = await mount({ draft: { ...DRAFT, scopesMode: 'chosen', scopes: [] }, scopesState: 'empty' });
    expect(q('scopes-empty')?.textContent).toContain('No scope is linked to this routine.');
    expect(q('scopes-loading')).toBeNull();
  });

  it('says the scopes are loading, not absent, while the routine is still read', async () => {
    const { q } = await mount({ draft: { ...DRAFT, scopesMode: 'chosen', scopes: [] }, scopesState: 'loading' });
    expect(q('scopes-loading')).not.toBeNull();
    expect(q('scopes-empty')).toBeNull();
  });

  it('says the scopes are unavailable when their read fails', async () => {
    const { q } = await mount({ draft: { ...DRAFT, scopesMode: 'chosen', scopes: ['web'] }, scopeOptions: ['web'], scopesState: 'error' });
    expect(q('scopes-error')).not.toBeNull();
    expect(q('scope-web')).toBeNull();
    expect(q('scopes-empty')).toBeNull();
  });

  it('offers a held mode this build does not know as itself, kept once another is picked', async () => {
    const { fixture, el, q } = await mount({ draft: { ...DRAFT, mode: 'sampled' }, heldMode: 'sampled' });

    const labels = () =>
      Array.from(el.querySelectorAll('[data-testid^="gardening-chore-form-mode-"]')).map((o) => o.closest('label')?.textContent?.trim());
    expect(labels()).toEqual(['full', 'delta', 'sampled']);
    q('mode-delta')!.click();
    await fixture.whenStable();
    expect(labels()).toEqual(['full', 'delta', 'sampled']);
  });

  it('starts at the routine default and binds a selected urgency', async () => {
    const { fixture, host, q } = await mount();
    fixture.componentRef.setInput('urgencies', [URGENT]);
    await fixture.whenStable();
    const trigger = q('urgency')!;
    expect(trigger.textContent).toContain('Routine default');
    trigger.click();
    await fixture.whenStable();
    [...document.body.querySelectorAll<HTMLElement>('[role="option"]')].find((o) => o.textContent?.trim() === 'Urgent')!.click();
    await fixture.whenStable();
    expect(host.draft().urgency).toBe('urgent');
    fixture.destroy();
  });

  it('judges a blank routine required, with its field marked', async () => {
    const { fixture, host, q } = await mount({ draft: { ...DRAFT, routine: '' } });
    host.editTree.routine().markAsTouched();
    await fixture.whenStable();
    expect(host.editTree.routine().errors().map((e) => e.kind)).toEqual(['required']);
    expect(q('routine')!.closest('fleet-kit-field')!.querySelector('.req')).not.toBeNull();
  });

  it('emits save and cancel', async () => {
    const { fixture, host, q } = await mount();
    q('save')!.click();
    q('cancel')!.click();
    await fixture.whenStable();
    expect(host.saves).toBe(1);
    expect(host.cancels).toBe(1);
  });
});

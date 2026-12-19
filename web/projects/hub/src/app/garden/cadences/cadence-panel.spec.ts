import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { form } from '@angular/forms/signals';
import { provideRouter } from '@angular/router';

import { compactRef } from 'fleet/core';

import {
  gardenCadence,
  gardenCadenceAttention,
  gardenCadenceErrand,
  gardenChore,
  gardenErrandRun,
} from '../core/cadence.builders';
import { type CadenceDraft, type ChoreDraft } from '../core/cadence.domain';
import { toChoreDraft, toDraft } from '../core/cadence.translate';
import { cadenceEditRules } from './cadence.form';
import { type CadencePanelVm, FleetCadencePanel } from './cadence-panel';
import { choreEditRules } from './chore.form';
import { cadencePanelVm } from './gardening-cadence-detail.model';

const CADENCE = gardenCadence({
  slug: 'evening',
  name: 'Evening sweep',
  chores: [gardenChore(), gardenChore({ id: 'chr_2', key: 'odd', mode: { kind: 'unknown', raw: 'sampled' }, scopes: ['web'] })],
  attention: [gardenCadenceAttention()],
});
const ERRANDS = [
  gardenCadenceErrand({ scope: 'blizzard', lastRun: gardenErrandRun() }),
  gardenCadenceErrand({ scope: 'gone', state: 'stopped', dueAt: null, attention: [{ chore: 'nightly', scope: 'gone', reason: 'scope_unknown' }] }),
  gardenCadenceErrand({ chore: 'odd', scope: 'web', state: 'due' }),
];
const VM = cadencePanelVm(CADENCE, null, ERRANDS)!;

describe('FleetCadencePanel', () => {
  async function mount(inputs: { vm?: CadencePanelVm | null; canEdit?: boolean; editPending?: boolean } = {}) {
    await TestBed.configureTestingModule({
      imports: [FleetCadencePanel],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
    const fixture = TestBed.createComponent(FleetCadencePanel);
    fixture.componentRef.setInput('vm', inputs.vm === undefined ? VM : inputs.vm);
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('canEdit', inputs.canEdit ?? true);
    fixture.componentRef.setInput('editPending', inputs.editPending ?? false);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;
    const q = (testid: string) => el.querySelector<HTMLElement>(`[data-testid="${testid}"]`);
    const click = async (testid: string) => {
      q(testid)!.click();
      await fixture.whenStable();
    };
    const type = async (testid: string, value: string) => {
      const input = q(testid) as HTMLInputElement;
      input.value = value;
      input.dispatchEvent(new Event('input', { bubbles: true }));
      await fixture.whenStable();
    };
    return { fixture, el, q, click, type };
  }

  /** Mounts a second panel in the same module, handed `vm`. */
  async function remount(vm: CadencePanelVm) {
    const fixture = TestBed.createComponent(FleetCadencePanel);
    fixture.componentRef.setInput('vm', vm);
    fixture.componentRef.setInput('state', 'ready');
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;
    return { q: (testid: string) => el.querySelector<HTMLElement>(`[data-testid="${testid}"]`) };
  }

  it('shows the rhythm and the single next moment', async () => {
    const { el, q } = await mount();

    expect(q('gardening-cadence-panel-rhythm')?.textContent).toContain('0 20 * * * America/Chicago, at least 10 days apart');
    const moments = el.querySelectorAll('[data-testid="gardening-cadence-panel-moment"]');
    expect(moments).toHaveLength(1);
    expect(moments[0].textContent).toContain(VM.nextMoment!.text);
  });

  it('heads the cadence with its name, its slug only when it differs, and its state', async () => {
    const { q, fixture } = await mount();
    const line = () => q('gardening-cadence-panel-head')!.querySelector('.line')!.textContent!.replace(/\u2060/g, '');
    expect(q('gardening-cadence-panel-head')?.querySelector('h3')?.textContent).toBe(VM.name);
    expect(q('gardening-cadence-panel-slug')?.textContent).toBe('evening');
    expect(line()).toBe(`${VM.name}· evening· enabled`);
    expect(q('gardening-cadence-panel-state')?.textContent).toContain('enabled');

    fixture.componentRef.setInput('vm', { ...VM, name: 'evening' });
    await fixture.whenStable();
    expect(q('gardening-cadence-panel-slug')).toBeNull();
    expect(line()).toBe('evening· enabled');
  });

  it('qualifies each chore\'s routine link with the cadence\'s project, on All', async () => {
    const { fixture, q } = await mount();
    fixture.componentRef.setInput('recordProject', 'winter');
    await fixture.whenStable();

    expect(q('gardening-cadence-chore-nightly')!.querySelectorAll('a[href="/gardening/routines/winter/nightly"]')).toHaveLength(1);
  });

  it('heads each chore with its key, short ref, its routine named only when it differs, "all scopes" only when all, and mode', async () => {
    const { q } = await mount();

    const parts = (key: string) =>
      q(`gardening-cadence-chore-${key}`)!
        .querySelector('.cp-chore-head fleet-kit-dot-join')!
        .textContent!.replace(/[\s\u2060]+/g, ' ')
        .split('·')
        .map((part) => part.trim());
    expect(parts('nightly')).toEqual(['nightly', compactRef('chr_1'), 'all scopes', 'full', 'promoting']);
    expect(parts('odd')).toEqual(['odd', compactRef('chr_2'), 'nightly', 'sampled', 'promoting']);
    expect(q('gardening-cadence-chore-nightly')!.querySelectorAll('a[href="/gardening/routines/nightly"]')).toHaveLength(1);

    const linked = { ...VM, chores: [{ ...VM.chores[1], routine: 'docs' }] };
    const again = await remount(linked);
    expect(again.q('gardening-cadence-chore-odd')!.querySelector('a[href="/gardening/routines/docs"]')?.textContent).toBe('docs');
  });

  it('links the key to the routine when the chore is keyed by its routine slug', async () => {
    const { q } = await mount();
    const link = q('gardening-cadence-chore-nightly')!.querySelector('.cp-chore-head a[href="/gardening/routines/nightly"]');
    expect(link?.textContent?.trim()).toBe('nightly');
    expect(link?.querySelector('code')).not.toBeNull();
    expect(link?.hasAttribute('fleetKitLink')).toBe(true);
  });

  it('splits the chores into their own counted panel', async () => {
    const { q } = await mount();
    expect(q('gardening-cadence-chores-count')?.textContent?.trim()).toBe('2');
    expect(q('gardening-cadence-panel-box')!.contains(q('gardening-cadence-panel-chores'))).toBe(false);
  });

  it('says so when no moment is scheduled', async () => {
    const { q } = await mount({ vm: { ...VM, nextMoment: null } });
    expect(q('gardening-cadence-panel-no-moments')).not.toBeNull();
  });

  it('lists what needs attention', async () => {
    const { q } = await mount();
    expect(q('gardening-cadence-panel-attention')?.textContent?.replace(/\s+/g, ' ')).toContain('nightly over gone : the scope does not exist');
  });

  it("tables each chore's errands: scope, state, last run linked to its run, and when it is due", async () => {
    const { q, el } = await mount();

    const table = q('gardening-cadence-errands-nightly')!;
    expect(table.querySelectorAll('tbody tr')).toHaveLength(2);
    const done = q('gardening-cadence-errand-nightly-blizzard')!;
    expect(done.textContent).toContain('waiting');
    const run = done.querySelector<HTMLAnchorElement>('[data-testid="gardening-cadence-errand-run"]')!;
    expect(run.getAttribute('href')).toBe('/gardening/runs/ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9');
    expect(done.querySelector('[data-testid="gardening-cadence-errand-due"]')).not.toBeNull();
    const stopped = q('gardening-cadence-errand-nightly-gone')!;
    expect(stopped.textContent).toContain('stopped');
    expect(stopped.textContent).toContain('the scope does not exist');
    expect(stopped.textContent).toContain('never');
    expect(q('gardening-cadence-errand-odd-web')?.textContent).toContain('due');
    expect(q('gardening-cadence-chore-odd')?.textContent).toContain('sampled');
    expect(el.querySelector('[data-testid="gardening-cadence-errands-odd"]')?.textContent).toContain('web');
  });

  it.each(['loading', 'error', 'empty'] as const)('shows errands %s inline without hiding controls', async (state) => {
    const vm = { ...VM, chores: VM.chores.map((chore) => ({ ...chore, errandsState: state })) };
    const { q } = await mount({ vm });
    expect(q(`gardening-cadence-errands-${state}-nightly`)).not.toBeNull();
    expect(q('gardening-cadence-errands-nightly')).toBeNull();
    expect(q('gardening-cadence-panel-edit')).not.toBeNull();
    expect(q('gardening-cadence-chore-edit-nightly')).not.toBeNull();
  });

  it('offers no way to add a chore', async () => {
    const { q } = await mount();
    expect(q('gardening-cadence-chore-add')).toBeNull();
    expect(q('gardening-chore-add')).toBeNull();
  });

  it('withholds every control from an identity that may not edit', async () => {
    const { q } = await mount({ canEdit: false });
    expect(q('gardening-cadence-panel-edit')).toBeNull();
    expect(q('gardening-cadence-panel-retire')).toBeNull();
    expect(q('gardening-cadence-chore-edit-nightly')).toBeNull();
    expect(q('gardening-cadence-chore-remove-nightly')).toBeNull();
  });

  it('confirms a retire before emitting it, and offers Re-enable on a retired cadence', async () => {
    const { fixture, click, q } = await mount();
    let retired = 0;
    fixture.componentInstance.retire.subscribe(() => retired++);

    await click('gardening-cadence-panel-retire');
    expect(retired).toBe(0);
    await click('confirm-dialog-confirm');
    expect(retired).toBe(1);

    fixture.componentRef.setInput('vm', { ...VM, retired: true, renderedRetired: true });
    await fixture.whenStable();
    expect(q('gardening-cadence-panel-enable')).not.toBeNull();
    expect(q('gardening-cadence-panel-state')?.textContent).toContain('retired');
  });

  it('asks its container to remove a chore, and renders the confirm exactly while it holds `removing`', async () => {
    const { fixture, click, q } = await mount();
    const events: string[] = [];
    fixture.componentInstance.startRemoveChore.subscribe((key) => events.push(`start:${key}`));
    fixture.componentInstance.confirmRemoveChore.subscribe(() => events.push('confirm'));
    fixture.componentInstance.cancelRemoveChore.subscribe(() => events.push('cancel'));

    await click('gardening-cadence-chore-remove-odd');
    expect(events).toEqual(['start:odd']);
    expect(q('confirm-dialog')).toBeNull();

    fixture.componentRef.setInput('removing', 'odd');
    await fixture.whenStable();
    expect(q('confirm-dialog')).not.toBeNull();
    await click('confirm-dialog-confirm');
    expect(events).toEqual(['start:odd', 'confirm']);
  });

  it('asks its container to start a chore edit, and renders the chore form in a dialog exactly while handed one', async () => {
    const { fixture, click, q } = await mount();
    const events: string[] = [];
    fixture.componentInstance.startEditChore.subscribe((key) => events.push(`edit:${key}`));
    fixture.componentInstance.saveChore.subscribe(() => events.push('save'));
    fixture.componentInstance.cancelChore.subscribe(() => events.push('cancel'));

    await click('gardening-cadence-chore-edit-odd');
    expect(events).toEqual(['edit:odd']);
    expect(q('gardening-chore-edit-dialog-odd')).toBeNull();

    const editTree = TestBed.runInInjectionContext(() =>
      form(signal<ChoreDraft>(toChoreDraft(CADENCE.chores[1])), choreEditRules),
    );
    fixture.componentRef.setInput('choreForm', { key: 'odd', form: editTree, scopeOptions: ['web', 'hub'], scopesState: 'ready' });
    await fixture.whenStable();
    const dialog = q('gardening-chore-edit-dialog-odd')!;
    expect(dialog.getAttribute('role')).toBe('dialog');
    expect(dialog.querySelector('[data-testid="gardening-chore-edit-odd"]')).not.toBeNull();
    expect(q('gardening-chore-edit-odd-key')).toBeNull();
    expect(q('gardening-chore-edit-odd-scope-hub')).not.toBeNull();
    expect((q('gardening-cadence-chore-edit-odd') as HTMLButtonElement).disabled).toBe(true);
    expect(q('gardening-chore-edit-odd')!.textContent).toContain('sampled');

    fixture.componentRef.setInput('vm', { ...VM, revision: VM.revision + 1 });
    await fixture.whenStable();
    expect(q('gardening-chore-edit-odd')).not.toBeNull();

    await click('gardening-chore-edit-odd-save');
    expect(events.at(-1)).toBe('save');
    await click('gardening-chore-edit-odd-cancel');
    expect(events.at(-1)).toBe('cancel');
  });

  it('asks its container to start an edit, and renders the edit form exactly while handed a field tree', async () => {
    const { fixture, click, q } = await mount();
    let started = 0;
    fixture.componentInstance.startEdit.subscribe(() => started++);

    await click('gardening-cadence-panel-edit');
    expect(started).toBe(1);
    expect(q('gardening-cadence-edit')).toBeNull();

    const tree = TestBed.runInInjectionContext(() => form(signal<CadenceDraft>(toDraft(CADENCE)), cadenceEditRules));
    fixture.componentRef.setInput('editForm', tree);
    await fixture.whenStable();
    expect(q('gardening-cadence-edit-dialog')?.getAttribute('role')).toBe('dialog');
    expect((q('gardening-cadence-edit-cron') as HTMLInputElement).value).toBe('0 20 * * *');
    expect((q('gardening-cadence-panel-edit') as HTMLButtonElement).disabled).toBe(true);

    fixture.componentRef.setInput('vm', { ...VM, revision: VM.revision + 1 });
    await fixture.whenStable();
    expect(q('gardening-cadence-edit')).not.toBeNull();
  });

  it('disables every remove while an edit is in flight', async () => {
    const { q } = await mount({ editPending: true });
    expect((q('gardening-cadence-chore-remove-nightly') as HTMLButtonElement).disabled).toBe(true);
  });
});

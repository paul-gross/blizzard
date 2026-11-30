import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { form, submit, validate } from '@angular/forms/signals';

import { blankRecordDraft, type RecordDraft, recordFields } from './host-records.domain';
import { HostRecordFormDialog } from './host-record-form-dialog';

describe('HostRecordFormDialog', () => {
  afterEach(() => (document.body.innerHTML = ''));

  async function render(options: { rootError?: boolean } = {}) {
    await TestBed.configureTestingModule({ imports: [HostRecordFormDialog], providers: [provideZonelessChangeDetection()] }).compileComponents();
    const fixture = TestBed.createComponent(HostRecordFormDialog);
    const tree = TestBed.runInInjectionContext(() =>
      form(signal<RecordDraft>(blankRecordDraft()), (p) => {
        validate(p, () => (options.rootError ? { kind: 'root', message: 'Root rule failed' } : null));
      }),
    );
    fixture.componentRef.setInput('form', tree);
    fixture.componentRef.setInput('heading', 'Create workspace');
    fixture.componentRef.setInput('fields', recordFields('workspace', 'create'));
    const emitted = { save: 0, closed: 0 };
    fixture.componentInstance.save.subscribe(() => (emitted.save += 1));
    fixture.componentInstance.closed.subscribe(() => (emitted.closed += 1));
    document.body.appendChild(fixture.nativeElement);
    await fixture.whenStable();
    const button = (verb: string) => document.querySelector<HTMLButtonElement>(`[data-testid="record-form-${verb}"]`)!;
    const line = () => document.querySelector('[data-testid="record-form-line"]');
    return { fixture, tree, emitted, button, line };
  }

  it('emits save from a Save labelled "Save" and closed from Cancel', async () => {
    const { emitted, button } = await render();

    expect(button('save').textContent?.trim()).toBe('Save');
    expect(button('save').disabled).toBe(false);
    button('save').click();
    expect(emitted).toEqual({ save: 1, closed: 0 });
    button('cancel').click();
    expect(emitted).toEqual({ save: 1, closed: 1 });
  });

  it('holds Save, Cancel and every dismissal off while a save is in flight', async () => {
    const { fixture, tree, emitted, button } = await render();

    void submit(tree, () => new Promise<undefined>(() => undefined));
    fixture.detectChanges();

    expect(button('save').disabled).toBe(true);
    expect(button('cancel').disabled).toBe(true);
    document.querySelector<HTMLElement>('.scrim')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    expect(emitted).toEqual({ save: 0, closed: 0 });
  });

  it('keeps a root error off the form line until the form is touched', async () => {
    const { fixture, tree, line } = await render({ rootError: true });

    expect(line()).toBeNull();
    tree().markAsTouched();
    await fixture.whenStable();
    expect(line()?.textContent).toContain('Root rule failed');
  });

  it("shows a submit's refusal on the form line", async () => {
    const { fixture, tree, line } = await render();

    expect(line()).toBeNull();
    await submit(tree, async () => [{ kind: 'hub', fieldTree: tree, message: 'the record moved' }]);
    await fixture.whenStable();

    expect(line()?.textContent).toContain('the record moved');
  });
});

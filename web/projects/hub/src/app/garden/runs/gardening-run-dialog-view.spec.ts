import { provideZonelessChangeDetection, signal } from '@angular/core';
import { form, submit, validate } from '@angular/forms/signals';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { gardenScope } from '../core/scope.builders';
import { EMPTY_RUN_DRAFT, type RunDraft } from '../core/run.domain';
import { runRules } from './run.form';
import { GardeningRunDialogView } from './gardening-run-dialog-view';

/** The field tree the container hands the view, over `draft`. */
function runForm(draft: Partial<RunDraft> = {}) {
  return TestBed.runInInjectionContext(() =>
    form(signal<RunDraft>({ ...EMPTY_RUN_DRAFT, scope: 'web', ...draft }), runRules(() => new Set(['web']), () => new Set())),
  );
}

describe('GardeningRunDialogView read states', () => {
  it('blocks submission if a ready read becomes loading, error, or empty', async () => {
    await TestBed.configureTestingModule({ imports: [GardeningRunDialogView], providers: [provideZonelessChangeDetection(), provideRouter([])] }).compileComponents();
    const fixture = TestBed.createComponent(GardeningRunDialogView);
    fixture.componentRef.setInput('routineName', 'nightly');
    fixture.componentRef.setInput('scopes', [gardenScope({ slug: 'web' })]);
    fixture.componentRef.setInput('sweptSlugs', new Set());
    fixture.componentRef.setInput('form', runForm());
    fixture.componentRef.setInput('state', 'ready');
    await fixture.whenStable();
    let submissions = 0;
    fixture.componentInstance.save.subscribe(() => (submissions += 1));
    const button = (fixture.nativeElement as HTMLElement).querySelector<HTMLButtonElement>('[data-testid="run-dialog-save"]')!;
    expect(button.disabled).toBe(false);
    for (const state of ['loading', 'error', 'empty']) {
      fixture.componentRef.setInput('state', state);
      await fixture.whenStable();
      expect(button.disabled).toBe(true);
      button.click();
    }
    expect(submissions).toBe(0);
    fixture.componentRef.setInput('state', 'ready');
    await fixture.whenStable();
    button.click();
    expect(submissions).toBe(1);
  });
});

describe('GardeningRunDialogView form chrome', () => {
  afterEach(() => (document.body.innerHTML = ''));

  async function render(inputs: Record<string, unknown> = {}, rootError = false) {
    await TestBed.configureTestingModule({ imports: [GardeningRunDialogView], providers: [provideZonelessChangeDetection(), provideRouter([])] }).compileComponents();
    const fixture = TestBed.createComponent(GardeningRunDialogView);
    const tree = TestBed.runInInjectionContext(() =>
      form(signal<RunDraft>({ ...EMPTY_RUN_DRAFT, scope: 'web' }), (p) => {
        validate(p, () => (rootError ? { kind: 'root', message: 'Root rule failed' } : null));
      }),
    );
    const all = { routineName: 'nightly', scopes: [gardenScope({ slug: 'web' })], sweptSlugs: new Set(), form: tree, state: 'ready', ...inputs };
    for (const [key, value] of Object.entries(all)) fixture.componentRef.setInput(key, value);
    const emitted = { save: 0, closed: 0 };
    fixture.componentInstance.save.subscribe(() => (emitted.save += 1));
    fixture.componentInstance.closed.subscribe(() => (emitted.closed += 1));
    document.body.appendChild(fixture.nativeElement);
    await fixture.whenStable();
    const q = (testid: string) => document.querySelector<HTMLElement>(`[data-testid="${testid}"]`);
    const button = (testid: string) => q(testid) as HTMLButtonElement;
    return { fixture, tree, emitted, q, button };
  }

  it('emits save from a Save labelled "Run" and closed from Cancel', async () => {
    const { emitted, button } = await render();

    expect(button('run-dialog-save').textContent?.trim()).toBe('Run');
    button('run-dialog-save').click();
    expect(emitted).toEqual({ save: 1, closed: 0 });
    button('run-dialog-cancel').click();
    expect(emitted).toEqual({ save: 1, closed: 1 });
  });

  it('holds Run and Cancel off while the run is submitting', async () => {
    const { fixture, tree, button } = await render({ submitting: true });

    expect(button('run-dialog-save').disabled).toBe(true);
    void submit(tree, () => new Promise<undefined>(() => undefined));
    fixture.detectChanges();
    expect(button('run-dialog-cancel').disabled).toBe(true);
  });

  it('keeps a root error off the form line until the form is touched', async () => {
    const { fixture, tree, q } = await render({}, true);

    expect(q('run-dialog-line')).toBeNull();
    tree().markAsTouched();
    await fixture.whenStable();
    expect(q('run-dialog-line')?.textContent).toContain('Root rule failed');
  });

  it("shows a submit's refusal on the form line", async () => {
    const { fixture, tree, q } = await render();

    expect(q('run-dialog-line')).toBeNull();
    await submit(tree, async () => [{ kind: 'hub', fieldTree: tree, message: 'the scope is retired' }]);
    await fixture.whenStable();

    expect(q('run-dialog-line')?.textContent).toContain('the scope is retired');
  });

  it('shows a confirmed run with Done and no form, and Done closes it even while submitting', async () => {
    const { emitted, q, button } = await render({ confirmedRun: { chunkId: 'ch_new', downgraded: false }, submitting: true });

    expect(document.querySelector('fleet-kit-form')).toBeNull();
    expect(q('run-dialog-cancel')).toBeNull();
    button('run-dialog-done').click();
    expect(emitted).toEqual({ save: 0, closed: 1 });
  });
});

import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { form, submit, validate } from '@angular/forms/signals';
import { ProjectBranchDialog } from './project-branch-dialog';

describe('ProjectBranchDialog', () => {
  afterEach(() => (document.body.innerHTML = ''));

  async function render(options: { override?: string | null; rootError?: boolean } = {}) {
    await TestBed.configureTestingModule({ imports: [ProjectBranchDialog], providers: [provideZonelessChangeDetection()] }).compileComponents();
    const fixture = TestBed.createComponent(ProjectBranchDialog);
    const override = options.override === undefined ? 'main' : options.override;
    const tree = TestBed.runInInjectionContext(() =>
      form(signal({ branch: override ?? '' }), (p) => {
        validate(p, () => (options.rootError ? { kind: 'root', message: 'Root rule failed' } : null));
      }),
    );
    for (const [key, value] of Object.entries({ heading: 'Branch', branch: { override, inherits: 'trunk' }, form: tree, branchField: tree.branch, testidPrefix: 'branch' })) fixture.componentRef.setInput(key, value);
    const emitted = { submitted: 0, inherit: 0, closed: 0 };
    fixture.componentInstance.submitted.subscribe(() => (emitted.submitted += 1));
    fixture.componentInstance.inherit.subscribe(() => (emitted.inherit += 1));
    fixture.componentInstance.closed.subscribe(() => (emitted.closed += 1));
    document.body.appendChild(fixture.nativeElement);
    await fixture.whenStable();
    const q = (id: string) => document.querySelector<HTMLElement>(`[data-testid="branch-${id}"]`);
    const button = (verb: string) => q(verb) as HTMLButtonElement;
    const type = async (value: string) => {
      const input = q('input') as HTMLInputElement;
      input.value = value;
      input.dispatchEvent(new Event('input'));
      await fixture.whenStable();
    };
    /** The test ids of the form's action row, in order. */
    const row = () => [...document.querySelectorAll('fleet-kit-form .actions button')].map((b) => b.getAttribute('data-testid'));
    return { fixture, tree, emitted, q, button, type, row };
  }

  it('keeps the draft in the supplied tree and emits distinct save, inherit and close actions', async () => {
    const { tree, emitted, button, type } = await render();

    expect(button('save').textContent?.trim()).toBe('Save');
    await type('release');
    expect(tree.branch().value()).toBe('release');
    button('save').click();
    expect(emitted).toEqual({ submitted: 1, inherit: 0, closed: 0 });
    button('inherit').click();
    expect(emitted).toEqual({ submitted: 1, inherit: 1, closed: 0 });
    button('cancel').click();
    expect(emitted).toEqual({ submitted: 1, inherit: 1, closed: 1 });
    expect(tree.branch().value()).toBe('release');
  });

  it('places Inherit in the dialog action row between Cancel and Save, the primary last', async () => {
    const { row } = await render();

    expect(row()).toEqual(['branch-cancel', 'branch-inherit', 'branch-save']);
  });

  it('offers no Inherit without an override', async () => {
    const { q, row } = await render({ override: null });

    expect(q('inherit')).toBeNull();
    expect(row()).toEqual(['branch-cancel', 'branch-save']);
  });

  it('holds Save off on a blank or unchanged branch', async () => {
    const { button, type } = await render();

    expect(button('save').disabled).toBe(true);
    await type('');
    expect(button('save').disabled).toBe(true);
    await type('release');
    expect(button('save').disabled).toBe(false);
  });

  it('holds Save, Inherit and Cancel off while submitting', async () => {
    const { fixture, tree, button, type } = await render();
    await type('release');

    void submit(tree, () => new Promise<undefined>(() => undefined));
    fixture.detectChanges();

    for (const verb of ['save', 'inherit', 'cancel']) expect(button(verb).disabled).toBe(true);
  });

  it('keeps a root error off the form line until the form is touched', async () => {
    const { fixture, tree, q } = await render({ rootError: true });

    expect(q('line')).toBeNull();
    tree().markAsTouched();
    await fixture.whenStable();
    expect(q('line')?.textContent).toContain('Root rule failed');
  });

  it("shows a submit's refusal on the form line", async () => {
    const { fixture, tree, q } = await render();

    expect(q('line')).toBeNull();
    await submit(tree, async () => [{ kind: 'hub', fieldTree: tree, message: 'the link moved' }]);
    await fixture.whenStable();

    expect(q('line')?.textContent).toContain('the link moved');
  });
});

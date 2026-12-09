import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { form, submit, validate } from '@angular/forms/signals';
import { ProjectLinkDialog } from './project-link-dialog';

describe('ProjectLinkDialog', () => {
  afterEach(() => (document.body.innerHTML = ''));

  async function render(options: { choice?: string; rootError?: boolean } = {}) {
    await TestBed.configureTestingModule({ imports: [ProjectLinkDialog], providers: [provideZonelessChangeDetection()] }).compileComponents();
    const fixture = TestBed.createComponent(ProjectLinkDialog);
    const tree = TestBed.runInInjectionContext(() =>
      form(signal({ choice: options.choice ?? 'one' }), (p) => {
        validate(p, () => (options.rootError ? { kind: 'root', message: 'Root rule failed' } : null));
      }),
    );
    for (const [key, value] of Object.entries({ heading: 'Link', fieldLabel: 'Repository', state: 'ready', choices: [{ value: 'one', label: 'One' }], note: 'Note', noneText: 'None', form: tree, choiceField: tree.choice, testidPrefix: 'link' })) fixture.componentRef.setInput(key, value);
    const emitted = { submitted: 0, closed: 0 };
    fixture.componentInstance.submitted.subscribe(() => (emitted.submitted += 1));
    fixture.componentInstance.closed.subscribe(() => (emitted.closed += 1));
    document.body.appendChild(fixture.nativeElement);
    await fixture.whenStable();
    const q = (id: string) => document.querySelector<HTMLElement>(`[data-testid="link-${id}"]`);
    const button = (verb: string) => q(verb) as HTMLButtonElement;
    return { fixture, tree, emitted, q, button };
  }

  it('emits submitted from a Save labelled "Link" and closed from Cancel', async () => {
    const { emitted, button } = await render();

    expect(button('save').textContent?.trim()).toBe('Link');
    button('save').click();
    expect(emitted).toEqual({ submitted: 1, closed: 0 });
    button('cancel').click();
    expect(emitted).toEqual({ submitted: 1, closed: 1 });
  });

  it('cannot submit with no choice picked', async () => {
    const { emitted, button } = await render({ choice: '' });

    expect(button('save').disabled).toBe(true);
    button('save').click();
    expect(emitted.submitted).toBe(0);
  });

  it('cannot submit with no choices, saying so and keeping Cancel', async () => {
    const { fixture, emitted, q, button } = await render();

    fixture.componentRef.setInput('state', 'empty');
    fixture.componentRef.setInput('choices', []);
    await fixture.whenStable();

    expect(q('none')?.textContent).toContain('None');
    expect(button('save').disabled).toBe(true);
    button('save').click();
    button('cancel').click();
    expect(emitted).toEqual({ submitted: 0, closed: 1 });
  });

  it.each(['loading', 'error'] as const)('says nothing is left to link only once its reads answer, holding Link off while %s', async (state) => {
    const { fixture, emitted, q, button } = await render();

    fixture.componentRef.setInput('state', state);
    await fixture.whenStable();

    expect(q('none')).toBeNull();
    expect(q(state)).not.toBeNull();
    expect(q('choice')).toBeNull();
    expect(button('save').disabled).toBe(true);
    button('save').click();
    expect(emitted.submitted).toBe(0);
  });

  it('holds Link and Cancel off while submitting', async () => {
    const { fixture, tree, button } = await render();

    void submit(tree, () => new Promise<undefined>(() => undefined));
    fixture.detectChanges();

    expect(button('save').disabled).toBe(true);
    expect(button('cancel').disabled).toBe(true);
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
    await submit(tree, async () => [{ kind: 'hub', fieldTree: tree, message: 'already linked' }]);
    await fixture.whenStable();

    expect(q('line')?.textContent).toContain('already linked');
  });
});

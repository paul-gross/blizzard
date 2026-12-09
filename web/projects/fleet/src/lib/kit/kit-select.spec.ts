import { Component, provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { form } from '@angular/forms/signals';

import type { KitChipOption } from './kit-chips';
import { KitField } from './kit-field';
import { KitSelect, type KitSelectOption } from './kit-select';

const OPTIONS: readonly KitChipOption[] = [
  { value: 'all', label: 'All routines', testid: 'opt-all' },
  { value: 'a', label: 'Alpha', testid: 'opt-a' },
  { value: 'b', label: 'Bravo', testid: 'opt-b' },
  { value: 'locked', label: 'Locked', testid: 'opt-locked', disabled: true },
];

@Component({
  selector: 'fleet-test-host',
  imports: [KitSelect],
  template: `
    <fleet-kit-select
      ariaLabel="Routine filter"
      [label]="label()"
      testid="the-select"
      [options]="options()"
      [value]="selected()"
      [disabled]="disabled()"
      (valueChange)="picks.push($event)"
    />
    <button type="button" data-testid="outside">outside</button>
  `,
})
class TestHost {
  options = signal<readonly KitSelectOption[]>(OPTIONS);
  selected = signal('a');
  label = signal<string | null>(null);
  disabled = signal(false);
  picks: string[] = [];
}

const inOverlay = (selector: string) => document.body.querySelector<HTMLElement>(selector);

const keydown = (target: Element | null, key: string, init: KeyboardEventInit = {}) =>
  target?.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...init }));

describe('KitSelect', () => {
  let fixture: ReturnType<typeof TestBed.createComponent<TestHost>>;
  let el: HTMLElement;

  const trigger = () => el.querySelector<HTMLElement>('[data-testid="the-select"]');
  const open = async () => {
    trigger()?.click();
    await fixture.whenStable();
  };

  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [TestHost],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    fixture = TestBed.createComponent(TestHost);
    await fixture.whenStable();
    el = fixture.nativeElement as HTMLElement;
  });

  afterEach(() => fixture.destroy());

  it('shows the selected option label on the trigger and no popup until opened', () => {
    expect(trigger()?.textContent).toContain('Alpha');
    expect(trigger()?.getAttribute('aria-haspopup')).toBe('listbox');
    expect(trigger()?.getAttribute('aria-expanded')).toBe('false');
    expect(inOverlay('[role="listbox"]')).toBeNull();
  });

  it('opens a listbox of every option, marking the current one aria-selected', async () => {
    await open();

    expect(trigger()?.getAttribute('aria-expanded')).toBe('true');
    const listbox = inOverlay('[role="listbox"]');
    expect(listbox?.getAttribute('aria-label')).toBe('Routine filter');
    expect(trigger()?.getAttribute('aria-controls')).toBe(listbox?.id);
    const options = [...document.body.querySelectorAll('[role="option"]')];
    expect(options.map((o) => o.textContent?.trim())).toEqual(['All routines', 'Alpha', 'Bravo', 'Locked']);
    expect(inOverlay('[data-testid="opt-a"]')?.getAttribute('aria-selected')).toBe('true');
    expect(inOverlay('[data-testid="opt-b"]')?.getAttribute('aria-selected')).toBe('false');
  });

  it('moves focus to the current option on open', async () => {
    await open();
    await fixture.whenStable();

    expect(document.activeElement).toBe(inOverlay('[data-testid="opt-a"]'));
  });

  it('emits the picked value, closes, and returns focus to the trigger', async () => {
    await open();

    inOverlay('[data-testid="opt-b"]')?.click();
    await fixture.whenStable();

    expect(fixture.componentInstance.picks).toEqual(['b']);
    expect(inOverlay('[role="listbox"]')).toBeNull();
    expect(document.activeElement).toBe(trigger());
  });

  it('closes on a re-pick of the current option without emitting, by pointer, Enter and Space', async () => {
    for (const pick of [
      () => inOverlay('[data-testid="opt-a"]')?.click(),
      () => keydown(inOverlay('[data-testid="opt-a"]'), 'Enter'),
      () => keydown(inOverlay('[data-testid="opt-a"]'), ' '),
    ]) {
      await open();
      await fixture.whenStable();
      pick();
      await fixture.whenStable();

      expect(inOverlay('[role="listbox"]')).toBeNull();
      expect(document.activeElement).toBe(trigger());
    }
    expect(fixture.componentInstance.picks).toEqual([]);
  });

  it('picks the option arrowed to on Space, returning focus to the trigger', async () => {
    await open();
    await fixture.whenStable();

    keydown(document.activeElement, 'ArrowDown');
    await fixture.whenStable();
    keydown(document.activeElement, ' ');
    await fixture.whenStable();

    expect(fixture.componentInstance.picks).toEqual(['b']);
    expect(inOverlay('[role="listbox"]')).toBeNull();
    expect(document.activeElement).toBe(trigger());
  });

  it('moves to an option by type-ahead, a space inside the search not picking, then picks it', async () => {
    fixture.componentInstance.options.set([
      { value: 'a', label: 'Alpha' },
      { value: 'n1', label: 'new one', testid: 'opt-n1' },
      { value: 'n2', label: 'new two', testid: 'opt-n2' },
    ]);
    await open();
    await fixture.whenStable();

    for (const key of 'new t') keydown(document.activeElement, key);
    await fixture.whenStable();
    expect(document.activeElement).toBe(inOverlay('[data-testid="opt-n2"]'));
    expect(fixture.componentInstance.picks).toEqual([]);

    keydown(document.activeElement, 'Enter');
    await fixture.whenStable();
    expect(fixture.componentInstance.picks).toEqual(['n2']);
  });

  it('keeps the bound value when the current option leaves the list while the popup is open', async () => {
    await open();
    await fixture.whenStable();

    fixture.componentInstance.options.set(OPTIONS.filter((o) => o.value !== 'a'));
    await fixture.whenStable();

    expect(fixture.componentInstance.picks).toEqual([]);
    expect(trigger()?.getAttribute('aria-label')).toBe('Routine filter: a');
  });

  it('moves between options with the arrow keys, then picks with Enter', async () => {
    await open();
    await fixture.whenStable();

    keydown(inOverlay('[role="listbox"]'), 'ArrowDown');
    await fixture.whenStable();
    expect(document.activeElement).toBe(inOverlay('[data-testid="opt-b"]'));

    keydown(document.activeElement, 'Enter');
    await fixture.whenStable();
    expect(fixture.componentInstance.picks).toEqual(['b']);
    expect(inOverlay('[role="listbox"]')).toBeNull();
    expect(document.activeElement).toBe(trigger());
  });

  it.each([false, true])('closes on Tab (shift: %s) without picking, leaving the browser its move from the trigger', async (shiftKey) => {
    await open();
    await fixture.whenStable();

    keydown(document.activeElement, 'ArrowDown');
    const allowed = keydown(document.activeElement, 'Tab', { shiftKey });

    expect(allowed).toBe(true);
    expect(inOverlay('[role="listbox"]')).toBeNull();
    expect(document.activeElement).toBe(trigger());
    expect(fixture.componentInstance.picks).toEqual([]);
  });

  it('skips unavailable options by keyboard and refuses pointer and synthetic picks', async () => {
    await open();
    await fixture.whenStable();
    const locked = inOverlay('[data-testid="opt-locked"]');
    expect(locked?.getAttribute('aria-disabled')).toBe('true');
    locked?.click();
    keydown(locked, 'Enter');
    await fixture.whenStable();
    expect(fixture.componentInstance.picks).toEqual([]);
    expect(trigger()?.getAttribute('aria-expanded')).toBe('true');

    keydown(inOverlay('[role="listbox"]'), 'ArrowDown');
    expect(document.activeElement).toBe(inOverlay('[data-testid="opt-b"]'));
    keydown(inOverlay('[role="listbox"]'), 'ArrowDown');
    expect(document.activeElement).not.toBe(locked);
  });

  it('disables the trigger and refuses to open', async () => {
    fixture.componentInstance.disabled.set(true);
    await fixture.whenStable();
    expect(trigger()?.hasAttribute('disabled')).toBe(true);
    trigger()?.click();
    await fixture.whenStable();
    expect(inOverlay('[role="listbox"]')).toBeNull();
  });

  it('closes on Escape without emitting, returning focus to the trigger', async () => {
    await open();

    keydown(inOverlay('[role="listbox"]'), 'Escape', { keyCode: 27 });
    await fixture.whenStable();

    expect(inOverlay('[role="listbox"]')).toBeNull();
    expect(fixture.componentInstance.picks).toEqual([]);
    expect(document.activeElement).toBe(trigger());
  });

  it('closes on a backdrop click without emitting', async () => {
    await open();

    document.body.querySelector<HTMLElement>('.cdk-overlay-backdrop')?.click();
    await fixture.whenStable();

    expect(inOverlay('[role="listbox"]')).toBeNull();
    expect(fixture.componentInstance.picks).toEqual([]);
    expect(document.activeElement).toBe(trigger());
  });

  it('closes on a second trigger click', async () => {
    await open();
    await open();

    expect(inOverlay('[role="listbox"]')).toBeNull();
  });

  it('renders the label as a trigger prefix and folds it into the accessible name', async () => {
    fixture.componentInstance.label.set('Routine');
    await fixture.whenStable();

    expect(trigger()?.textContent).toContain('Routine');
    expect(trigger()?.getAttribute('aria-label')).toBe('Routine: Alpha');
  });

  it('names the trigger by ariaLabel and the selection when no label is set', () => {
    expect(trigger()?.getAttribute('aria-label')).toBe('Routine filter: Alpha');
  });

  it('shows the raw value, and names it, when the value matches no option', async () => {
    fixture.componentInstance.selected.set('zz');
    await fixture.whenStable();

    expect(trigger()?.textContent).toContain('zz');
    expect(trigger()?.getAttribute('aria-label')).toBe('Routine filter: zz');
  });

  it('names the trigger by ariaLabel alone when nothing is selected', async () => {
    fixture.componentInstance.selected.set('');
    await fixture.whenStable();

    expect(trigger()?.getAttribute('aria-label')).toBe('Routine filter');
  });

  it('tracks a changed value in the trigger label', async () => {
    fixture.componentInstance.selected.set('b');
    await fixture.whenStable();

    expect(trigger()?.textContent).toContain('Bravo');
  });

  it('draws a labelled swatch in each coloured option and in the trigger once chosen', async () => {
    fixture.componentInstance.options.set([
      { value: 'a', label: 'Alpha', swatchColor: 'amber', swatchLabel: 'Project One' },
      { value: 'b', label: 'Bravo' },
    ]);
    fixture.componentInstance.selected.set('a');
    await fixture.whenStable();

    expect(trigger()?.querySelector('[aria-label="Project One"]')).not.toBeNull();
    await open();
    const options = [...document.body.querySelectorAll('[role="option"]')];
    expect(options[0].querySelector('[role="img"][aria-label="Project One"]')).not.toBeNull();
    expect(options[1].querySelector('fleet-kit-swatch')).toBeNull();

    fixture.componentInstance.selected.set('b');
    await fixture.whenStable();
    expect(trigger()?.querySelector('fleet-kit-swatch')).toBeNull();
  });

  it("names the chosen option's swatch in the trigger's accessible name, so same-label options of two projects differ", async () => {
    fixture.componentInstance.options.set([
      { value: 'a', label: 'nightly', swatchColor: 'amber', swatchLabel: 'Project One' },
      { value: 'b', label: 'nightly', swatchColor: 'blue', swatchLabel: 'Project Two' },
      { value: 'c', label: 'weekly' },
    ]);
    fixture.componentInstance.selected.set('a');
    await fixture.whenStable();
    expect(trigger()?.getAttribute('aria-label')).toBe('Routine filter: nightly (Project One)');

    fixture.componentInstance.selected.set('b');
    await fixture.whenStable();
    expect(trigger()?.getAttribute('aria-label')).toBe('Routine filter: nightly (Project Two)');

    fixture.componentInstance.selected.set('c');
    await fixture.whenStable();
    expect(trigger()?.getAttribute('aria-label')).toBe('Routine filter: weekly');
  });

  it('draws no swatch for swatch-less options', async () => {
    await open();
    expect(document.body.querySelector('fleet-kit-swatch')).toBeNull();
    expect(trigger()?.querySelector('fleet-kit-swatch')).toBeNull();
  });
});

@Component({
  selector: 'fleet-test-field-host',
  imports: [KitSelect, KitField],
  template: `<fleet-kit-field label="Urgency" [field]="f">
      <fleet-kit-select
        [ariaLabel]="ariaLabel()"
        testid="the-select"
        [options]="options"
        [value]="selected()"
        (touch)="touches = touches + 1"
      />
    </fleet-kit-field>
    <button type="button" data-testid="outside">outside</button>`,
})
class FieldHost {
  readonly f = form(signal(''));
  readonly ariaLabel = signal<string | null>(null);
  readonly selected = signal('a');
  readonly options = OPTIONS;
  touches = 0;
}

describe('KitSelect in a field, and focus', () => {
  let fixture: ReturnType<typeof TestBed.createComponent<FieldHost>>;
  let root: HTMLElement;

  const trigger = () => root.querySelector<HTMLButtonElement>('[data-testid="the-select"]')!;
  const outside = () => root.querySelector<HTMLButtonElement>('[data-testid="outside"]')!;
  /** The name an element's `aria-labelledby` spells, an id naming itself reading its own `aria-label`. */
  const named = (el: Element) =>
    el
      .getAttribute('aria-labelledby')
      ?.split(' ')
      .map((id) => (id === el.id ? el.getAttribute('aria-label') : document.getElementById(id)?.textContent?.trim()))
      .join(' ');
  const open = async () => {
    trigger().focus();
    trigger().click();
    await fixture.whenStable();
    await fixture.whenStable();
  };

  beforeEach(async () => {
    TestBed.configureTestingModule({ providers: [provideZonelessChangeDetection()] });
    fixture = TestBed.createComponent(FieldHost);
    root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
  });

  afterEach(() => {
    fixture.destroy();
    root.remove();
  });

  it('names the trigger by the field label and the selection, and the listbox by the label', async () => {
    expect(named(trigger())).toBe('Urgency Alpha');
    await open();
    expect(named(inOverlay('[role="listbox"]')!)).toBe('Urgency');
  });

  it('names the trigger by the field label alone with nothing selected', async () => {
    fixture.componentInstance.selected.set('');
    await fixture.whenStable();

    expect(named(trigger())).toBe('Urgency');
    expect(trigger().hasAttribute('aria-label')).toBe(false);
  });

  it('lets an explicit ariaLabel win over the field label', async () => {
    fixture.componentInstance.ariaLabel.set('Priority');
    await fixture.whenStable();

    expect(trigger().getAttribute('aria-label')).toBe('Priority: Alpha');
    expect(trigger().hasAttribute('aria-labelledby')).toBe(false);
    await open();
    expect(inOverlay('[role="listbox"]')?.getAttribute('aria-label')).toBe('Priority');
    expect(inOverlay('[role="listbox"]')?.hasAttribute('aria-labelledby')).toBe(false);
  });

  it('touches nothing while focus moves from trigger to popup and back, and once on leaving', async () => {
    await open();
    expect(document.activeElement).toBe(inOverlay('[role="option"][aria-selected="true"]'));
    keydown(inOverlay('[role="listbox"]'), 'Escape', { keyCode: 27 });
    await fixture.whenStable();
    expect(document.activeElement).toBe(trigger());
    expect(fixture.componentInstance.touches).toBe(0);

    outside().focus();
    expect(fixture.componentInstance.touches).toBe(1);
  });

  it('touches nothing on a focusout naming no next target while the popup is open, as a backdrop press makes', async () => {
    await open();

    (document.activeElement as HTMLElement).blur();

    expect(fixture.componentInstance.touches).toBe(0);
  });

  it('touches once when focus leaves from the popup', async () => {
    await open();
    outside().focus();

    expect(fixture.componentInstance.touches).toBe(1);
  });
});

it('names an unlabelled select outside a field by its selection alone', async () => {
  TestBed.configureTestingModule({ providers: [provideZonelessChangeDetection()] });
  const fixture = TestBed.createComponent(KitSelect);
  fixture.componentRef.setInput('options', OPTIONS);
  fixture.componentRef.setInput('value', 'a');
  await fixture.whenStable();
  const trigger = (fixture.nativeElement as HTMLElement).querySelector('button')!;

  expect(trigger.getAttribute('aria-label')).toBe('Alpha');
  fixture.componentRef.setInput('value', '');
  await fixture.whenStable();
  expect(trigger.hasAttribute('aria-label')).toBe(false);
});

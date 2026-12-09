import {
  Component,
  provideZonelessChangeDetection,
  signal,
} from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { form } from '@angular/forms/signals';

import { KitColorInput } from './kit-color-input';
import { KitField } from './kit-field';

@Component({
  selector: 'fleet-test-host',
  imports: [KitColorInput],
  template: `<fleet-kit-color-input
    [value]="value()"
    [disabled]="disabled()"
    (valueChange)="committed.push($event)"
    (invalidChange)="invalid.push($event)"
  />`,
})
class TestHost {
  readonly value = signal('#14b8a6');
  readonly disabled = signal(false);
  readonly committed: string[] = [];
  readonly invalid: boolean[] = [];
}

function render() {
  TestBed.configureTestingModule({
    providers: [provideZonelessChangeDetection()],
  });
  const fixture = TestBed.createComponent(TestHost);
  fixture.detectChanges();
  const root: HTMLElement = fixture.nativeElement;
  return {
    fixture,
    host: fixture.componentInstance,
    text: root.querySelector<HTMLInputElement>('.text')!,
    picker: root.querySelector<HTMLInputElement>('.picker')!,
  };
}

function type(field: HTMLInputElement, value: string): void {
  field.value = value;
  field.dispatchEvent(new Event(field.type === 'color' ? 'change' : 'input'));
}

describe('KitColorInput', () => {
  it('keeps its own fixed names outside a field', () => {
    const { text, picker } = render();
    expect(text.getAttribute('aria-label')).toBe('Custom color, as #rrggbb');
    expect(picker.getAttribute('aria-label')).toBe('Pick a custom color');
    expect(text.hasAttribute('aria-labelledby')).toBe(false);
    expect(picker.hasAttribute('aria-labelledby')).toBe(false);
  });

  it('shows the committed color in both controls', () => {
    const { text, picker } = render();
    expect(text.value).toBe('#14b8a6');
    expect(picker.value).toBe('#14b8a6');
  });

  it('commits one lowercase #rrggbb when a well-formed hex is typed', () => {
    const { fixture, host, text, picker } = render();
    type(text, '#FF8800');
    fixture.detectChanges();
    expect(host.committed).toEqual(['#ff8800']);
    expect(picker.value).toBe('#ff8800');
  });

  it('commits what the native picker chooses, and shows it in the text field', () => {
    const { fixture, host, text, picker } = render();
    type(picker, '#123456');
    fixture.detectChanges();
    expect(host.committed).toEqual(['#123456']);
    expect(text.value).toBe('#123456');
  });

  it('commits nothing for a malformed field and marks it invalid until it is fixed', () => {
    const { fixture, host, text, picker } = render();
    for (const bad of ['#abc', '#12345g', '14b8a6', '#14b8a6ff']) {
      type(text, bad);
    }
    fixture.detectChanges();
    expect(host.committed).toEqual([]);
    expect(text.getAttribute('aria-invalid')).toBe('true');
    expect(picker.value).toBe('#000000');

    type(text, '#abcdef');
    fixture.detectChanges();
    expect(host.committed).toEqual(['#abcdef']);
    expect(text.getAttribute('aria-invalid')).toBeNull();
  });

  it('reports uncommitted malformed and cleared input until a valid color is chosen', () => {
    const { fixture, host, text, picker } = render();
    type(text, 'bad'); fixture.detectChanges();
    expect(host.invalid.at(-1)).toBe(true);
    type(text, ''); fixture.detectChanges();
    expect(host.invalid.at(-1)).toBe(true);
    expect(text.getAttribute('aria-invalid')).toBe('true');
    type(picker, '#abcdef'); fixture.detectChanges();
    expect(host.invalid.at(-1)).toBe(false);
    expect(text.getAttribute('aria-invalid')).toBeNull();
  });

  it('follows a new committed value from the caller', () => {
    const { fixture, host, text, picker } = render();
    host.value.set('#ff8800');
    fixture.detectChanges();
    expect(text.value).toBe('#ff8800');
    expect(picker.value).toBe('#ff8800');
  });

  it('seeds an empty field, valid, from a value that is not a hex', () => {
    const { fixture, host, text } = render();
    host.value.set('teal');
    fixture.detectChanges();
    expect(text.value).toBe('');
    expect(text.getAttribute('aria-invalid')).toBeNull();
  });

  it('disables both controls while disabled', () => {
    const { fixture, host, text, picker } = render();
    expect(text.disabled).toBe(false);
    host.disabled.set(true);
    fixture.detectChanges();
    expect(text.disabled).toBe(true);
    expect(picker.disabled).toBe(true);
  });
});

@Component({
  selector: 'fleet-test-field-host',
  imports: [KitColorInput, KitField],
  template: `<fleet-kit-field label="Brand colour" [field]="f">
      <fleet-kit-color-input [ariaLabel]="ariaLabel()" (touch)="touches = touches + 1" />
    </fleet-kit-field>
    <button type="button">outside</button>`,
})
class FieldHost {
  readonly f = form(signal(''));
  readonly ariaLabel = signal<string | null>(null);
  touches = 0;
}

describe('KitColorInput in a field, and focus', () => {
  async function mount() {
    TestBed.configureTestingModule({ providers: [provideZonelessChangeDetection()] });
    const fixture = TestBed.createComponent(FieldHost);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    return {
      fixture,
      text: root.querySelector<HTMLInputElement>('.text')!,
      picker: root.querySelector<HTMLInputElement>('.picker')!,
      outside: root.querySelector<HTMLButtonElement>('button')!,
    };
  }
  const named = (el: Element) =>
    el
      .getAttribute('aria-labelledby')
      ?.split(' ')
      .map((id) => (id === el.id ? el.getAttribute('aria-label') : document.getElementById(id)?.textContent?.trim()))
      .join(' ');

  afterEach(() => (document.body.innerHTML = ''));

  it('names the hex field by the field label, and the picker by the label and itself', async () => {
    const { text, picker } = await mount();

    expect(named(text)).toBe('Brand colour');
    expect(text.hasAttribute('aria-label')).toBe(false);
    expect(named(picker)).toBe('Brand colour Pick a custom color');
  });

  it('lets an explicit ariaLabel win over the field label', async () => {
    const { fixture, text } = await mount();
    fixture.componentInstance.ariaLabel.set('Accent, as #rrggbb');
    await fixture.whenStable();

    expect(text.getAttribute('aria-label')).toBe('Accent, as #rrggbb');
    expect(text.hasAttribute('aria-labelledby')).toBe(false);
  });

  it('touches nothing while focus moves between its inputs, and once when it leaves', async () => {
    const { fixture, text, picker, outside } = await mount();

    picker.focus();
    text.focus();
    picker.focus();
    expect(fixture.componentInstance.touches).toBe(0);
    outside.focus();
    expect(fixture.componentInstance.touches).toBe(1);
  });
});

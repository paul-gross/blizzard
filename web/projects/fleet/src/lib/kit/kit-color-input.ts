import {
  ChangeDetectionStrategy,
  Component,
  computed,
  ElementRef,
  inject,
  input,
  linkedSignal,
  model,
  output,
  signal,
  viewChild,
} from '@angular/core';
import type { FormValueControl } from '@angular/forms/signals';

import { focusLeft } from './focus-leave';
import { KIT_FIELD_LABEL } from './kit-field-label';
import { isHexColor } from './kit-swatch-color';

/**
 * A color chosen as a `#rrggbb` — a hex text field beside the browser's native color picker, kept in step. The picker
 * commits when it is dismissed, not on every drag step, so a drag is one commit. It emits only a well-formed lowercase
 * `#rrggbb`: a half-typed or malformed field commits nothing and is marked invalid until it is fixed. Presentational and
 * controlled, like the other kit inputs: the caller owns the committed `value` and passes it back in, and the control
 * knows nothing of which colors the backend accepts.
 *
 * Inside a `fleet-kit-field` the field label names the hex field, and names the picker together with the picker's own
 * text, so the two stay distinct. An explicit `ariaLabel` wins for the hex field.
 */
@Component({
  selector: 'fleet-kit-color-input',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { '(focusout)': 'onFocusOut($event)' },
  templateUrl: './kit-color-input.html',
  styleUrl: './kit-color-input.css',
})
export class KitColorInput implements FormValueControl<string> {
  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  protected readonly fieldLabel = inject(KIT_FIELD_LABEL, { optional: true });
  protected readonly pickerId = `fleet-kit-color-input-${nextId++}`;

  /** The committed color, `#rrggbb`; a value that is not one seeds an empty field. */
  readonly value = model('');

  /** `aria-label` of the hex text field; without it, the surrounding field's label names it. */
  readonly ariaLabel = input<string | null>(null);

  readonly testid = input<string | null>(null);

  /** Locks both controls, e.g. while the caller is saving the color. */
  readonly disabled = input(false);

  /** Emits when focus leaves both inputs, so a bound field becomes touched. */
  readonly touch = output<void>();

  /** Whether typed text has not committed a valid color. */
  readonly invalidChange = output<boolean>();
  private readonly typed = signal(false);

  private readonly text = viewChild<ElementRef<HTMLInputElement>>('text');

  /** Focuses the hex text field. */
  focus(options?: FocusOptions): void {
    this.text()?.nativeElement.focus(options);
  }

  protected onFocusOut(event: FocusEvent): void {
    if (focusLeft(event, this.host.nativeElement)) this.touch.emit();
  }

  /** What the text field shows: the caller's `value` until the user types over it. */
  protected readonly draft = linkedSignal(() =>
    isHexColor(this.value()) ? this.value().toLowerCase() : '',
  );

  protected readonly malformed = computed(
    () => this.typed() && !isHexColor(this.draft()),
  );

  /** The native picker needs a valid value of its own; it rests on black until a color is chosen. */
  protected readonly pickerValue = computed(() =>
    isHexColor(this.draft()) ? this.draft().toLowerCase() : '#000000',
  );

  protected onText(event: Event): void {
    const text = (event.target as HTMLInputElement).value.trim();
    this.typed.set(true);
    this.draft.set(text);
    this.invalidChange.emit(!isHexColor(text));
    this.commit(text);
  }

  protected onPick(event: Event): void {
    const picked = (event.target as HTMLInputElement).value;
    this.typed.set(false);
    this.draft.set(picked);
    this.invalidChange.emit(false);
    this.commit(picked);
  }

  private commit(text: string): void {
    if (isHexColor(text)) {
      this.value.set(text.toLowerCase());
    }
  }
}

let nextId = 0;

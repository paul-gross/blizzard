import { ChangeDetectionStrategy, Component, input } from '@angular/core';

/**
 * The action button — a small bordered button, or a bare hit target. Wraps a real native `<button>` so type/disabled/keyboard
 * semantics stay native; the click event passes through by bubbling — a
 * caller binds `(click)` on `<fleet-kit-button>` directly, no `@Output`
 * needed. `:host { display: contents }` keeps the wrapper out of layout, so a
 * caller's flex/grid rules see the button itself.
 */
@Component({
  selector: 'fleet-kit-button',
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './kit-button.html',
  styleUrl: './kit-button.css',
})
export class KitButton {
  /** `bare` strips the chrome to a full-width hit target with an inset focus ring, for a button wrapped around content
   * that draws its own look. */
  readonly variant = input<'default' | 'primary' | 'danger' | 'bare'>('default');
  /** `default` is the board's standard action size; `compact` is the hairline chrome
   * for dense rows; `cta` is the larger, more emphatic call-to-action treatment;
   * `icon` is a fixed 30px square for a lone glyph. */
  readonly size = input<'default' | 'compact' | 'cta' | 'icon'>('default');
  /** The native `type`; `submit` makes it a form's submit button. */
  readonly type = input<'button' | 'submit'>('button');
  readonly disabled = input(false);
  readonly ariaLabel = input<string | null>(null);
  readonly title = input<string | null>(null);
  readonly testid = input<string | null>(null);
}

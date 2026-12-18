import {
  afterEveryRender,
  ChangeDetectionStrategy,
  Component,
  DOCUMENT,
  effect,
  type ElementRef,
  inject,
  input,
  output,
  viewChild,
} from '@angular/core';
import { CdkTrapFocus } from '@angular/cdk/a11y';

import { KIT_DIALOG_HOST } from './kit-dialog-host';

/**
 * The modal shell — the chrome a dialog needs and no dialog under
 * `fleet/lib/kit/` had before this one: a viewport-covering scrim, a centred, framed
 * panel with header/body/footer slots, `role="dialog"`/`aria-modal`, Escape
 * dismissal, and focus containment. Presentational only, no client or query
 * dependency (`bzh:frontend-kit-floor`, `bzh:frontend-kit`): it renders exactly what
 * it is handed and reports Escape through one `closed` output, never deciding for
 * itself whether closing is allowed. A click on the scrim does nothing, so a stray
 * click never discards unsaved input; the consumer's own Cancel/close buttons are
 * the other way out.
 *
 * Focus containment is `@angular/cdk/a11y`'s `CdkTrapFocus` (already a workspace
 * dependency via `@angular/cdk/menu`) — it cycles Tab within the panel and,
 * with `cdkTrapFocusAutoCapture`, moves focus into the panel the instant it opens; both
 * are directives, not a service, so they cost this component no query/client
 * dependency of their own.
 *
 * Escape is bound on the scrim rather than the panel: a `keydown` fired on any element
 * the focus trap has captured still bubbles up through the panel to the scrim that
 * contains it, so one listener catches it regardless of which control inside currently
 * holds focus.
 *
 * A consumer that disables the focused control while it saves leaves focus on `<body>`, out of the scrim's reach. The
 * open dialog then takes focus back onto its panel, so Escape works again. Only focus that was last in this panel and
 * now rests on `<body>` moves: a field focused for its error, a popup, or any other deliberate target keeps it.
 *
 * `open` gates rendering outright (`@if`) rather than a `hidden`/`display:none` toggle,
 * so a closed dialog contributes no element — and no trapped focus — to the page at
 * all, and every open re-mounts a fresh focus-trap capture.
 *
 * The panel's header/body/footer rows are named `.p-hdr`/`.p-body`/`.p-ftr`
 * — {@link KitPanel}'s own slot-naming convention, not a second
 * scheme invented alongside it, even though this dialog does not compose
 * `<fleet-kit-panel>` directly: `KitPanel` models one header over one
 * continuously-scrolling body, and this dialog needs a third, always-visible,
 * non-scrolling region for its footer actions that model has no slot for. The frame
 * (gradient background, border — `kit-dialog.css`'s `.panel`) still mirrors
 * `KitPanel`'s `:host` rule byte-for-byte, but through the same `--kit-panel-bg`
 * override custom property `KitPanel` exposes rather than an independent hardcoded
 * default, so retuning that token retunes both chrome families together.
 */
@Component({
  selector: 'fleet-kit-dialog',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [CdkTrapFocus],
  providers: [{ provide: KIT_DIALOG_HOST, useValue: true }],
  templateUrl: './kit-dialog.html',
  styleUrl: './kit-dialog.css',
})
export class KitDialog {
  /** Whether the dialog is open — the caller's own state; this component asks to
   * close via {@link closed} but never flips it itself. */
  readonly open = input.required<boolean>();

  readonly width = input<'narrow' | 'form' | 'wide'>('narrow');

  /** The dialog's accessible name (`aria-label`) — required, since a `role="dialog"`
   * with none is unnamed to assistive tech. */
  readonly ariaLabel = input.required<string>();

  /** The panel's `data-testid`, or `null` for none. */
  readonly testid = input<string | null>(null);

  /** Fires on Escape — the caller decides what closing means
   * (discard, confirm-then-discard, or refuse) and flips {@link open} itself. */
  readonly closed = output<void>();

  /** Whether a click on the scrim outside the panel also asks to close — for a read-only, informational dialog
   * with no input to lose. Off by default, so a stray click never discards a form. */
  readonly dismissOnScrim = input(false);

  private readonly panel = viewChild<ElementRef<HTMLElement>>('panel');

  private readonly document = inject(DOCUMENT);

  /** Whether the last element to take focus while open was in the panel. */
  private focusLastInPanel = false;

  constructor() {
    // Listens only while open, and natively: an Angular listener would schedule a render on every focus move.
    effect((onCleanup) => {
      if (!this.open()) return;
      const track = (event: FocusEvent) => {
        this.focusLastInPanel = this.panel()?.nativeElement.contains(event.target as Node) ?? false;
      };
      this.document.addEventListener('focusin', track);
      onCleanup(() => {
        this.document.removeEventListener('focusin', track);
        this.focusLastInPanel = false;
      });
    });
    afterEveryRender(() => this.restoreLostFocus());
  }

  private restoreLostFocus(): void {
    if (this.focusLastInPanel && this.document.activeElement === this.document.body) {
      this.panel()?.nativeElement.focus({ preventScroll: true });
    }
  }

  protected onEscape(): void {
    this.closed.emit();
  }

  /** Whether the current press began on the scrim itself, not inside the panel. */
  private pressStartedOnScrim = false;

  protected onScrimPointerDown(event: PointerEvent): void {
    this.pressStartedOnScrim = event.target === event.currentTarget;
  }

  /** Only a press that both starts and ends on the scrim dismisses: a text selection dragged out of the panel
   * ends on the scrim too, and must not close it. */
  protected onScrimClick(event: MouseEvent): void {
    const outside = this.pressStartedOnScrim && event.target === event.currentTarget;
    this.pressStartedOnScrim = false;
    if (this.dismissOnScrim() && outside) {
      this.closed.emit();
    }
  }
}

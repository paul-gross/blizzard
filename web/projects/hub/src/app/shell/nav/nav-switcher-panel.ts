import {
  ChangeDetectionStrategy,
  Component,
  ElementRef,
  Injector,
  afterNextRender,
  computed,
  inject,
  input,
  output,
  signal,
  viewChild,
} from '@angular/core';
import { CdkConnectedOverlay, type ConnectedPosition } from '@angular/cdk/overlay';

import { KitTextInput } from 'fleet/kit';
import { KitSelectList, KitSelectRow } from 'fleet/kit/select-list';
import { KitSwatch } from 'fleet/shell';

import { type NavOption, type NavSwitcherMark, optionTestid } from './nav-switcher.model';

const BELOW: ConnectedPosition[] = [
  { originX: 'start', originY: 'bottom', overlayX: 'start', overlayY: 'top', offsetY: 4 },
  { originX: 'start', originY: 'top', overlayX: 'start', overlayY: 'bottom', offsetY: -4 },
];
const RIGHT: ConnectedPosition[] = [
  { originX: 'end', originY: 'top', overlayX: 'start', overlayY: 'top', offsetX: 8 },
  { originX: 'end', originY: 'bottom', overlayX: 'start', overlayY: 'bottom', offsetX: 8 },
];

/**
 * {@link NavSwitcher}'s popover: a kit select list of every choice, the current one marked, in a CDK overlay beside
 * the trigger — below it, or to its right in the collapsed rail. The list owns the keys (Up, Down, Home, End,
 * type-ahead; Enter or a click chooses); a filterable panel opens on its filter box, and Up, Down, Home or End there
 * hand focus to the list, Enter there chooses the first match. Escape or an outside click dismisses it.
 */
@Component({
  selector: 'app-nav-switcher-panel',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [CdkConnectedOverlay, KitSelectList, KitSelectRow, KitSwatch, KitTextInput],
  templateUrl: './nav-switcher-panel.html',
  styleUrl: './nav-switcher-panel.css',
})
export class NavSwitcherPanel {
  /** The trigger the panel is anchored to. */
  readonly origin = input.required<HTMLElement>();
  readonly open = input(false);
  readonly options = input<readonly NavOption[]>([]);
  readonly current = input<NavOption | null>(null);
  readonly compact = input(false);
  readonly filterable = input(false);
  readonly label = input.required<string>();
  readonly heading = input<string | null>(null);
  readonly mark = input<NavSwitcherMark>('swatch');
  readonly testid = input.required<string>();
  readonly optionTestid = input.required<string>();
  readonly choose = output<string | null>();
  /** Asks the switcher to close; `true` returns focus to the trigger. */
  readonly dismiss = output<boolean>();

  protected readonly query = signal('');
  protected readonly testidOf = optionTestid;

  private readonly injector = inject(Injector);
  private readonly filter = viewChild(KitTextInput);
  private readonly list = viewChild('list', { read: ElementRef<HTMLElement> });

  protected readonly positions = computed(() => (this.compact() ? RIGHT : BELOW));
  protected readonly noun = computed(() => this.label().toLowerCase());
  protected readonly filtered = computed(() => {
    const q = this.query().trim().toLowerCase();
    return q ? this.options().filter((option) => option.label.toLowerCase().includes(q)) : this.options();
  });

  protected onAttach(): void {
    this.query.set('');
    afterNextRender(
      () => (this.filterable() ? this.filter()?.focus() : (this.list()?.nativeElement as HTMLElement | undefined)?.focus()),
      { injector: this.injector },
    );
  }

  protected onFilterKey(event: KeyboardEvent): void {
    if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
      event.preventDefault();
      (this.list()?.nativeElement as HTMLElement | undefined)?.focus();
    } else if (event.key === 'Enter') {
      event.preventDefault();
      const first = this.filtered()[0];
      if (first) this.choose.emit(first.id);
    }
  }

  protected onOverlayKey(event: KeyboardEvent): void {
    if (event.key !== 'Escape') return;
    event.preventDefault();
    this.dismiss.emit(true);
  }
}

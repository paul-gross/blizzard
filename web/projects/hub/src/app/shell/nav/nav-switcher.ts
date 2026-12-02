import { ChangeDetectionStrategy, Component, ElementRef, computed, input, output, signal, viewChild } from '@angular/core';

import { NgTemplateOutlet } from '@angular/common';

import { KitSwatch } from 'fleet/shell';

import type { NavOption, NavSwitcherMark } from './nav-switcher.model';
import { NavSwitcherPanel } from './nav-switcher-panel';

/**
 * A sidebar switcher — the tenant control and the project lens: an eager trigger naming the current choice that opens
 * a popover of every choice ({@link NavSwitcherPanel}). The panel and its CDK overlay are deferred until the trigger
 * is first used, so neither weighs on the shell's first paint. In the collapsed rail the trigger is the mark alone
 * and the panel opens to its right. A `locked` switcher, one with nothing to switch to, renders a plain box.
 *
 * Presentational: {@link choose} hands the chosen id to the container, and only when it differs from the current.
 */
@Component({
  selector: 'app-nav-switcher',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [NgTemplateOutlet, KitSwatch, NavSwitcherPanel],
  templateUrl: './nav-switcher.html',
  styleUrl: './nav-switcher.css',
  host: { '[class.compact]': 'compact()' },
})
export class NavSwitcher {
  readonly options = input<readonly NavOption[]>([]);
  readonly currentId = input<string | null>(null);
  /** Collapsed rail: the trigger shows the mark alone. */
  readonly compact = input(false);
  /** Offers a filter box over the choices. */
  readonly filterable = input(false);
  /** Names the choice — the trigger reads "<label>: <current>", the panel's listbox is named by it. */
  readonly label = input.required<string>();
  /** A small heading over the panel's choices. */
  readonly heading = input<string | null>(null);
  readonly mark = input<NavSwitcherMark>('swatch');
  /** Renders the current choice as a plain box with no panel. */
  readonly locked = input(false);
  readonly testid = input.required<string>();
  /** Each panel row's `data-testid` prefix. */
  readonly optionTestid = input.required<string>();
  readonly choose = output<string | null>();

  protected readonly open = signal(false);
  private readonly trigger = viewChild<ElementRef<HTMLButtonElement>>('trigger');

  protected readonly current = computed(() => this.options().find((option) => option.id === this.currentId()) ?? null);
  protected readonly currentLabel = computed(() => this.current()?.label ?? '');
  protected readonly initial = computed(() => this.currentLabel().trim().charAt(0).toUpperCase() || '?');

  protected toggle(): void {
    if (this.open()) this.close(true);
    else this.open.set(true);
  }

  protected close(refocus: boolean): void {
    this.open.set(false);
    if (refocus) this.trigger()?.nativeElement.focus();
  }

  protected pick(id: string | null): void {
    this.close(true);
    if (id !== this.currentId()) this.choose.emit(id);
  }
}

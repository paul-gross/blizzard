import { ChangeDetectionStrategy, Component, computed, input, signal } from '@angular/core';

import { createCopyFlash } from '../clipboard/copy-flash';
import type { CommandHint } from './command-hint.domain';
import { KitButton } from '../../kit/kit-button';

/**
 * Labelled terminal commands, each wrapping rather than overflowing. A command that still holds a placeholder offers no
 * Copy; one missing its target cannot be selected either, and what would fill the target is named under it. Presentational.
 */
@Component({
  selector: 'fleet-command-hints',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitButton],
  templateUrl: './command-hints.html',
  styleUrl: './command-hints.css',
})
export class CommandHints {
  readonly hints = input.required<readonly CommandHint[]>();
  readonly testid = input.required<string>();

  /** What fills each missing target, said once however many commands lack it. */
  protected readonly needs = computed(() => [...new Set(this.hints().flatMap((hint) => hint.needs))]);

  private readonly flash = createCopyFlash();
  private readonly last = signal<string | null>(null);

  protected copied(command: string): boolean {
    return this.flash.copied() && this.last() === command;
  }

  protected copy(command: string): void {
    this.last.set(command);
    this.flash.copy(command);
  }
}

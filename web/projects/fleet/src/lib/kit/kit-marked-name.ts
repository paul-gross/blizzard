import { ChangeDetectionStrategy, Component, booleanAttribute, computed, input, linkedSignal } from '@angular/core';

import { KitMark, type KitMarkValue } from './kit-mark';

/**
 * A name and its optional mark. The mark stands in for the name, which is then its hover text and accessible name;
 * {@link beside} draws the mark ahead of the name instead. The name alone shows without a mark, and while a mark's
 * image is loading or has failed.
 *
 * The host carries the `alone` class while the mark stands in for the name, so a consumer that clips a name can hold
 * the mark whole. The mark is sized by `--kit-mark-size`, as {@link KitMark} is.
 */
@Component({
  selector: 'fleet-kit-marked-name',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitMark],
  templateUrl: './kit-marked-name.html',
  styleUrl: './kit-marked-name.css',
  host: { '[class.alone]': 'alone()' },
})
export class KitMarkedName {
  readonly name = input.required<string>();
  readonly mark = input<KitMarkValue | null>(null);
  /** Draws the mark beside the name rather than in its place. */
  readonly beside = input(false, { transform: booleanAttribute });

  protected readonly iconUrl = computed(() => (this.mark()?.emoji ? null : (this.mark()?.iconUrl ?? null)));
  /** Whether the current image has been decoded; a changed image starts over. */
  protected readonly loaded = linkedSignal({ source: this.iconUrl, computation: () => false });
  protected readonly drawn = computed(() => !!this.mark()?.emoji || this.loaded());
  /** Whether the mark stands in for the name. */
  readonly alone = computed(() => this.drawn() && !this.beside());

  protected onLoaded(url: string): void {
    if (url === this.iconUrl()) this.loaded.set(true);
  }
}

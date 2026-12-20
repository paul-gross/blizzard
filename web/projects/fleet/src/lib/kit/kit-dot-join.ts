import { NgTemplateOutlet } from '@angular/common';
import {
  ChangeDetectionStrategy,
  Component,
  Directive,
  TemplateRef,
  booleanAttribute,
  computed,
  contentChildren,
  input,
} from '@angular/core';

/** One part of a {@link KitDotJoin}'s line. */
@Directive({ selector: 'ng-template[fleetKitJoinPart]' })
export class KitJoinPart {}

/**
 * A line of parts with an aria-hidden `·` in `--c-meta` after every part but the last, `--join-gap` either side.
 *
 * The dot is held to the end of its part by a word joiner and hangs past the text without widening the line, so a
 * wrapped line may end with a dot but never starts with one, even when the part itself wraps or its last word fills the
 * line. The only break opportunity the join adds is the space after each dot.
 *
 * {@link oneLine} holds the line to one row instead, for a place with no room for a second.
 *
 * Parts are tracked by template identity, so a consumer's `@for` keeps its own key.
 */
@Component({
  selector: 'fleet-kit-dot-join',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [NgTemplateOutlet],
  templateUrl: './kit-dot-join.html',
  styleUrl: './kit-dot-join.css',
  host: { '[class.one-line]': 'oneLine()' },
})
export class KitDotJoin {
  /**
   * When set, rendered in place of the projected `fleetKitJoinPart` templates: a content query sees only templates
   * declared in the template that hosts it, so a kit part re-joining its own consumer's parts passes them here.
   */
  readonly parts = input<readonly TemplateRef<unknown>[] | null>(null);

  /**
   * Keeps the line on one row. Each part's own root element becomes a flex item of the line, so the consumer's `flex`,
   * `min-width` and `overflow` on it decide which part gives way and how it clips; the dots never do. Give every part a
   * single root element.
   */
  readonly oneLine = input(false, { transform: booleanAttribute });

  private readonly projected = contentChildren(KitJoinPart, { read: TemplateRef });

  protected readonly shown = computed(() => this.parts() ?? this.projected());
}

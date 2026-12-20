import { NgTemplateOutlet } from '@angular/common';
import { ChangeDetectionStrategy, Component, Directive, TemplateRef, contentChildren, inject, input } from '@angular/core';

/** One item of a {@link KitDividedList}: the template the list renders into an `<li>` of its own. */
@Directive({ selector: 'ng-template[fleetKitDividedItem]' })
export class KitDividedItem {
  /** An optional accessible name for this item. */
  readonly label = input<string | null>(null);
  readonly template = inject(TemplateRef);
}

/**
 * A list of items separated by one `--line` hairline, none at either end, each inset by `--panel-inset-*`.
 *
 * The items are templates rather than projected `<li>`s so the list and its `<li>`s are this part's own elements,
 * styleable here, as `KitFactList` owns its `<dt>`/`<dd>`. Items are tracked by template identity, so a consumer's
 * `@for` keeps its own key and an item keeps its element, and the focus inside it, across a data change.
 *
 * The inline inset is read from `--kit-divided-list-inset-inline`, defaulting to `--panel-inset-inline`: a list
 * inside an already inset body, or one whose rows pad themselves to the panel's full width, sets it to `0` on this
 * host. Block inset and divider style can likewise be set with `--kit-divided-list-inset-block` and
 * `--kit-divided-list-divider-style`; `--kit-divided-list-gap` adds space only between items. An empty list renders nothing.
 */
@Component({
  selector: 'fleet-kit-divided-list',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [NgTemplateOutlet],
  templateUrl: './kit-divided-list.html',
  styleUrl: './kit-divided-list.css',
})
export class KitDividedList {
  /** The list's accessible name. */
  readonly label = input<string | null>(null);
  /** Use an ordered list when item order carries meaning. */
  readonly ordered = input(false);

  protected readonly items = contentChildren(KitDividedItem);
}

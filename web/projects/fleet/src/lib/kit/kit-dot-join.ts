import { NgTemplateOutlet } from '@angular/common';
import {
  ChangeDetectionStrategy,
  Component,
  Directive,
  TemplateRef,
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
 * Parts are tracked by template identity, so a consumer's `@for` keeps its own key.
 */
@Component({
  selector: 'fleet-kit-dot-join',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [NgTemplateOutlet],
  templateUrl: './kit-dot-join.html',
  styleUrl: './kit-dot-join.css',
})
export class KitDotJoin {
  /**
   * When set, rendered in place of the projected `fleetKitJoinPart` templates: a content query sees only templates
   * declared in the template that hosts it, so a kit part re-joining its own consumer's parts passes them here.
   */
  readonly parts = input<readonly TemplateRef<unknown>[] | null>(null);

  private readonly projected = contentChildren(KitJoinPart, { read: TemplateRef });

  protected readonly shown = computed(() => this.parts() ?? this.projected());
}

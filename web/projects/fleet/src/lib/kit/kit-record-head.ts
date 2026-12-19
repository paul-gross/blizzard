import { NgTemplateOutlet } from '@angular/common';
import { ChangeDetectionStrategy, Component, TemplateRef, computed, contentChildren, input, viewChild } from '@angular/core';

import { KitDotJoin, KitJoinPart } from './kit-dot-join';
import { KitRef } from './kit-ref';

/**
 * The header of a record's detail: its name as a heading, its meta parts dot-joined after it, and its actions at the
 * trailing edge, over one hairline the width of the head.
 *
 * Slots: `[fleetKitRecordLead]` before the name, a project swatch; `ng-template[fleetKitJoinPart]` for each meta part;
 * `[fleetKitRecordActions]` for `KitButton`s in their default size. Put the actions in one
 * `<ng-container fleetKitRecordActions>`, with any `@if` inside it, so the head lays the buttons out itself.
 *
 * The head is a size container: below an inline size of 560px the actions take their own row, trailing-aligned.
 */
@Component({
  selector: 'fleet-kit-record-head',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitDotJoin, KitRef, NgTemplateOutlet],
  templateUrl: './kit-record-head.html',
  styleUrl: './kit-record-head.css',
})
export class KitRecordHead {
  readonly name = input.required<string>();
  /** The name's heading level. */
  readonly level = input<2 | 3>(3);
  /** `'ref'` draws the name as a ref, for a record whose name is its id. */
  readonly nameRole = input<'name' | 'ref'>('name');

  private readonly parts = contentChildren(KitJoinPart, { read: TemplateRef });
  private readonly heading = viewChild.required('heading', { read: TemplateRef });

  /** The name leads the join, so the dot after it is the same dot the meta parts have between them. */
  protected readonly joined = computed<readonly TemplateRef<unknown>[]>(() => [this.heading(), ...this.parts()]);
}

import { CdkDrag, type CdkDragDrop, CdkDropList } from '@angular/cdk/drag-drop';
import { NgTemplateOutlet } from '@angular/common';
import { ChangeDetectionStrategy, Component, input, output } from '@angular/core';
import {
  KitAsyncState,
  type KitAsyncStateValue,
  KitButton,
  KitErrorLine,
  KitSectionHead,
} from 'fleet/kit';

import type { LandingPosition } from './project-landing-order.domain';
import { type LandingSection, type LandingSections, resolveLandingDrop } from './project-landing-order.model';
import type { ProjectLinkRowVm } from './projects.model';
import { ReorderGrip } from '../../core/reorder-grip/reorder-grip';
import { RepositoryCard } from '../cards/repository-card';
import { WorkSourceCard } from '../cards/work-source-card';

/**
 * One kind of a project's links — the work sources it draws from, or the repositories it may land in: an optional
 * explainer and Link over one card per link in force, only the card's name linking to the record. The built-in
 * source is linked to every project and offers no Unlink. A repository card shows the branch it lands into, marked
 * inherited or override, and for `canEdit` an Edit that asks to edit it. Given `sections`, the cards render as a
 * landing order — ranked (with a placeholder while none is), then "Unranked" — two connected drop lists armed, with
 * a grip on each card, only for `canEdit`; each drop resolves to the one position it asks for. Presentational.
 */
@Component({
  selector: 'app-project-link-panel',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [CdkDrag, CdkDropList, KitAsyncState, KitButton, KitErrorLine, KitSectionHead, NgTemplateOutlet, ReorderGrip, RepositoryCard, WorkSourceCard],
  templateUrl: './project-link-panel.html',
  styleUrl: './project-link-panel.css',
})
export class ProjectLinkPanel {
  readonly explainer = input('');
  readonly rows = input.required<readonly ProjectLinkRowVm[]>();
  readonly emptyText = input.required<string>();
  readonly linkLabel = input.required<string>();
  /** Whether the viewer may link and unlink here. */
  readonly canEdit = input(false);
  /** What the rows rest on: they render once it is ready, and the empty copy only once the reads settled empty. */
  readonly state = input<KitAsyncStateValue>('ready');
  /** The keys of the links an unlink is in flight for, whose Unlink waits. */
  readonly pendingKeys = input<ReadonlySet<string>>(new Set());
  /** The keys of the links a reposition is in flight for, whose drag waits. */
  readonly pendingRepositionKeys = input<ReadonlySet<string>>(new Set());
  readonly error = input<string | null>(null);
  readonly testid = input.required<string>();
  /** The rows as a landing order, split ranked and unranked; `null` lists them flat. */
  readonly sections = input<LandingSections | null>(null);

  readonly link = output<void>();
  readonly unlink = output<ProjectLinkRowVm>();
  /** The repository row whose branch the viewer asks to edit. */
  readonly editBranch = output<ProjectLinkRowVm>();
  /** The one landing position a drop asks for. */
  readonly reposition = output<LandingPosition>();

  /** The landing order's two sections, in render order, each connected to the other. */
  protected readonly sectionOrder = [
    { key: 'ranked', label: 'Landing order', other: 'unranked' },
    { key: 'unranked', label: 'Unranked', other: 'ranked' },
  ] as const;

  /** A dropped row, resolved (`resolveLandingDrop`) against the section it left and the one it landed in. A drop
   * that changes nothing writes nothing. */
  protected dropped(to: LandingSection, event: CdkDragDrop<LandingSection, LandingSection, string>): void {
    const sections = this.sections();
    if (sections === null) return;
    const request = resolveLandingDrop(sections, {
      key: event.item.data,
      from: event.previousContainer.data,
      previousIndex: event.previousIndex,
      to,
      currentIndex: event.currentIndex,
    });
    if (request) this.reposition.emit(request);
  }
}

import { CdkDrag, CdkDropList, type CdkDragDrop } from '@angular/cdk/drag-drop';
import { ChangeDetectionStrategy, Component, computed, input, output } from '@angular/core';
import { CommandHints, type Urgency } from 'fleet/core';
import { KitAsyncState, KitButton, KitErrorLine, KitPanel, KitSwatch, type KitAsyncStateValue } from 'fleet/kit';
import { KitChips } from 'fleet/kit/chips';
import { KitSelectList, KitSelectRow } from 'fleet/kit/select-list';
import type { CommandTarget } from '../../core/hub-command.model';
import { ReorderGrip } from '../../core/reorder-grip/reorder-grip';
import { LIFECYCLE_FILTER_OPTIONS, type LifecycleFilter } from '../config-filter.model';
import { type FieldTree } from '@angular/forms/signals';
import { ConfigFieldTreeDialog } from '../config-field-tree-dialog';
import { URGENCY_FIELDS, urgencyListCliHints } from './urgencies.model';
import type { UrgencyDraft } from './urgency.domain';

@Component({
  selector: 'app-urgencies-list', changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [CdkDrag, CdkDropList, CommandHints, ConfigFieldTreeDialog, KitAsyncState, KitButton, KitChips, KitErrorLine, KitPanel, KitSelectList, KitSelectRow, KitSwatch, ReorderGrip],
  templateUrl: './urgencies-list.html', styleUrl: './urgencies-page.css',
})
export class UrgenciesList {
  readonly canEdit = input.required<boolean>();
  readonly mobile = input.required<boolean>();
  readonly commandTarget = input.required<CommandTarget>();
  readonly pending = input.required<boolean>();
  readonly error = input<string | null>(null);
  readonly lifecycle = input.required<LifecycleFilter>();
  readonly state = input.required<KitAsyncStateValue>();
  readonly rows = input.required<readonly Urgency[]>();
  readonly selected = input<string | null>(null);
  readonly createOpen = input(false);
  readonly createForm = input.required<FieldTree<UrgencyDraft>>();
  readonly create = output<void>();
  readonly closeCreate = output<void>();
  readonly submitCreate = output<void>();
  readonly filter = output<string>();
  readonly pick = output<string>();
  readonly reorder = output<CdkDragDrop<readonly Urgency[]>>();
  protected readonly options = LIFECYCLE_FILTER_OPTIONS;
  protected readonly fields = URGENCY_FIELDS;
  protected readonly cliHints = computed(() => urgencyListCliHints(this.commandTarget()));
  protected readonly draggable = computed(() => this.canEdit() && this.lifecycle() === 'active' && !this.pending());
}

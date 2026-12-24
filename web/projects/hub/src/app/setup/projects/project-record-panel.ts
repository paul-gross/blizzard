import { ChangeDetectionStrategy, Component, computed, input, output, viewChild, type TemplateRef } from '@angular/core';
import { FleetWhen } from 'fleet/core';
import { type KitAsyncStateValue, KitButton, type KitFact, KitFactList, KitJoinPart, KitRecordHead, KitSwatch } from 'fleet/kit';
import { type KitTabOption, KitTabContent, KitTabGroup, KitTabPanel, KitTabs } from 'fleet/kit/tabs';

import type { Project } from '../../core/project.domain';
import { type LastChangeVm, type RevisionRowVm } from '../../core/config-history/config-history.model';
import { ConfigRevisions } from '../../core/config-history/config-revisions';
import type { LandingPosition } from './project-landing-order.domain';
import type { ProjectChunkCounts } from './project-read.domain';
import type { LandingSections } from './project-landing-order.model';
import { ProjectLinkPanel } from './project-link-panel';
import { ProjectOverviewCard } from './project-overview-card';
import { projectFacts } from './project-facts';
import type { OverviewLineVm, ProjectTab } from './project-overview.model';
import type { ProjectLinkKind } from './project-link.domain';
import type { ProjectLinkRowVm } from './projects.model';

/** An Unlink asked for on one row of one kind's panel. */
export interface ProjectUnlinkEvent {
  readonly kind: ProjectLinkKind;
  readonly row: ProjectLinkRowVm;
}

/**
 * The selected project's record — its header (swatch, name, description and Edit), the tab strip, and the
 * Overview, Linked sources, Linked repositories and Revisions bodies. Presentational: the project, its reads' view models and
 * states, the pending unlinks, the landing order and the panels' failures in; edit, tab, link, unlink,
 * reposition and a repository link's branch edit out.
 */
@Component({
  selector: 'app-project-record-panel',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [ConfigRevisions, FleetWhen, KitButton, KitFactList, KitJoinPart, KitRecordHead, KitSwatch, KitTabContent, KitTabGroup, KitTabPanel, KitTabs, ProjectLinkPanel, ProjectOverviewCard],
  templateUrl: './project-record-panel.html',
  styleUrl: './project-record-panel.css',
})
export class ProjectRecordPanel {
  readonly project = input.required<Project>();
  /** Whether the viewer may edit the project's own settings. */
  readonly canEdit = input(false);
  /** Whether the viewer may link, unlink, reorder, and edit the project's source and repository links. */
  readonly canEditLinks = input(false);
  readonly tabs = input.required<readonly KitTabOption[]>();
  readonly tab = input.required<ProjectTab>();
  /** The slugs the project left, newest first. */
  readonly formerSlugs = input<readonly string[]>([]);
  readonly counts = input<ProjectChunkCounts | undefined>(undefined);
  readonly lastChange = input<LastChangeVm | null>(null);
  /** What the project still lacks, or `null` when it is wired. */
  readonly callout = input<string | null>(null);

  readonly sourceRows = input.required<readonly ProjectLinkRowVm[]>();
  readonly repositoryRows = input.required<readonly ProjectLinkRowVm[]>();
  readonly servedLines = input.required<readonly OverviewLineVm[]>();
  /** What each list rests on; the empty copy shows only once its reads settled empty. */
  readonly sourcesState = input<KitAsyncStateValue>('ready');
  readonly repositoriesState = input<KitAsyncStateValue>('ready');
  readonly servedState = input<KitAsyncStateValue>('ready');
  readonly revisions = input.required<readonly RevisionRowVm[]>();
  readonly revisionsState = input<KitAsyncStateValue>('ready');

  /** The keys of the links an unlink is in flight for, per kind. */
  readonly pendingSourceKeys = input<ReadonlySet<string>>(new Set());
  readonly pendingRepositoryKeys = input<ReadonlySet<string>>(new Set());
  readonly pendingRepositionKeys = input<ReadonlySet<string>>(new Set());
  readonly sourceError = input<string | null>(null);
  readonly repositoryError = input<string | null>(null);
  /** The linked repositories as a landing order, ranked then unranked. */
  readonly landingOrder = input<LandingSections | null>(null);

  readonly edit = output<void>();
  readonly tabChange = output<string>();
  readonly link = output<ProjectLinkKind>();
  readonly unlink = output<ProjectUnlinkEvent>();
  readonly reposition = output<LandingPosition>();
  /** The repository link row whose branch the viewer asks to edit. */
  readonly editBranch = output<ProjectLinkRowVm>();

  protected onChooseTab(value: string | null): void {
    if (value !== null) this.tabChange.emit(value);
  }

  private readonly createdTemplate = viewChild<TemplateRef<unknown>>('createdFact');
  private readonly colorTemplate = viewChild<TemplateRef<unknown>>('colorFact');
  private readonly revisionTemplate = viewChild<TemplateRef<unknown>>('revisionFact');
  protected readonly facts = computed<readonly KitFact[]>(() =>
    projectFacts(this.project(), {
      former: this.formerSlugs(),
      counts: this.counts(),
      color: this.colorTemplate(),
      created: this.createdTemplate(),
      revision: this.revisionTemplate(),
    }),
  );
}

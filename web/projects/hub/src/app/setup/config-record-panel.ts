import {
  ChangeDetectionStrategy,
  Component,
  computed,
  input,
  linkedSignal,
  output,
  type TemplateRef,
  viewChild,
} from '@angular/core';
import { NgTemplateOutlet } from '@angular/common';
import { FleetWhen } from 'fleet/core';
import {
  KitAsyncState,
  type KitAsyncStateValue,
  KitBadge,
  KitErrorLine,
  KitButton,
  type KitFact,
  KitFactList,
  KitJoinPart,
  KitRecordHead,
} from 'fleet/kit';
import { type KitTabOption, KitTabContent, KitTabGroup, KitTabPanel, KitTabs } from 'fleet/kit/tabs';

import type { ConfigActionsVm } from './config-actions.model';
import { ConfigCliHints } from './config-cli-hints';
import { cliHintsOf, type CliHint } from './config-cli.model';
import type { LastChangeVm, RevisionRowVm } from '../core/config-history/config-history.model';
import { linkTabs, recordTabs } from './config-links.model';
import type { ConfigBadgeVm } from './config-record-list';
import { ConfigRevisions } from '../core/config-history/config-revisions';
import { LinkedRecordCard } from './cards/linked-record-card';
import type { RecordCardCatalogues } from './cards/record-cards.model';

/** One link from a record to another record. */
export interface ConfigLinkVm {
  /** The linked record's kind, as text. */
  readonly kind: string;
  /** The linked record's wire kind and key, which resolve its typed card; absent leaves a name-only card. */
  readonly recordKind?: string;
  readonly key?: string;
  readonly name: string;
  /** The router commands that open it, or `null` for a kind the board has no surface for. */
  readonly route: readonly string[] | null;
  /** A short line under the name, from data the page already holds. */
  readonly detail?: string | null;
}

/** A record's links, with its copy for when there are none. */
export interface ConfigLinksVm {
  readonly links: readonly ConfigLinkVm[];
  readonly emptyText: string;
}

/** A config record's detail, as the panel renders it. */
export interface ConfigRecordVm {
  readonly name: string;
  readonly badges: readonly ConfigBadgeVm[];
  /** The record's fields, as plain text. */
  readonly facts: readonly { readonly label: string; readonly value: string }[];
  /** The record's revision, or `null` for a record with none (the built-in source). */
  readonly revision: number | null;
  /** A standing note under the fields, or `null` for none. */
  readonly note: string | null;
  readonly links: ConfigLinksVm | null;
  /** Whether the record carries revision history at all. */
  readonly hasHistory: boolean;
  /** A record that can't be changed, mocked as an ordinary one: disabled write controls and prose-only tabs. */
  readonly locked?: ConfigLockedVm;
}

/** One prose-only tab of a locked record. */
export interface ConfigProseTabVm {
  readonly id: string;
  readonly label: string;
  readonly prose: string;
}

/** Why a record can't be changed, and the prose tabs that stand in for its links and revisions. */
export interface ConfigLockedVm {
  readonly reason: string;
  readonly tabs: readonly ConfigProseTabVm[];
}

/**
 * A config record's detail — its name, badges, and write controls over an Overview tab (its fields, its revision with
 * who last changed it and through which door, the CLI command that changes it), a tab per linked record kind, and a
 * Revisions tab. Presentational.
 */
@Component({
  selector: 'app-config-record-panel',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [ConfigCliHints, ConfigRevisions, FleetWhen, KitAsyncState, KitBadge, KitButton, KitErrorLine, KitFactList, KitJoinPart, KitRecordHead, KitTabContent, KitTabGroup, KitTabPanel, KitTabs, LinkedRecordCard, NgTemplateOutlet],
  templateUrl: './config-record-panel.html',
  styleUrl: './config-record-panel.css',
})
export class ConfigRecordPanel {
  readonly vm = input.required<ConfigRecordVm | null>();
  readonly state = input.required<KitAsyncStateValue>();
  readonly lastChange = input<LastChangeVm | null>(null);
  readonly revisions = input<readonly RevisionRowVm[]>([]);
  readonly revisionsState = input<KitAsyncStateValue>('loading');
  /** The CLI command shown in place of write controls — one, or several labelled — or `null` for none. */
  readonly cliCommand = input<string | readonly CliHint[] | null>(null);
  /** The rest-state copy while nothing is selected. */
  readonly emptyText = input.required<string>();
  readonly testidPrefix = input.required<string>();
  /** The write controls, or `null` for none. */
  readonly actions = input<ConfigActionsVm | null>(null);
  /** Whether a write on this record is in flight. */
  readonly busy = input(false);
  /** The refusal from the last retire or enable, shown beside the controls. */
  readonly actionError = input<string | null>(null);

  /** The record lists the linked records' cards resolve against. */
  readonly catalogues = input<RecordCardCatalogues>({});

  readonly edit = output<void>();
  readonly replace = output<void>();
  readonly lifecycle = output<'retire' | 'enable'>();

  private readonly revisionTemplate = viewChild.required<TemplateRef<unknown>>('revisionFact');

  protected readonly cliHints = computed(() => cliHintsOf(this.cliCommand()));
  protected readonly linkTabs = computed(() => linkTabs(this.vm()?.links ?? null, this.catalogues()));
  protected readonly tabs = computed(() => recordTabs(this.vm(), this.linkTabs(), this.testidPrefix()));

  /** The chosen tab — back to Overview whenever another record opens or the chosen tab goes away. */
  protected readonly tab = linkedSignal<{ name: string | undefined; tabs: readonly KitTabOption[] }, string>({
    source: () => ({ name: this.vm()?.name, tabs: this.tabs() }),
    computation: (next, previous) =>
      previous !== undefined && previous.source.name === next.name && next.tabs.some((t) => t.value === previous.value)
        ? previous.value
        : 'overview',
  });

  protected onChooseTab(value: string | null): void {
    if (value !== null) this.tab.set(value);
  }

  protected readonly factRows = computed<readonly KitFact[]>(() => {
    const vm = this.vm();
    if (vm === null) return [];
    const facts: KitFact[] = vm.facts.map((fact) => ({
      label: fact.label,
      value: fact.value,
    }));
    if (vm.revision !== null) {
      facts.push({
        label: 'Revision',
        template: this.revisionTemplate(),
        testid: `${this.testidPrefix()}-revision`,
      });
    }
    return facts;
  });
}

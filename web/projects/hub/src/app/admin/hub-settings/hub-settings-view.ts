import { ChangeDetectionStrategy, Component, computed, input, output, signal } from '@angular/core';
import { KitAsyncState, KitButton, KitErrorLine, KitPanel, type KitAsyncStateValue } from 'fleet/kit';
import { type KitTabOption, KitTabContent, KitTabGroup, KitTabPanel, KitTabs } from 'fleet/kit/tabs';
import { ConfigRevisions } from '../config-revisions';
import { ChangeEntryPanel } from '../changes/change-entry-panel';
import type { ChangeEntryVm } from '../changes/changes.model';
import type { RevisionRowVm } from '../config-history.model';
import type { SettingDraft, SettingGroupVm } from './hub-settings-draft.model';
import { HubSettingField } from './hub-setting-field';

@Component({ selector: 'app-hub-settings-view', changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitAsyncState, KitButton, KitErrorLine, KitPanel, KitTabs, KitTabGroup, KitTabPanel, KitTabContent, ChangeEntryPanel, ConfigRevisions, HubSettingField],
  templateUrl: './hub-settings-view.html', styleUrl: './hub-settings-view.css' })
export class HubSettingsView {
  readonly allowed = input.required<boolean>();
  readonly identityPending = input.required<boolean>();
  readonly state = input.required<KitAsyncStateValue>();
  readonly groups = input.required<readonly SettingGroupVm[]>();
  readonly saving = input.required<boolean>();
  readonly fieldErrors = input.required<Readonly<Record<string, string>>>();
  readonly formError = input.required<string | null>();
  readonly revisions = input.required<readonly RevisionRowVm[]>();
  readonly historyState = input.required<KitAsyncStateValue>();
  readonly entries = input.required<readonly ChangeEntryVm[]>();
  readonly hasNext = input.required<boolean>();
  readonly loadingNext = input.required<boolean>();
  readonly draftChange = output<{ key: string; draft: SettingDraft }>();
  readonly save = output<void>();
  readonly discard = output<void>();
  readonly loadMore = output<void>();

  private readonly fields = computed(() => this.groups().flatMap((g) => g.fields));
  protected readonly unsaved = computed(() => this.fields().filter((f) => f.dirty).length);
  protected readonly invalid = computed(() => this.fields().filter((f) => f.dirty && !f.draft.reset && 'error' in f.parsed).length);

  protected readonly tabs: readonly KitTabOption[] = [
    { value: 'settings', label: 'Settings', testid: 'hub-settings-tab-settings' },
    { value: 'revisions', label: 'Revisions', testid: 'hub-settings-tab-revisions' },
  ];
  protected readonly tab = signal('settings');
  protected onChooseTab(value: string | null): void {
    if (value !== null) this.tab.set(value);
  }

  /** Scrolls the group into view inside the panel's own scroller, leaving the URL alone. */
  protected jump(event: Event, id: string): void {
    event.preventDefault();
    document.getElementById(`hub-settings-group-${id}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
}

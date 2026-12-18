import {
  ChangeDetectionStrategy,
  Component,
  computed,
  ElementRef,
  input,
  output,
  signal,
  viewChild,
  viewChildren,
} from '@angular/core';
import {
  KitAsyncState,
  KitButton,
  KitDividedItem,
  KitDividedList,
  KitErrorLine,
  KitPanel,
  KitPanelStack,
  KitSectionHead,
  type KitAsyncStateValue,
} from 'fleet/kit';
import {
  type KitTabOption,
  KitTabContent,
  KitTabGroup,
  KitTabPanel,
  KitTabs,
} from 'fleet/kit/tabs';
import { ConfigRevisions } from '../../core/config-history/config-revisions';
import type { RevisionRowVm } from '../../core/config-history/config-history.model';
import type { SettingDraft, SettingGroupVm } from './hub-settings-draft.model';
import { HubSettingField } from './hub-setting-field';

@Component({
  selector: 'app-hub-settings-view',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [
    KitAsyncState,
    KitButton,
    KitDividedItem,
    KitDividedList,
    KitErrorLine,
    KitPanel,
    KitPanelStack,
    KitSectionHead,
    KitTabs,
    KitTabGroup,
    KitTabPanel,
    KitTabContent,
    ConfigRevisions,
    HubSettingField,
  ],
  templateUrl: './hub-settings-view.html',
  styleUrl: './hub-settings-view.css',
})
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
  readonly hasNext = input.required<boolean>();
  readonly loadingNext = input.required<boolean>();
  readonly draftChange = output<{ key: string; draft: SettingDraft }>();
  readonly save = output<void>();
  readonly discard = output<void>();
  readonly loadMore = output<void>();

  private readonly fields = computed(() =>
    this.groups().flatMap((g) => g.fields),
  );
  protected readonly unsaved = computed(
    () => this.fields().filter((f) => f.dirty).length,
  );
  protected readonly invalid = computed(
    () =>
      this.fields().filter(
        (f) => f.dirty && !f.draft.reset && 'error' in f.parsed,
      ).length,
  );

  protected readonly tabs: readonly KitTabOption[] = [
    {
      value: 'settings',
      label: 'Settings',
      testid: 'hub-settings-tab-settings',
    },
    {
      value: 'revisions',
      label: 'Revisions',
      testid: 'hub-settings-tab-revisions',
    },
  ];
  protected readonly tab = signal('settings');
  protected onChooseTab(value: string | null): void {
    if (value !== null) this.tab.set(value);
  }

  private readonly scroller = viewChild<ElementRef<HTMLElement>>('scroller');
  /** The rendered group panels, in display order — matched to `groups()` by their `data-group-id`. */
  private readonly groupEls = viewChildren('groupPanel', {
    read: ElementRef<HTMLElement>,
  });
  private readonly spied = signal<string | null>(null);

  /** The group in view: the last whose top has reached the scroller top; the last group once scrolled to the bottom. */
  protected readonly current = computed(
    () => this.spied() ?? this.groups()[0]?.id ?? null,
  );

  protected onScroll(): void {
    const scroller = this.scroller()?.nativeElement;
    if (!scroller) return;
    const line = scroller.getBoundingClientRect().top + 8;
    const groups = this.groups();
    if (
      groups.length &&
      scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 2
    ) {
      this.spied.set(groups[groups.length - 1].id);
      return;
    }
    let id: string | null = null;
    for (const { nativeElement } of this.groupEls()) {
      if (nativeElement.getBoundingClientRect().top <= line)
        id = nativeElement.dataset['groupId'] ?? id;
    }
    this.spied.set(id);
  }

  /** Scrolls the group to top of the scroller, leaving the URL alone. */
  protected jump(event: Event, id: string): void {
    event.preventDefault();
    this.groupEls()
      .find(({ nativeElement }) => nativeElement.dataset['groupId'] === id)
      ?.nativeElement.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
}

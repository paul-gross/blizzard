import { ChangeDetectionStrategy, Component, computed, effect, ElementRef, inject, signal } from '@angular/core';
import { asyncState, injectNowSignal, localDayStart } from 'fleet/core';
import { type KitAsyncStateValue } from 'fleet/kit';

import { injectChildRouteParam } from '../../core/route-state';
import { injectDomainUrgenciesQuery } from '../../core/urgencies.query';
import { injectRecordCardCatalogues } from '../cards/record-cards.catalogues';
import type { ConfigRecordKind } from '../../core/config-history/config-history.domain';
import { changesOfPages, changesTotal } from '../../core/config-history/config-history.model';
import { ChangesFeedView } from './changes-feed-view';
import {
  deepLinkStep, feedChanges, feedDays, feedEmptyText, feedFilterOptions, type FeedFilterChoice, type FeedSelection, filterFeed,
  KIND_OPTIONS, narrowsLoaded, recordNames,
} from './changes-feed.model';
import { injectConfigChangesQuery } from './changes.query';

const NO_SELECTION: FeedSelection = { kind: '', actor: '', door: '', op: '' };

/**
 * `/setup/changes` — every config change as an events-style feed, newest first, grouped by day,
 * a page at a time — older pages load as the feed's end scrolls into view. Kind (and the project
 * lens) filter on the hub; actor, door, and op filter the pages loaded so far. `/setup/changes/:key`
 * pages back until it finds the change (or apply) the key names, then scrolls to and highlights it.
 */
@Component({
  selector: 'app-changes-page',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [ChangesFeedView],
  templateUrl: './changes-page.html',
  styleUrl: './changes-page.css',
})
export class ChangesPage {
  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  protected readonly selection = signal<FeedSelection>(NO_SELECTION);
  private readonly changesQuery = injectConfigChangesQuery(() => (this.selection().kind || null) as ConfigRecordKind | null);
  private readonly urgencies = injectDomainUrgenciesQuery();
  private readonly catalogues = injectRecordCardCatalogues(['repositories', 'workSources', 'forges', 'credentials']);
  private readonly now = injectNowSignal();
  /** Today's local midnight — changes once a day, so the day headings relabel then and not every tick. */
  private readonly today = computed(() => localDayStart(this.now()));

  protected readonly selectedKey = injectChildRouteParam('key');
  protected readonly expanded = signal<ReadonlySet<number>>(new Set());
  protected readonly deepLinkMissing = signal(false);

  private readonly names = computed(() => recordNames(this.urgencies.data() ?? [], this.catalogues()));
  private readonly all = computed(() => feedChanges(changesOfPages(this.changesQuery.data()?.pages), this.names()));
  private readonly filtered = computed(() => filterFeed(this.all(), this.selection()));
  protected readonly days = computed(() => feedDays(this.filtered(), new Date(this.today())));
  protected readonly total = computed(() => changesTotal(this.changesQuery.data()?.pages));
  protected readonly shown = computed(() => this.filtered().length);
  protected readonly loaded = computed(() => this.all().length);
  protected readonly hasMore = computed(() => this.changesQuery.hasNextPage());
  protected readonly loadingMore = computed(() => this.changesQuery.isFetchingNextPage());
  protected readonly clientFiltered = computed(() => narrowsLoaded(this.selection()));
  protected readonly state = computed<KitAsyncStateValue>(() => asyncState(this.changesQuery, this.loaded() === 0));
  protected readonly emptyText = computed(() => feedEmptyText(this.all().length, this.selection().kind));
  protected readonly kindOptions = KIND_OPTIONS;
  protected readonly filterOptions = computed(() => feedFilterOptions(this.all(), this.selection()));

  private scrolledTo: string | null = null;

  constructor() {
    // Deep link: page back until the named change is loaded (or the cap), then scroll to it.
    effect(() => {
      this.days();
      const key = this.selectedKey();
      const q = this.changesQuery;
      const step = deepLinkStep({
        key, scrolledTo: this.scrolledTo, changes: this.all(), pending: q.isPending(), fetching: q.isFetching(),
        pages: q.data()?.pages.length ?? 0, hasMore: this.hasMore(),
      });
      this.deepLinkMissing.set(step === 'missing');
      if (step === 'load') this.loadOlder();
      if (step !== 'scroll' || key === null) return;
      queueMicrotask(() => {
        const el = this.host.nativeElement.querySelector<HTMLElement>(`[data-keys~="${CSS.escape(key)}"]`);
        if (!el) return;
        this.scrolledTo = key;
        el.scrollIntoView({ block: 'center', behavior: 'smooth' });
      });
    });
  }

  protected onChoose(choice: FeedFilterChoice): void {
    this.selection.update((s) => ({ ...s, [choice.field]: choice.value }));
  }

  /** Fetches the next older page, unless one is in flight or none remain. */
  protected loadOlder(): void {
    const q = this.changesQuery;
    if (!q.hasNextPage() || q.isFetchingNextPage() || q.isFetching()) return;
    void q.fetchNextPage();
  }

  protected expand(id: number): void {
    this.expanded.update((set) => new Set([...set, id]));
  }
}

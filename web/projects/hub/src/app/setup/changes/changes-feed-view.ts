import { afterNextRender, ChangeDetectionStrategy, Component, DestroyRef, effect, ElementRef, inject, Injector, input, output, viewChild } from '@angular/core';
import { RouterLink } from '@angular/router';
import { FleetWhen } from 'fleet/core';
import { KitAsyncState, type KitAsyncStateValue, KitDotJoin, KitJoinPart, KitLink } from 'fleet/kit';
import { type KitChipOption } from 'fleet/kit/chips';
import { KitSelect } from 'fleet/kit/select';
import { AppLink } from 'fleet/shell';

import { ConfigFieldDiff } from '../../core/config-history/config-field-diff';
import {
  type FeedChangeVm, type FeedDayVm, type FeedFieldVm, type FeedFilterChoice, type FeedFilterOptions, type FeedSelection,
  FOLD_AT, foldsFields, visibleFields,
} from './changes-feed.model';

/**
 * The config change feed: its Kind / Actor / Door / Operation filter bar, the changes grouped under day headings
 * with each one's field diff (long diffs folded behind "+N more"), and a footer counting what is loaded. A sentinel
 * at the feed's end asks for the next older page as it scrolls into view; "Load older" asks on click.
 */
@Component({
  selector: 'app-changes-feed-view',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [AppLink, ConfigFieldDiff, FleetWhen, KitAsyncState, KitSelect, RouterLink, KitLink, KitDotJoin, KitJoinPart],
  templateUrl: './changes-feed-view.html',
  styleUrl: './changes-feed-view.css',
})
export class ChangesFeedView {
  readonly days = input.required<readonly FeedDayVm[]>();
  readonly state = input.required<KitAsyncStateValue>();
  readonly emptyText = input.required<string>();
  readonly kindOptions = input.required<readonly KitChipOption[]>();
  readonly filterOptions = input.required<FeedFilterOptions>();
  readonly selected = input.required<FeedSelection>();
  /** The change key a deep link names, or `null`. */
  readonly selectedKey = input<string | null>(null);
  readonly deepLinkMissing = input(false);
  readonly expanded = input<ReadonlySet<number>>(new Set());
  readonly loaded = input.required<number>();
  readonly shown = input.required<number>();
  readonly total = input<number | null>(null);
  /** Whether Actor, Door, or Operation narrows the loaded changes. */
  readonly clientFiltered = input(false);
  readonly hasMore = input(false);
  readonly loadingMore = input(false);
  readonly choose = output<FeedFilterChoice>();
  readonly loadOlder = output<void>();
  readonly expand = output<number>();

  protected readonly foldAt = FOLD_AT;
  private readonly sentinel = viewChild<ElementRef<HTMLElement>>('sentinel');
  private readonly injector = inject(Injector);

  constructor() {
    const destroyRef = inject(DestroyRef);
    afterNextRender(() => {
      const io = new IntersectionObserver((entries) => {
        if (entries.some((e) => e.isIntersecting)) this.loadOlder.emit();
      }, { rootMargin: '200px' });
      destroyRef.onDestroy(() => io.disconnect());
      let observed: HTMLElement | null = null;
      effect(() => {
        const el = this.sentinel()?.nativeElement ?? null;
        if (el === observed) return;
        if (observed) io.unobserve(observed);
        observed = el;
        if (el) io.observe(el);
      }, { injector: this.injector });
    });
  }

  protected isTarget(c: FeedChangeVm): boolean {
    const key = this.selectedKey();
    return key !== null && c.keys.includes(key);
  }

  protected visibleFields(c: FeedChangeVm): readonly FeedFieldVm[] {
    return visibleFields(c.fields, this.expanded().has(c.id));
  }

  protected folds(c: FeedChangeVm): boolean {
    return foldsFields(c.fields, this.expanded().has(c.id));
  }
}

import { ChangeDetectionStrategy, Component, computed } from '@angular/core';
import { asyncState, injectNowSignal } from 'fleet/core';
import { KitAsyncState, KitErrorLine } from 'fleet/kit';

import { type AskRow, LocalAsksView } from './app-asks-view';
import { askRows } from './app-asks.model';
import { injectPanelAsks, injectPanelRunners } from '../core/panel-reads';
import { unreachableNotices } from '../core/panel-reads.model';

/**
 * The app-asks panel **container** — "answers live at the hub": every ask still
 * open on the runners the filters leave, each naming its runner, with the chunk it parks and the question text. Owns the
 * query, the resolved async-state triad, and the ticking clock
 * {@link AskRow.askedFor} is derived from; the presentational {@link LocalAsksView}
 * owns the row template (`bzh:frontend-container-presentational`). Read-only: it
 * surfaces the wait, it never answers.
 */
@Component({
  selector: 'app-asks',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitAsyncState, KitErrorLine, LocalAsksView],
  templateUrl: './app-asks.html',
  styleUrl: './app-asks.css',
})
export class LocalAsks {
  protected readonly query = injectPanelAsks();

  protected readonly asks = this.query.data;

  private readonly runners = injectPanelRunners();

  /** One line per runner whose asks could not be read, so the rows — or "no open asks" — never pass for the whole. */
  protected readonly unreachable = computed(() => unreachableNotices(this.query.unreachable(), this.runners.all(), this.asks(), this.query.isError(), 'asks'));

  /** The async triad's resolved state — loading/error take precedence, then
   * no open asks, else the ask rows render. */
  protected readonly triadState = computed(() => asyncState(this.query, this.asks().length === 0));

  /** Ticks once a second so each row's `askedFor` advances between polls instead of
   * sitting frozen at whatever age the last read carried. */
  private readonly now = injectNowSignal();

  protected readonly rows = computed<readonly AskRow[]>(() => askRows(this.asks(), this.now()));
}

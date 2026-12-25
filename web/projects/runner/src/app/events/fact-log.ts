import { ChangeDetectionStrategy, Component, computed } from '@angular/core';
import { asyncState } from 'fleet/core';
import { KitAsyncState, KitErrorLine } from 'fleet/kit';

import { FactLogView } from './fact-log-view';
import { injectPanelFacts, injectPanelRunners } from '../core/panel-reads';
import { unreachableNotices } from '../core/panel-reads.model';

/**
 * The fact log **container** — "runner store": the newest hub-bound facts off each
 * covered runner's outbound ledger (`GET /api/dashboard`), merged newest first and
 * narrowed by the filters ({@link injectPanelFacts}). Owns the query and the
 * resolved async-state triad; the presentational {@link FactLogView} owns the row
 * template (`bzh:frontend-container-presentational`).
 */
@Component({
  selector: 'app-fact-log',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitAsyncState, KitErrorLine, FactLogView],
  templateUrl: './fact-log.html',
  styleUrl: './fact-log.css',
})
export class FactLog {
  protected readonly query = injectPanelFacts();

  protected readonly facts = this.query.data;

  private readonly runners = injectPanelRunners();

  /** One line per runner whose facts could not be read, so the rows — or the empty ledger — never pass for the whole. */
  protected readonly unreachable = computed(() => unreachableNotices(this.query.unreachable(), this.runners.all(), this.facts(), this.query.isError(), 'facts'));

  /** The async triad's resolved state — loading/error take precedence, then
   * an empty ledger, else the fact rows render. */
  protected readonly triadState = computed(() => asyncState(this.query, this.facts().length === 0));
}

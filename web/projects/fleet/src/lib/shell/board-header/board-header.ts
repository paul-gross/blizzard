import { ChangeDetectionStrategy, Component, computed, input } from '@angular/core';

import { columnCount, LANE_COLUMNS, laneCounts, type LaneCounts } from '../../core/chunk-lanes';
import { BrandMark } from '../../core/design/brand-mark';
import { productLabel, type ProductRole } from '../../core/product';
import { formatCost } from '../../core/cost-format';

/** One header stat cell — a label over its live count, optionally shown as a
 * `value/capacity` fraction (e.g. the runner's `envs 2/4`). `capacity` is
 * omitted for the hub's plain per-lane counts. */
export interface StatCell {
  readonly key: string;
  readonly label: string;
  readonly value: number;
  readonly capacity?: number;
}

/** The cost a spend cell renders: the exact cost, the estimate beside it, and whether the exact figure is partial. */
export interface HeaderSpend {
  readonly cost_usd: number;
  readonly estimated_cost_usd: number | null;
  readonly cost_partial: boolean;
}

/** One spend cell — today's or yesterday's — folded into one shape
 * so the template renders both from a single `@for` rather than a duplicated
 * `@if` block per window. `spend` is `null` while its own read is unresolved;
 * the template withholds the cell entirely rather than show a misleading `$0.00`. */
interface SpendCellView {
  readonly key: 'today' | 'yesterday';
  readonly label: string;
  readonly testid: string;
  readonly valueTestid: string;
  readonly spend: HeaderSpend | null;
}

/**
 * The mission-control titlebar — the brand, a fleet's live counts (via
 * {@link counts}) or caller-supplied cells (via {@link stats}), and a
 * connection state. It spans the whole window, above the rails.
 *
 * Presentational only: every cell is derived from plain inputs, never an
 * injected query. `stats`, given, renders in place of the count-derived lane
 * cells, for a caller with no fleet counts. The trailing
 * `[header-trailing]`-selected content projection is the composable slot future
 * header controls (an avatar menu, a pause toggle) slot into without this
 * component knowing about either. All color comes from the design-token layer,
 * never hard-coded hex.
 *
 * Collapses in tiers as it narrows, driven by `@container`
 * queries on the header's own inline size rather than the viewport's: it is
 * mounted over different layouts, so it must react to the width it actually
 * has. `board-header.css` owns the tiers and breakpoints.
 *
 * That guarantee only covers what *this* component owns. A consumer projecting
 * more than a menu into `[header-trailing]` owns both collapsing
 * its own controls and deciding which of them truncates, and can do both: the
 * query container is **named**, so a consumer writes
 * `@container board-header (max-width: …)` against it in its own styles, where
 * view encapsulation reaches the nodes it declared, and it pins `flex` on those
 * same nodes to steer where the cluster's shrink lands. See `app-panel-layout.ts`.
 */
@Component({
  selector: 'fleet-board-header',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [BrandMark],
  templateUrl: './board-header.html',
  styleUrl: './board-header.css',
})
export class BoardHeader {
  protected readonly formatCost = formatCost;

  /** Which half of the product this header tops. */
  readonly productRole = input<ProductRole>('hub');

  /** Names the header whatever its width leaves visible. */
  protected readonly label = computed(() => productLabel(this.productRole()));

  /** A short connection/health status shown in the header (e.g. `ok`, `offline`). */
  readonly connection = input('—');

  /** `bar` is the top bar beside a sidebar that carries the brand: it drops the brand block, takes the flat `--chrome`
   * fill, and collapses on its own tiers, since without the brand its floor sits far narrower. */
  readonly variant = input<'default' | 'bar'>('default');

  /** The connection cell's label — `Hub` for the hub board, `Runner` for the
   * runner's local panel. */
  readonly connectionLabel = input('Hub');

  /** The flags the connected server's operator overrode — non-empty shows a quiet marker in the connection cell, its
   * tooltip naming them. */
  readonly overridden = input<readonly string[]>([]);

  /** The marker's tooltip: the overridden flags, by name. */
  protected readonly overriddenTitle = computed(() => `Flags overridden on this server: ${this.overridden().join(', ')}`);

  /** The brand block's subtitle line — the hub board names the tenant it is in here. A long one truncates, its full
   * text on hover, so it never widens the brand past the room the stat strip gives up. */
  readonly tagline = input('hub · mission control');

  /** The all-time fleet counts the lane cells fold from — the hub's usage; ignored
   * once {@link stats} is given. `null` before the read resolves, when the cells are
   * withheld rather than shown as a misleading zero. */
  readonly counts = input<LaneCounts | null>(null);

  /** The fleet-wide spend-since read, or `null` before the first read
   * resolves — the cell withholds itself rather than show a misleading `$0.00`. */
  readonly spendToday = input<HeaderSpend | null>(null);

  /** The fleet-wide spend-yesterday read — `[yesterday-midnight,
   * today-midnight)`, or `null` before the first read resolves (withheld the same
   * way as {@link spendToday}) and whenever none is supplied. */
  readonly spendYesterday = input<HeaderSpend | null>(null);

  /** Explicit stat cells — when given, these render in place of
   * {@link chunkStats} below, opaque to this component. `null` falls through to
   * the chunk-derived lane cells. */
  readonly stats = input<readonly StatCell[] | null>(null);

  /**
   * The live fleet counts, left → right: the whole fleet, then the board's
   * columns in order, with the human-attention lanes combined.
   *
   * Every count is folded through {@link laneCounts}; `chunk-lanes` owns where a
   * status belongs.
   */
  protected readonly chunkStats = computed<readonly StatCell[]>(() => {
    const counts = this.counts();
    if (counts === null) return [];
    const perLane = laneCounts(counts);
    return [
      { key: 'total', label: 'Chunks', value: counts.total },
      ...LANE_COLUMNS.map((column) => ({
        key: column.key,
        label: column.headerLabel,
        value: columnCount(column, perLane),
      })),
    ];
  });

  /** The cells the template renders — {@link stats} when the caller supplied one,
   * else {@link chunkStats}. */
  protected readonly cells = computed<readonly StatCell[]>(() => this.stats() ?? this.chunkStats());

  /** Today's and yesterday's spend cells, folded into one list the
   * template renders with a single `@for` — see {@link SpendCellView}. */
  protected readonly spendCells = computed<readonly SpendCellView[]>(() => [
    { key: 'today', label: 'TODAY', testid: 'spend-today', valueTestid: 'spend-today-value', spend: this.spendToday() },
    {
      key: 'yesterday',
      label: 'YESTERDAY',
      testid: 'spend-yesterday',
      valueTestid: 'spend-yesterday-value',
      spend: this.spendYesterday(),
    },
  ]);
}

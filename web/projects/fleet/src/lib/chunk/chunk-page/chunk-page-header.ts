import { ChangeDetectionStrategy, Component, computed, input } from '@angular/core';

import type { ChunkDetail, ChunkRoute, ChunkWorkRef } from './chunk-detail.model';
import { ChunkUrgency } from '../chunk-detail/chunk-urgency';
import { ChunkActionsMenu, type ChunkActionsDetail } from '../chunk-detail/chunk-actions-menu';
import type { ChunkControl } from '../chunk-detail/chunk-control';
import { MarkedNames } from '../../core/marks/marked-names';
import { type NamePart, namePartsText } from '../../core/marks/name-part';
import { injectRunnerHostNames, runnerDisplayParts, runnerTitle } from '../../core/runner-display-name';
import { KitDotJoin, KitJoinPart } from '../../kit/kit-dot-join';
import { KitSwatch } from '../../kit/kit-swatch';
import { toneColor } from '../../kit/kit-badge';
import type { Tone } from '../../kit/tone';
import { KitRef } from '../../kit/kit-ref';
import { WorkRefLink } from '../work-ref-link/work-ref-link';

/**
 * The chunk-detail-page identity header — the chunk's own id beside its
 * derived-status badge. Presentational, no injection: an input for the id,
 * the status text, and the {@link Tone} it colors the badge by.
 *
 * Renders the **full** `ch_…` id, not `compactRef`'s short form
 * (`compact-ref.ts`). That id is a single unbroken token, so `.chunk-id` allows a
 * mid-token break (`overflow-wrap: anywhere`, with `min-width: 0` so the flex
 * item can shrink) rather than widening a phone-width page.
 */
@Component({
  selector: 'fleet-chunk-page-header',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [ChunkUrgency, KitDotJoin, KitJoinPart, WorkRefLink, KitSwatch, ChunkActionsMenu, KitRef, MarkedNames],
  templateUrl: './chunk-page-header.html',
  styleUrl: './chunk-page-header.css',
})
export class ChunkPageHeader {
  /** The chunk's full `ch_…` id — never `compactRef`'d here. */
  readonly chunkId = input.required<string>();

  /** The chunk's current status, rendered verbatim on the badge. */
  readonly status = input.required<string>();

  /** The derived {@link Tone} the status text colors by — resolved by the caller
   * before this component ever sees the status (`bzh:frontend-formatters`). */
  readonly tone = input.required<Tone>();

  /** The work items this chunk serves, rendered first on the line. */
  readonly pointers = input<readonly ChunkWorkRef[]>([]);

  /** The chunk's project name, leading the line; `null` omits the project fact. */
  readonly projectName = input<string | null>(null);

  /** The project's swatch color; `null` draws the name alone. */
  readonly projectColor = input<string | null>(null);

  /** The chunk's live route, or `null` while no runner holds it. */
  readonly route = input<ChunkRoute | null>(null);

  /** Each runner's host name by runner id — empty where the app provides no registry,
   * so the runner keeps the compact-id form. */
  private readonly runnerHosts = injectRunnerHostNames();

  /** The runner holding the route as `host/runner`, or `null` while none does. */
  protected readonly claimantParts = computed<readonly NamePart[] | null>(() => {
    const route = this.route();
    return route ? runnerDisplayParts(route.runner_id, route.runner_name, this.runnerHosts().get(route.runner_id)) : null;
  });

  /** {@link claimantParts} in words, for the ⋮ menu's own copy. */
  protected readonly claimant = computed<string | null>(() => {
    const parts = this.claimantParts();
    return parts && namePartsText(parts);
  });

  protected readonly claimantTitle = computed<string | null>(() => {
    const route = this.route();
    return route ? runnerTitle(route.runner_id, route.runner_name, this.runnerHosts().get(route.runner_id)) : null;
  });

  /** The status text's own color, resolved off {@link tone} (`kit-badge.ts` owns the
   * mapping). */
  protected readonly statusColor = computed<string>(() => toneColor(this.tone()));

  /** The chunk aggregate the actions menu gates on; `null` hides the menu. */
  readonly detail = input<(ChunkActionsDetail & Pick<ChunkDetail, 'terminal' | 'urgency'>) | null>(null);

  /** The daemon's chunk-control port behind the ⋮ menu; `null` hides the menu. */
  readonly control = input<ChunkControl | null>(null);

  /** Run once the hub confirms a delete from the ⋮ menu. */
  readonly afterDelete = input<() => void>(() => undefined);
}

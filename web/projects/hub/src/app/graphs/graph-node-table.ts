import { MarkedName, openWord } from 'fleet/core';
import { ChangeDetectionStrategy, Component, input } from '@angular/core';

import { KitBadge } from 'fleet/kit';
import { executorLabel, listOrDash, retriesLabel, shellDestinations } from './graph-node';
import type { GraphEdge, GraphNode } from './graph.domain';

/**
 * The graph detail's node table (executor with session or shell checks, judged-by,
 * retries, inline checks or destinations, produces). Presentational
 * only: `nodes`/`entryNodeId` are plain inputs, no query/mutation injection
 * (`bzh:frontend-container-presentational`).
 *
 * The entry marker is `fleet-kit-badge`'s `soft` pill (`bzh:frontend-kit-floor`),
 * its tone chosen for color.
 */
@Component({
  selector: 'app-graph-node-table',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitBadge, MarkedName],
  templateUrl: './graph-node-table.html',
  styleUrl: './graph-node-table.css',
})
export class GraphNodeTable {
  readonly nodes = input.required<readonly GraphNode[]>();
  readonly edges = input<readonly GraphEdge[]>([]);
  readonly entryNodeId = input.required<string>();

  protected readonly retriesLabel = retriesLabel;
  protected readonly executorLabel = executorLabel;
  protected readonly shellDestinations = shellDestinations;
  protected readonly listOrDash = listOrDash;
  protected readonly openWord = openWord;
}

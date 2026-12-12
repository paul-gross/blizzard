import { openWord } from 'fleet/core';
import { ChangeDetectionStrategy, Component, input } from '@angular/core';

import { META_FIRST_LINE_Y, META_LINE_HEIGHT } from './graph-box-sizing';
import type { LaidOutNode } from './graph-layout';

/**
 * One node's SVG shape. An attribute-selector component (`g[appGraphDiagramNode]`)
 * so it renders as a plain `<g>` inside the parent's `<svg>`, no wrapping element.
 * Purely presentational: `selected`/`incident` are booleans the parent derives from
 * `graph-diagram-selection.ts`; the click listener stays on the parent's usage site
 * (`(click)` on a native host element needs no component involvement), so this
 * component owns drawing only, never selection logic.
 */
@Component({
  selector: 'g[appGraphDiagramNode]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: {
    'data-testid': 'graph-diagram-node',
    '[attr.data-node-id]': 'node().id',
    '[attr.data-selected]': "selected() ? 'true' : null",
    '[attr.data-incident]': "incident() ? 'true' : null",
    '[class.exec-hub]': "node().executor === 'hub'",
    '[class.exec-runner]': "node().executor === 'runner'",
    '[class.exec-shell]': "node().executor === 'runner' && node().mode === 'shell'",
    '[class.selected]': 'selected()',
    '[class.incident]': 'incident()',
  },
  templateUrl: './graph-diagram-node-shape.html',
  styleUrl: './graph-diagram-node-shape.css',
})
export class GraphDiagramNodeShape {
  readonly node = input.required<LaidOutNode>();
  readonly selected = input(false);
  readonly incident = input(false);

  /** The executor badge's text — an executor this build does not know reads raw. */
  protected executorLabel(): string {
    return openWord(this.node().executor).toUpperCase();
  }

  /** Baseline y of the node's `index`-th wrapped meta line — the same step
   * `graph-layout.ts` grew the box height by, so the lines land inside it. */
  protected metaLineY(index: number): number {
    return this.node().y + META_FIRST_LINE_Y + index * META_LINE_HEIGHT;
  }
}

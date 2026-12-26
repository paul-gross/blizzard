import { FLEET_MARKS } from 'fleet/core';
import { KitMark } from 'fleet/kit';
import { ChangeDetectionStrategy, Component, InjectionToken, computed, inject, input, output } from '@angular/core';

import { type DiagramSelection, endpointNodeIds, incidentEdgeIds } from './graph-diagram-selection';
import { GraphDiagramMigration } from './graph-diagram-migration';
import { GraphDiagramNodeShape } from './graph-diagram-node-shape';
import { GraphDiagramStart } from './graph-diagram-start';
import { type LaidOutEdge, type LaidOutSelfLoop, type LayoutOutcome, layoutGraph } from './graph-layout';
import { type TextMeasurer } from './graph-box-sizing';
import { GRAPH_TEXT_MEASURER } from './graph-text-measurer';
import type { Graph } from './graph.domain';

/** Layout seam: defaults to the real dagre-backed {@link layoutGraph}, overridable
 * in tests so `graph-diagram.spec.ts` can render from a canned {@link LayoutOutcome}
 * without depending on dagre's actual coordinates (mirrors the `EVENT_SOURCE_FACTORY`
 * injectable-seam pattern already used for SSE, `sse.service.ts`). */
export const GRAPH_LAYOUT = new InjectionToken<(graph: Graph, measure: TextMeasurer) => LayoutOutcome>(
  'fleet.GRAPH_LAYOUT',
  { providedIn: 'root', factory: () => layoutGraph },
);

/**
 * The graph diagram — a static SVG DAG rendered from one immutable `Graph`,
 * Layout runs once per input graph via `computed()` — no live re-layout, no
 * pan/zoom; horizontal overflow scrolls in `.diagram-scroll`;
 * a layout failure or degenerate graph (see {@link layoutGraph}) shows an
 * unobtrusive notice instead of the diagram, never a broken page.
 *
 * The `.node-name` / `.node-badge` / `.node-meta` / `.edge-label` rules below are
 * mirrored — size, weight, family and tracking — by `graph-text-measurer.ts`, which
 * sizes every box around them. Change the two together or boxes size to type this
 * component does not draw.
 *
 * Colors are CSS classes bound to `tokens.css` role and `--viz-graph-*` tokens,
 * never baked into SVG attributes, so a
 * theme switch re-styles without recomputing layout.
 *
 * Selectable and **fully controlled**: `selection` in, `selectionChange` out. Each
 * edge and self-loop carries an invisible companion `.edge-hit` path (same `d`, a
 * fat transparent stroke, `pointer-events: stroke`) so a click registers near the
 * curve rather than only exactly on its 2px visible stroke; the visible path is
 * `pointer-events: none` so it never steals the hit. The `<svg>` root's own click
 * clears the selection — every node/edge click stops propagation before it gets
 * there.
 *
 * The `<svg>` keeps `role="img"` and its click targets are a pointer affordance only —
 * pinned by `graph-diagram.spec.ts`'s "keeps the svg an image with no focusable
 * descendant".
 */
@Component({
  selector: 'app-graph-diagram',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitMark, GraphDiagramNodeShape, GraphDiagramStart, GraphDiagramMigration],
  templateUrl: './graph-diagram.html',
  styleUrl: './graph-diagram.css',
})
export class GraphDiagram {
  /** The already-fetched graph to render — no re-fetch here (`bzh:generated-client`);
   * `graph-detail.ts` passes in the same `Graph` its structured table already
   * holds. */
  private readonly marks = inject(FLEET_MARKS);
  protected readonly doneMark = computed(() => {
    const mark = this.marks().done.get(this.graph().graphId);
    return mark?.emoji || mark?.iconUrl ? mark : null;
  });
  readonly graph = input.required<Graph>();

  /** The current selection, fully controlled by the parent — this component never
   * mutates its own copy, only renders whichever selection it is handed. */
  readonly selection = input<DiagramSelection | null>(null);
  /** Emits what the user clicked: a node, an edge (or self-loop), or `null` on an
   * empty-canvas click. The parent owns applying it back via `selection`. */
  readonly selectionChange = output<DiagramSelection | null>();

  private readonly layoutFn = inject(GRAPH_LAYOUT);
  private readonly measure = inject(GRAPH_TEXT_MEASURER);

  protected readonly outcome = computed<LayoutOutcome>(() => this.layoutFn(this.graph(), this.measure));

  protected isNodeSelected(nodeId: string): boolean {
    const s = this.selection();
    return s !== null && s.kind === 'node' && s.nodeId === nodeId;
  }

  /** Whether `nodeId` is an endpoint of the currently selected edge. */
  protected isNodeIncident(nodeId: string): boolean {
    return endpointNodeIds(this.selection()).includes(nodeId);
  }

  protected isEdgeSelected(edgeId: string): boolean {
    const s = this.selection();
    return s !== null && s.kind === 'edge' && s.edgeId === edgeId;
  }

  /** Whether `edgeId` (or self-loop id) is incident to the currently selected node. */
  protected isEdgeIncident(edgeId: string): boolean {
    const s = this.selection();
    if (s === null || s.kind !== 'node') return false;
    const o = this.outcome();
    if (!o.ok) return false;
    return incidentEdgeIds(o.graph, s.nodeId).includes(edgeId);
  }

  protected selectNode(nodeId: string, event: MouseEvent): void {
    event.stopPropagation();
    this.selectionChange.emit({ kind: 'node', nodeId });
  }

  protected selectEdge(edge: LaidOutEdge, event: MouseEvent): void {
    event.stopPropagation();
    this.selectionChange.emit({
      kind: 'edge',
      edgeId: edge.id,
      fromNodeId: edge.fromNodeId,
      target: edge.target,
      choiceId: edge.choiceId,
      edgeKind: edge.kind,
    });
  }

  /** A self-loop is a retry edge from a node to itself — its `kind` is always
   * `'retry'` by construction ({@link resolveEdges} in `graph-layout.ts`), so unlike
   * {@link selectEdge} there is no `kind` field on {@link LaidOutSelfLoop} to read. */
  protected selectSelfLoop(loop: LaidOutSelfLoop, event: MouseEvent): void {
    event.stopPropagation();
    this.selectionChange.emit({
      kind: 'edge',
      edgeId: loop.id,
      fromNodeId: loop.nodeId,
      target: { kind: 'node', nodeId: loop.nodeId },
      choiceId: loop.choiceId,
      edgeKind: 'retry',
    });
  }

  protected clearSelection(): void {
    this.selectionChange.emit(null);
  }
}

import { ChangeDetectionStrategy, Component, computed, input, type TemplateRef } from '@angular/core';

import { MarkedName, unlisted, openWord } from 'fleet/core';
import { KitFactList, type KitFact, KitPanel, KitProseBlock } from 'fleet/kit';
import {
  type DiagramSelection,
  type ResolvedChoiceSelection,
  resolveSelectedChoice,
  resolveSelectedNode,
} from './graph-diagram-selection';
import { type IncomingAddendum, incomingAddenda } from './graph-incoming-addenda';
import type { EdgeTarget } from './graph-edge-target';
import { actionArgsLabel, executorLabel, listOrDash, retriesLabel, shellDestinations } from './graph-node';
import { type Graph, type GraphNode } from './graph.domain';

/**
 * The diagram's detail pane — the selected node's full `GraphNode` (including
 * `prompt`/`judgementPrompt` and every inbound edge's `promptAddendum`), the selected edge's choice
 * (including its `promptAddendum`), or a neutral hint when nothing is
 * selected. Presentational only: `graph`/`selection` are plain inputs, resolved
 * against `graph-diagram-selection.ts`'s pure resolvers
 * (`bzh:frontend-container-presentational`). Chrome comes from `fleet/lib/kit/` (`bzh:frontend-kit-floor`):
 * the fact grid is `fleet-kit-fact-list`, and every block of agent-facing prose —
 * a node's prompt, its inbound addenda, a choice's description, an edge's prompt
 * addendum — is `fleet-kit-prose-block`. A choice's description is prose
 * a person wrote for an agent, like a node's prompt.
 */
@Component({
  selector: 'app-graph-diagram-detail',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [KitPanel, KitFactList, KitProseBlock, MarkedName],
  templateUrl: './graph-diagram-detail.html',
  styleUrl: './graph-diagram-detail.css',
})
export class GraphDiagramDetail {
  readonly graph = input.required<Graph>();
  readonly selection = input<DiagramSelection | null>(null);

  protected readonly selectedNode = computed<GraphNode | null>(() => resolveSelectedNode(this.graph(), this.selection()));
  protected readonly selectedChoice = computed(() => resolveSelectedChoice(this.graph(), this.selection()));

  /** Every inbound edge's `promptAddendum` for the selected node — empty when
   * nothing is selected, the selection is an edge, or the node has no inbound
   * addenda at all. */
  protected readonly incomingAddenda = computed<readonly IncomingAddendum[]>(() => {
    const node = this.selectedNode();
    return node ? incomingAddenda(this.graph(), node) : [];
  });

  protected nodeName(nodeId: string): string {
    return this.graph().nodes.find((n) => n.nodeId === nodeId)?.name ?? nodeId;
  }

  /** The selected edge's target, rendered for the "Target" row: a node's name, the
   * reserved `done` terminal, or the target graph's name for a migration edge. */
  protected targetLabel(target: EdgeTarget): string {
    const kind = target.kind;
    switch (kind) {
      case 'node':
        return this.nodeName(target.nodeId);
      case 'done':
        return 'done';
      case 'graph':
        return target.targetGraph;
      default:
        return unlisted(kind);
    }
  }

  /** The id of the node an edge reaches; `null` where it reaches none in this graph. */
  protected targetNodeId(target: EdgeTarget): string | null {
    return target.kind === 'node' ? target.nodeId : null;
  }

  /** The selected node's record as an aligned fact grid (`fleet-kit-fact-list`) — every row plain text but its name,
   * which `name` draws with the node's mark. */
  protected nodeFactRows(node: GraphNode, name: TemplateRef<unknown>): readonly KitFact[] {
    // Only a hub node naming an action shows it, with what its `with:` passes.
    const action: readonly KitFact[] = node.action
      ? [
          { label: 'Action', value: node.action, testid: 'graph-diagram-detail-action' },
          { label: 'With', value: actionArgsLabel(node), testid: 'graph-diagram-detail-action-args' },
        ]
      : [];
    return [
      { label: 'Node', template: name },
      { label: 'Executor', value: executorLabel(node) },
      ...action,
      { label: 'Judged by', value: openWord(node.judgedBy) },
      { label: 'Retries', value: retriesLabel(node) },
      node.mode === 'shell'
        ? { label: 'Destinations', value: listOrDash(shellDestinations(node, this.graph().edges)) }
        : { label: 'Checks', value: listOrDash(node.checks) },
      { label: 'Produces', value: listOrDash(node.produces) },
    ];
  }

  /** The selected edge's choice as an aligned fact grid — `Target` carries a
   * `testid` so specs can read the resolved target directly. `source` and `target` draw each end with its mark. */
  protected edgeFactRows(choice: ResolvedChoiceSelection, source: TemplateRef<unknown>, target: TemplateRef<unknown>): readonly KitFact[] {
    return [
      { label: 'Choice', value: choice.name },
      { label: 'Source', template: source },
      { label: 'Target', template: target, testid: 'graph-diagram-detail-target' },
      { label: 'Kind', value: choice.edgeKind },
    ];
  }
}

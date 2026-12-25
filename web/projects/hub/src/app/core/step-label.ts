import { stepLabel } from 'fleet/chunk-card';
import { type NamePart, namePart } from 'fleet/core';

/** What a step line names: the graph and node a chunk stands on. */
interface StepRef {
  readonly status: string;
  readonly graphId: string | null;
  readonly graphName: string | null | undefined;
  readonly nodeId: string | null;
  /** The node's name, or its raw id where it has none. */
  readonly node: string;
}

/** The mark identifies the graph end; its fallback text follows the surface's original step line. */
export function graphStepParts(step: StepRef, surface: 'board' | 'glance' | 'delivery'): readonly NamePart[] {
  const { status, graphId, graphName, nodeId, node } = step;
  if (status === 'stopped' && surface === 'board') return [namePart('stopped', graphId, stepLabel(status, node))];
  // Glance marks the stop separately, alongside the last node.
  const original = namePart('node', nodeId, node);
  const part = graphId && (status === 'done' || (status === 'stopped' && surface === 'delivery'))
    ? { ...namePart(status, graphId, node), fallback: original.of }
    : original;
  return graphName && node ? [namePart('graph', graphId, graphName), { text: '/' }, part] : [part];
}

/** The separator between a card's step and its holding runner — the mobile card's own glyph. */
export const STEP_RUNNER_SEP = ' · ';

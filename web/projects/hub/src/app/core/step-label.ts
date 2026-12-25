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

/** A step naming its graph — `adv-dwf/build` — or the bare node when the graph's name is unknown. */
export function graphStepParts(step: StepRef): readonly NamePart[] {
  if (step.status === 'stopped') return [namePart('stopped', step.graphId, stepLabel(step.status, step.node))];
  return graphNodeParts(step);
}

/** Glance shows the last node and the stop separately. */
export function graphNodeParts(step: StepRef): readonly NamePart[] {
  const node = step.status === 'done' ? namePart('done', step.graphId, stepLabel(step.status, step.node)) : namePart('node', step.nodeId, step.node);
  return step.graphName ? [namePart('graph', step.graphId, step.graphName), { text: '/' }, node] : [node];
}

/** The separator between a card's step and its holding runner — the mobile card's own glyph. */
export const STEP_RUNNER_SEP = ' · ';

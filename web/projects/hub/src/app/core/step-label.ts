import { type NamePart, namePart } from 'fleet/core';

/** What a step line names: the graph and node a chunk stands on. */
interface StepRef {
  readonly graphId: string | null;
  readonly graphName: string | null | undefined;
  readonly nodeId: string | null;
  /** The node's name, or its raw id where it has none. */
  readonly node: string;
}

/** A step naming its graph — `adv-dwf/build` — or the bare node when the graph's name is unknown. A status word
 * standing in the node's place (`stopped`) stays bare, and names neither. */
export function graphStepParts(step: StepRef, label: string = step.node): readonly NamePart[] {
  if (label !== step.node) return [{ text: label }];
  const node = namePart('node', step.nodeId, step.node);
  return step.graphName ? [namePart('graph', step.graphId, step.graphName), { text: '/' }, node] : [node];
}

/** The separator between a card's step and its holding runner — the mobile card's own glyph. */
export const STEP_RUNNER_SEP = ' · ';

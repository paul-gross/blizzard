import { describe, expect, it } from 'vitest';

import { namePartsText } from 'fleet/core';
import { graphStepParts } from './step-label';

const STEP = { status: 'running', graphId: 'gr_1', graphName: 'adv-dwf', nodeId: 'nd_1', node: 'build' };

describe('graphStepParts', () => {
  it('names the graph and the node, each by its own id', () => {
    expect(graphStepParts(STEP)).toEqual([
      { text: 'adv-dwf', of: { owner: 'graph', id: 'gr_1' } },
      { text: '/' },
      { text: 'build', of: { owner: 'node', id: 'nd_1' } },
    ]);
  });

  it('names the node alone until the graph is named', () => {
    for (const graphName of [null, undefined, '']) expect(namePartsText(graphStepParts({ ...STEP, graphName }))).toBe('build');
  });

  it('distinguishes a node named stopped from the two graph ends', () => {
    const step = { ...STEP, node: 'stopped' };
    expect(graphStepParts(step).at(-1)?.of).toEqual({ owner: 'node', id: 'nd_1' });
    expect(graphStepParts({ ...step, status: 'stopped' })).toEqual([{ text: 'stopped', of: { owner: 'stopped', id: 'gr_1' } }]);
    expect(graphStepParts({ ...step, status: 'done' }).at(-1)?.of).toEqual({ owner: 'done', id: 'gr_1' });
  });
});

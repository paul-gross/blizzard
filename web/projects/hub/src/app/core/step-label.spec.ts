import { describe, expect, it } from 'vitest';

import { namePartsText } from 'fleet/core';
import { graphStepParts } from './step-label';

const STEP = { graphId: 'gr_1', graphName: 'adv-dwf', nodeId: 'nd_1', node: 'build' };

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

  it('leaves a status word standing in for the node bare', () => {
    expect(graphStepParts(STEP, 'stopped')).toEqual([{ text: 'stopped' }]);
    expect(namePartsText(graphStepParts(STEP, 'build'))).toBe('adv-dwf/build');
  });
});

import { describe, expect, it } from 'vitest';

import { namePartsText } from 'fleet/core';
import { graphStepParts } from './step-label';

const STEP = { status: 'running', graphId: 'gr_1', graphName: 'adv-dwf', nodeId: 'nd_1', node: 'build' };

describe('graphStepParts', () => {
  it('names the graph and the node, each by its own id', () => {
    expect(graphStepParts(STEP, 'board')).toEqual([
      { text: 'adv-dwf', of: { owner: 'graph', id: 'gr_1' } },
      { text: '/' },
      { text: 'build', of: { owner: 'node', id: 'nd_1' } },
    ]);
  });

  it('names the node alone until the graph is named', () => {
    for (const graphName of [null, undefined, '']) expect(namePartsText(graphStepParts({ ...STEP, graphName }, 'board'))).toBe('build');
  });

  it('keeps the last node text for manual completion while marking the graph end', () => {
    for (const surface of ['board', 'glance', 'delivery'] as const) {
      const parts = graphStepParts({ ...STEP, status: 'done' }, surface);
      expect(namePartsText(parts)).toBe('adv-dwf/build');
      expect(parts.at(-1)?.of).toEqual({ owner: 'done', id: 'gr_1' });
    }
    expect(graphStepParts({ ...STEP, status: 'stopped' }, 'glance')).toEqual(graphStepParts(STEP, 'glance'));
  });

  it('distinguishes a node named stopped from the two graph ends', () => {
    const step = { ...STEP, node: 'stopped' };
    expect(graphStepParts(step, 'board').at(-1)?.of).toEqual({ owner: 'node', id: 'nd_1' });
    const stopped = graphStepParts({ ...step, status: 'stopped' }, 'board');
    expect(namePartsText(stopped)).toBe('adv-dwf/stopped');
    expect(stopped.at(-1)?.of).toEqual({ owner: 'stopped', id: 'gr_1' });
    expect(graphStepParts({ ...step, status: 'done' }, 'board').at(-1)?.of).toEqual({ owner: 'done', id: 'gr_1' });
  });
});

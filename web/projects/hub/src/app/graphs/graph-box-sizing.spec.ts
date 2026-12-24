import { MARK_SLOT, nodeBox } from './graph-box-sizing';
import { graphNode } from './graph.builders';

describe('nodeBox', () => {
  it('widens a marked node by the slot its mark takes', () => {
    const node = graphNode({ name: 'a-node-named-past-the-minimum-width' });
    const measure = (text: string) => text.length * 8;
    expect(nodeBox({ ...node, marked: true }, measure).width).toBe(nodeBox(node, measure).width + MARK_SLOT);
  });
});

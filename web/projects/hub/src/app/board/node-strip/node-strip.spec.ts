import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { settle } from 'fleet/testing';
import { NodeStrip } from './node-strip';
import type { BlockState, NodeBlock } from './node-strip.model';

/** `n` nodes, each in the state `states` names at its index, else unvisited. */
const progress = (n: number, states: readonly BlockState[] = []): NodeBlock[] =>
  Array.from({ length: n }, (_, i) => ({ nodeId: `nd_n${i}`, name: `n${i}`, state: states[i] === 'unknown' ? { kind: 'unknown', raw: 'unknown' } : states[i] ?? 'unvisited' }));

describe('NodeStrip', () => {
  beforeEach(() => TestBed.configureTestingModule({ imports: [NodeStrip], providers: [provideZonelessChangeDetection()] }));

  async function render(blocks: readonly NodeBlock[]) {
    const fixture = TestBed.createComponent(NodeStrip);
    fixture.componentRef.setInput('progress', blocks);
    await settle(fixture);
    return fixture.nativeElement as HTMLElement;
  }

  const blocks = (el: HTMLElement) => [...el.querySelectorAll<HTMLElement>('.block')];

  it('draws a block per node in the order handed in, each in its state', async () => {
    const el = await render(progress(4, ['current', 'failed']));

    expect(el.querySelector('[data-testid="node-strip"]')?.getAttribute('aria-label')).toBe('Graph progress');
    expect(blocks(el).map((block) => block.getAttribute('data-state'))).toEqual(['current', 'failed', 'unvisited', 'unvisited']);
    expect(blocks(el)[1].title).toBe('n1 · failed');
  });

  it('colours every state by executor and names the executor even on failure', async () => {
    const states = ['unvisited', 'current', 'passed', 'failed'] as const;
    const el = await render((['hub', 'runner'] as const).flatMap((executor) =>
      states.map((state) => ({ nodeId: `${executor}-${state}`, name: 'step', executor, state })),
    ));
    const drawn = blocks(el);
    expect(drawn.map((block) => block.style.getPropertyValue('--block-fill'))).toEqual([
      'var(--viz-graph-exec-hub-unvisited)', 'var(--viz-graph-exec-hub-current)', 'var(--viz-graph-exec-hub-passed)', 'var(--red)',
      '', 'var(--cyan)', 'var(--green)', 'var(--red)',
    ]);
    expect(drawn.slice(0, 4).map((block) => block.style.getPropertyValue('--block-edge'))).toEqual([
      'var(--viz-graph-exec-hub-unvisited)', 'var(--viz-graph-exec-hub-current)', 'var(--viz-graph-exec-hub-passed)', 'var(--red-dim)',
    ]);
    expect(drawn[1].classList).toContain('hub');
    expect(drawn[5].classList).not.toContain('hub');
    expect(drawn[3].title).toBe('step · failed · hub');
    expect(drawn[5].title).toBe('step · current · runner');
  });

  it('keeps the runner palette for missing and unknown executors', async () => {
    const el = await render([
      { nodeId: 'a', name: 'build', state: 'current' },
      { nodeId: 'b', name: 'review', state: 'current', executor: { kind: 'unknown', raw: 'future' } },
    ]);
    expect(blocks(el).map((block) => block.style.getPropertyValue('--block-fill'))).toEqual(['var(--cyan)', 'var(--cyan)']);
    expect(blocks(el)[1].title).toBe('review · current · future');
  });

  it('draws a state this build does not know as unknown, never unvisited, keeping the raw state in the title', async () => {
    const el = await render([{ nodeId: 'nd_x', name: 'x', state: { kind: 'unknown', raw: 'newer' } }]);

    expect(blocks(el)[0].getAttribute('data-state')).toBe('unknown');
    expect(blocks(el)[0].title).toBe('x · newer');
  });

  it('breaks the strip into groups of ten, packing it dense past twenty', async () => {
    const el = await render(progress(25));

    expect([...el.querySelectorAll('.group')].map((group) => group.querySelectorAll('.block').length)).toEqual([10, 10, 5]);
    expect(el.classList).toContain('dense');
  });

  it('stays loose at twenty blocks', async () => {
    const el = await render(progress(20));

    expect(el.querySelectorAll('.group')).toHaveLength(2);
    expect(el.classList).not.toContain('dense');
  });

  it('draws nothing for a chunk with no progress', async () => {
    expect((await render([])).querySelector('[data-testid="node-strip"]')).toBeNull();
  });
});

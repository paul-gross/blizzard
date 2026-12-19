import { provideZonelessChangeDetection } from '@angular/core';
import { type ComponentFixture, TestBed } from '@angular/core/testing';
import { page } from 'vitest/browser';

import type { GraphNode, Graph } from './graph.domain';
import { GraphDiagram } from './graph-diagram';
import { GraphDiagramDetail } from './graph-diagram-detail';
import type { DiagramSelection } from './graph-diagram-selection';

/**
 * The diagram's text-measurer contract (`graph-text-measurer.ts`), in real Chromium:
 * every box the production canvas measurer sized fits the text the SVG actually drew.
 * The expected sizes are rebuilt from each `<text>`'s rendered advance width
 * (`getComputedTextLength()`), not from a canvas of the spec's own, which would only
 * prove Chromium's two measurers agree with each other. jsdom has no canvas backend,
 * so `web:unit-test` stubs the measurer and cannot make this claim.
 *
 * Mounts `GraphDiagram` with its production layout and measurer on two graphs written
 * here: a build/review/deliver shape whose `review` node's three-name `produces` list
 * wraps its meta line, and a graph of long node names with bare metas, so the name row,
 * not the meta row, sizes each box and the `name` and `badge` kinds are both bound.
 *
 * Proven able to fail by changing `.node-meta`'s font size in `graph-diagram-node-shape.css`
 * without changing the measurer: the boxes then no longer match the text drawn in them.
 *
 * Excluded from the default `ng test` run the same way every other
 * `*.shell-sweep.spec.ts` is — run it via `npm run shell-sweep`
 * (`web/scripts/shell-sweep.js`).
 */

// `graph-box-sizing.ts`'s box-sizing constants, mirrored so the spec rebuilds the sizes independently.
const NAME_PAD_L = 14;
const NAME_GAP = 10;
const BADGE_PAD_X = 6;
const BADGE_GAP_R = 8;
const META_PAD_X = 14;
const MIN_NODE_WIDTH = 150;
const LABEL_PAD_X = 7;
const BASE_NODE_HEIGHT = 60;
const META_LINE_HEIGHT = 15;
// SVG and canvas text measurement agree to a fraction of a pixel, not bit for bit; real defects are whole pixels off.
const SLACK = 1.5;

const NODE_DEFAULTS: Omit<GraphNode, 'nodeId' | 'name' | 'executor' | 'session' | 'judgedBy'> = {
  action: null,
  actionArgs: {},
  checks: [],
  choices: [],
  judgementPrompt: null,
  produces: [],
  prompt: null,
  retriesExhausted: null,
  retriesMax: null,
  sessionSource: null,
};

const GRAPH_DEFAULTS: Pick<Graph, 'retired' | 'sessions'> = {
  retired: false,
  sessions: [],
};

const EDGE_DEFAULTS = { promptAddendum: null, targetGraph: null, targetKind: 'node' } as const;

function choice(id: string, name: string) {
  return { choiceId: id, name, description: '' };
}

const DELIVERY: Graph = {
  ...GRAPH_DEFAULTS,
  graphId: 'gr_delivery',
  name: 'default-delivery',
  entryNodeId: 'n_build',
  nodes: [
    { ...NODE_DEFAULTS, nodeId: 'n_build', name: 'build', executor: 'runner', session: 'fresh', judgedBy: 'worker', retriesMax: 1, choices: [choice('c_pass', 'pass'), choice('c_retry', 'retry')] },
    {
      ...NODE_DEFAULTS,
      nodeId: 'n_review',
      name: 'review',
      executor: 'runner',
      session: 'resume',
      sessionSource: 'build',
      judgedBy: 'worker',
      retriesMax: 1,
      produces: [
        'review-findings',
        'review-summary',
        'review-transcript',
      ],
      choices: [choice('c_pass2', 'pass'), choice('c_fail', 'fail')],
    },
    { ...NODE_DEFAULTS, nodeId: 'n_deliver', name: 'deliver', executor: 'hub', session: 'fresh', judgedBy: 'worker', choices: [choice('c_landed', 'landed'), choice('c_conflict', 'conflict'), choice('c_failure', 'failure')] },
  ],
  edges: [
    { ...EDGE_DEFAULTS, fromNodeId: 'n_build', choiceId: 'c_pass', toNodeName: 'review' },
    { ...EDGE_DEFAULTS, fromNodeId: 'n_build', choiceId: 'c_retry', toNodeName: 'build' },
    { ...EDGE_DEFAULTS, fromNodeId: 'n_review', choiceId: 'c_pass2', toNodeName: 'deliver' },
    { ...EDGE_DEFAULTS, fromNodeId: 'n_review', choiceId: 'c_fail', toNodeName: 'build' },
    { ...EDGE_DEFAULTS, fromNodeId: 'n_deliver', choiceId: 'c_landed', toNodeName: 'done', targetKind: 'done' },
    { ...EDGE_DEFAULTS, fromNodeId: 'n_deliver', choiceId: 'c_conflict', toNodeName: 'build' },
    { ...EDGE_DEFAULTS, fromNodeId: 'n_deliver', choiceId: 'c_failure', toNodeName: 'done', targetKind: 'done' },
  ],
};

const LONG_RUNNER = 'a-deliberately-long-node-name-for-measurement';
const LONG_HUB = 'another-long-node-name-for-the-badge';

const NAME_BOUND: Graph = {
  ...GRAPH_DEFAULTS,
  graphId: 'gr_name_bound',
  name: 'name-row-bound-measurement',
  entryNodeId: 'n_long_runner',
  nodes: [
    { ...NODE_DEFAULTS, nodeId: 'n_long_runner', name: LONG_RUNNER, executor: 'runner', session: 'fresh', judgedBy: 'worker', choices: [choice('c_pass', 'pass')] },
    { ...NODE_DEFAULTS, nodeId: 'n_long_hub', name: LONG_HUB, executor: 'hub', session: 'fresh', judgedBy: 'worker', choices: [choice('c_landed', 'landed'), choice('c_failure', 'failure')] },
  ],
  edges: [
    { ...EDGE_DEFAULTS, fromNodeId: 'n_long_runner', choiceId: 'c_pass', toNodeName: LONG_HUB },
    { ...EDGE_DEFAULTS, fromNodeId: 'n_long_hub', choiceId: 'c_landed', toNodeName: 'done', targetKind: 'done' },
    { ...EDGE_DEFAULTS, fromNodeId: 'n_long_hub', choiceId: 'c_failure', toNodeName: 'done', targetKind: 'done' },
  ],
};

interface MeasuredNode {
  name: string;
  boxWidth: number;
  boxHeight: number;
  nameWidth: number;
  nameRight: number;
  badge: string;
  badgeWidth: number;
  badgeLeft: number;
  metas: { text: string; width: number; overhang: number }[];
}

/** The laid-out geometry beside what the browser rendered, read off the mounted SVG. */
function measure(root: HTMLElement): { nodes: MeasuredNode[]; labels: { text: string; width: number; boxWidth: number }[] } {
  const nodes: MeasuredNode[] = [];
  for (const g of root.querySelectorAll('[data-testid="graph-diagram-node"]')) {
    const box = g.querySelector<SVGGraphicsElement>('.node-box')!.getBBox();
    const name = g.querySelector<SVGTextElement>('text.node-name')!;
    const badge = g.querySelector<SVGTextElement>('text.node-badge')!;
    const nameBox = name.getBBox();
    nodes.push({
      name: name.textContent!.trim(),
      boxWidth: box.width,
      boxHeight: box.height,
      nameWidth: name.getComputedTextLength(),
      nameRight: nameBox.x + nameBox.width,
      badge: badge.textContent!.trim(),
      badgeWidth: badge.getComputedTextLength(),
      badgeLeft: badge.getBBox().x,
      metas: [...g.querySelectorAll<SVGTextElement>('text.node-meta')].map((t) => {
        const b = t.getBBox();
        return { text: t.textContent!, width: t.getComputedTextLength(), overhang: b.x + b.width - (box.x + box.width) };
      }),
    });
  }
  const labels = [];
  for (const group of root.querySelectorAll('[data-testid="graph-diagram-edge"], [data-testid="graph-diagram-self-loop"]')) {
    const text = group.querySelector<SVGTextElement>('text.edge-label');
    const bg = group.querySelector<SVGGraphicsElement>('rect.edge-label-bg');
    if (text && bg) labels.push({ text: text.textContent!.trim(), width: text.getComputedTextLength(), boxWidth: bg.getBBox().width });
  }
  return { nodes, labels };
}

const DETAIL_SELECTIONS: readonly { facts: string; selection: DiagramSelection }[] = [
  { facts: 'node', selection: { kind: 'node', nodeId: 'n_build' } },
  {
    facts: 'edge',
    selection: {
      kind: 'edge',
      edgeId: 'e_pass',
      fromNodeId: 'n_build',
      target: { kind: 'node', nodeId: 'n_review' },
      choiceId: 'c_pass',
      edgeKind: 'advance',
    },
  },
];

/** `token` as Chromium resolves it, so it compares with a computed color. */
function tokenColor(token: string): string {
  const probe = document.createElement('span');
  probe.style.color = `var(${token})`;
  document.body.appendChild(probe);
  const color = getComputedStyle(probe).color;
  probe.remove();
  return color;
}

async function mount(graph: Graph): Promise<HTMLElement> {
  return (await mountFixture(graph)).root;
}

async function mountFixture(graph: Graph): Promise<{ root: HTMLElement; fixture: ComponentFixture<GraphDiagram> }> {
  TestBed.resetTestingModule();
  await TestBed.configureTestingModule({
    imports: [GraphDiagram],
    providers: [provideZonelessChangeDetection()],
  }).compileComponents();
  const fixture = TestBed.createComponent(GraphDiagram);
  fixture.componentRef.setInput('graph', graph);
  await fixture.whenStable();
  const root = fixture.nativeElement as HTMLElement;
  document.body.appendChild(root);
  await page.viewport(1400, 900);
  return { root, fixture };
}

const nameRow = (node: MeasuredNode) => NAME_PAD_L + node.nameWidth + NAME_GAP + (node.badgeWidth + BADGE_PAD_X * 2) + BADGE_GAP_R;
const metaRow = (node: MeasuredNode) => Math.max(0, ...node.metas.map((meta) => META_PAD_X * 2 + meta.width));

describe('graph-diagram shell sweep (web:shell-sweep)', () => {
  it('sizes every node box, meta line and edge label to the text Chromium drew', async () => {
    let wrapped = false;
    let nameBound = 0;
    for (const graph of [DELIVERY, NAME_BOUND]) {
      const root = await mount(graph);
      try {
        expect(root.querySelector('[data-testid="graph-diagram-fallback"]'), `${graph.name}: fell back`).toBeNull();
        const geometry = measure(root);
        expect(geometry.nodes, `${graph.name}: every node drawn`).toHaveLength(graph.nodes.length);
        for (const node of geometry.nodes) {
          const where = `${graph.name}: node ${node.name}`;
          const expected = Math.max(MIN_NODE_WIDTH, Math.ceil(nameRow(node)), Math.ceil(metaRow(node)));
          expect(Math.abs(node.boxWidth - expected), `${where} is ${node.boxWidth}px wide, its text needs ${expected}px`).toBeLessThanOrEqual(SLACK);
          // Under-measuring the name or the badge drags the right-anchored badge into the name.
          expect(node.badgeLeft - node.nameRight, `${where} crowds its ${node.badge} badge`).toBeGreaterThanOrEqual(NAME_GAP + BADGE_PAD_X * 2 - SLACK);
          const expectedHeight = BASE_NODE_HEIGHT + Math.max(0, node.metas.length - 1) * META_LINE_HEIGHT;
          expect(Math.abs(node.boxHeight - expectedHeight), `${where} has ${node.metas.length} meta lines in a ${node.boxHeight}px box`).toBeLessThanOrEqual(SLACK);
          for (const meta of node.metas) expect(meta.overhang, `${where}: meta line ${meta.text} overflows its box`).toBeLessThanOrEqual(SLACK);
          if (nameRow(node) > Math.max(metaRow(node), MIN_NODE_WIDTH)) nameBound += 1;
          wrapped ||= node.metas.length > 1;
        }
        expect(geometry.labels.length, `${graph.name}: no edge label drawn`).toBeGreaterThan(0);
        for (const label of geometry.labels) {
          const expected = Math.ceil(label.width + LABEL_PAD_X * 2);
          expect(Math.abs(label.boxWidth - expected), `${graph.name}: label ${label.text} background is ${label.boxWidth}px, its text needs ${expected}px`).toBeLessThanOrEqual(SLACK);
        }
        if (graph === DELIVERY) {
          const metas = geometry.nodes.flatMap((node) => node.metas.map((meta) => meta.text));
          expect(metas.some((text) => text.startsWith('agent: resume:build')), 'a targeted resume renders its authored form').toBe(true);
        }
      } finally {
        root.remove();
      }
    }
    // Both sensitivities are load-bearing: a meta line wrapped, and the name row sized at least two boxes.
    expect(wrapped, 'no node wrapped its meta line').toBe(true);
    expect(nameBound, 'nodes sized by their name row').toBeGreaterThanOrEqual(2);
  });

  it('draws a selected node or edge in the selection role, its incident nodes and a retry in their own hues', async () => {
    const { root, fixture } = await mountFixture(DELIVERY);
    const drawn = (group: Element, part: string) => getComputedStyle(group.querySelector(part)!);
    const node = (id: string) => root.querySelector(`[data-testid="graph-diagram-node"][data-node-id="${id}"]`)!;
    const edges = () => [...root.querySelectorAll('[data-testid="graph-diagram-edge"], [data-testid="graph-diagram-self-loop"]')];
    const select = async (target: Element) => {
      target.dispatchEvent(new MouseEvent('click', { bubbles: true }));
      await fixture.whenStable();
    };
    fixture.componentInstance.selectionChange.subscribe((selection) => fixture.componentRef.setInput('selection', selection));
    try {
      for (const token of ['--viz-graph-retry', '--viz-graph-incident']) {
        expect(tokenColor(token), `${token} is the selection color`).not.toBe(tokenColor('--c-selected'));
      }
      const retry = edges().find((edge) => edge.querySelector('.edge-retry'))!;
      expect(drawn(retry, '.edge').stroke).toBe(tokenColor('--viz-graph-retry'));

      await select(node('n_build'));
      expect(drawn(node('n_build'), '.node-box').stroke).toBe(tokenColor('--c-selected'));

      for (const index of edges().keys()) {
        await select(edges()[index]);
        const edge = edges()[index];
        const where = edge.querySelector('.edge-label')?.textContent?.trim();
        expect(drawn(edge, '.edge').stroke, `${where}: line`).toBe(tokenColor('--c-selected'));
        expect(drawn(edge, '.edge-label').fill, `${where}: label`).toBe(tokenColor('--c-selected'));
        const marker = /#([\w-]+)/.exec(edge.querySelector('.edge')!.getAttribute('marker-end')!)![1];
        expect(getComputedStyle(root.querySelector(`#${marker} path`)!).fill, `${where}: arrowhead`).toBe(tokenColor('--c-selected'));
      }
      const incident = root.querySelector('[data-testid="graph-diagram-node"][data-incident="true"]')!;
      expect(drawn(incident, '.node-box').stroke).toBe(tokenColor('--viz-graph-incident'));
    } finally {
      fixture.destroy();
      root.remove();
    }
  });

  it("reads a selection's fact values as body text", async () => {
    TestBed.resetTestingModule();
    await TestBed.configureTestingModule({ imports: [GraphDiagramDetail], providers: [provideZonelessChangeDetection()] }).compileComponents();
    const fixture = TestBed.createComponent(GraphDiagramDetail);
    const root = document.body.appendChild(fixture.nativeElement as HTMLElement);
    try {
      fixture.componentRef.setInput('graph', DELIVERY);
      for (const { facts, selection } of DETAIL_SELECTIONS) {
        fixture.componentRef.setInput('selection', selection);
        await fixture.whenStable();
        const values = [...root.querySelectorAll(`[data-testid="graph-diagram-detail-${facts}-facts"] dd`)];
        expect(values.length, `${facts}: no fact drawn`).toBeGreaterThan(0);
        for (const value of values) expect(getComputedStyle(value).color, `${facts}: ${value.textContent?.trim()}`).toBe(tokenColor('--c-body'));
      }
    } finally {
      fixture.destroy();
      root.remove();
    }
  });
});

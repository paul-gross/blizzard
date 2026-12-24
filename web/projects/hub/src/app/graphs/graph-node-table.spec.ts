import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { FLEET_MARKS, NO_FLEET_MARKS } from 'fleet/core';

import type { GraphEdge, GraphNode } from './graph.domain';
import { GraphNodeTable } from './graph-node-table';

const NODE_DEFAULTS: Pick<GraphNode, 'action' | 'actionArgs' | 'checks' | 'choices' | 'judgementPrompt' | 'produces' | 'prompt' | 'retriesExhausted' | 'retriesMax' | 'sessionSource'> = {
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

const NODES: readonly GraphNode[] = [
  {
    ...NODE_DEFAULTS,
    nodeId: 'n_build',
    name: 'build',
    executor: 'runner',
    session: 'fresh',
    judgedBy: 'worker',
    checks: ['lint', 'test'],
    produces: ['branch'],
    retriesMax: 3,
    retriesExhausted: 'escalate',
    choices: [],
  },
  {
    ...NODE_DEFAULTS,
    nodeId: 'n_review',
    name: 'review',
    executor: 'runner',
    session: 'fresh',
    judgedBy: 'worker',
    choices: [],
  },
];

describe('GraphNodeTable', () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [GraphNodeTable],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
  });

  it('renders one row per node, retries, checks, and produces names (kind dropped)', async () => {
    const fixture = TestBed.createComponent(GraphNodeTable);
    fixture.componentRef.setInput('nodes', NODES);
    fixture.componentRef.setInput('entryNodeId', 'n_build');
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    const rows = el.querySelectorAll('[data-testid="graph-detail-node-row"]');
    expect(rows).toHaveLength(2);

    const buildRow = el.querySelector('[data-node-id="n_build"]') as HTMLElement;
    expect(buildRow.querySelector('[data-testid="graph-detail-entry-badge"]')).toBeTruthy();
    expect(buildRow.textContent).toContain('agent: fresh');
    expect(buildRow.textContent).toContain('3');
    expect(buildRow.textContent).toContain('escalate');
    expect(buildRow.textContent).toContain('lint, test');
    expect(buildRow.textContent).toContain('branch');

    const reviewRow = el.querySelector('[data-node-id="n_review"]') as HTMLElement;
    expect(reviewRow.querySelector('[data-testid="graph-detail-entry-badge"]')).toBeNull();
    expect(reviewRow.textContent).toContain('—');
  });

  it('shows named shell checks and both destinations instead of an agent session', async () => {
    const fixture = TestBed.createComponent(GraphNodeTable);
    const choices = ['pass', 'fail'].map((name) => ({ name, description: '', choiceId: `c_${name}` }));
    fixture.componentRef.setInput('nodes', [{ ...NODES[0], mode: 'shell', choices }] satisfies GraphNode[]);
    const edge = { fromNodeId: 'n_build', targetGraph: null, promptAddendum: null };
    fixture.componentRef.setInput('edges', [
      { ...edge, choiceId: 'c_pass', targetKind: 'node', toNodeName: 'review' },
      { ...edge, choiceId: 'c_fail', targetKind: 'escalate', toNodeName: '' },
    ] satisfies GraphEdge[]);
    fixture.componentRef.setInput('entryNodeId', 'n_build');
    await fixture.whenStable();
    const text = (fixture.nativeElement as HTMLElement).textContent;
    expect(text).toContain('shell: lint, test');
    expect(text).toContain('pass → review');
    expect(text).toContain('fail → escalate');
    expect(text).not.toContain('fresh');
  });

  it('includes the authored session in the executor label, including targeted resumes', async () => {
    const fixture = TestBed.createComponent(GraphNodeTable);
    fixture.componentRef.setInput('nodes', [
      { ...NODES[0], nodeId: 'n_targeted', session: 'resume', sessionSource: 'code' },
      { ...NODES[0], nodeId: 'n_bare', session: 'resume' },
      { ...NODES[0], nodeId: 'n_fresh', session: 'fresh' },
    ] satisfies readonly GraphNode[]);
    fixture.componentRef.setInput('entryNodeId', 'n_targeted');
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    const session = (nodeId: string) =>
      el.querySelector(`[data-node-id="${nodeId}"]`)?.querySelectorAll('td')[1]?.textContent?.trim();

    expect(session('n_targeted')).toBe('agent: resume:code');
    expect(session('n_bare')).toBe('agent: resume');
    expect(session('n_fresh')).toBe('agent: fresh');
  });

  it("draws a node's mark beside its name", async () => {
    TestBed.overrideProvider(FLEET_MARKS, { useValue: signal({ ...NO_FLEET_MARKS, node: new Map([['n_review', { emoji: '🔎', iconUrl: null }]]) }) });
    const fixture = TestBed.createComponent(GraphNodeTable);
    fixture.componentRef.setInput('nodes', NODES);
    fixture.componentRef.setInput('entryNodeId', 'n_build');
    await fixture.whenStable();
    expect((fixture.nativeElement as HTMLElement).querySelector('[data-node-id="n_review"] .nid')?.textContent?.trim()).toBe('🔎review');
  });
});

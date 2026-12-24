import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { FLEET_MARKS, NO_FLEET_MARKS } from '../../core/marks/fleet-marks';

import type { ChunkDetail } from './chunk-detail.model';
import { domainChunkDetail as chunkDetail, domainDecision as decisionView, domainQuestion as questionView, domainTransition as transitionView, workItem } from '../../testing/builders/chunk';
import type { WorkItemsState } from '../chunk-detail/work-items-state';
import { recordingAwaitingHumanActions } from '../../testing/builders/awaiting-human';
import { ChunkGeneralTab } from './chunk-general-tab';

const DETAIL: ChunkDetail = chunkDetail({
  chunk_id: 'ch_01general0000000000000000000',
  graph_id: 'gr_1',
  graph_name: null,
  status: 'not_ready',
  current_node_id: null,
  current_node_name: null,
  graph_editable: true,
  latest_epoch: null,
  work_refs: [{ source: 'widget', ref: '42', label: 'widget#42', web_url: 'https://github.com/acme/widget/issues/42' }],
  history: [],
  artifacts: [],
});

const WORK_ITEMS: WorkItemsState = {
  status: 'success',
  items: [
    workItem({
      source: 'widget',
      ref: '42',
      label: 'widget#42',
      web_url: 'https://github.com/acme/widget/issues/42',
      fetched_at: 't',
      title: null,
      body: 'reproduces under load',
      comments: [],
    }),
  ],
};

describe('ChunkGeneralTab', () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [ChunkGeneralTab],
      // `ChunkTimeline`'s row-activation now renders a `RouterLink` for a multi-graph
      // row's own graph badge — NG0201 without a router provided, even though this
      // suite's own single-graph history never reaches it.
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
  });

  it('renders the wrapper handle and every section off plain inputs, in attention order', async () => {
    const fixture = TestBed.createComponent(ChunkGeneralTab);
    fixture.componentRef.setInput('detail', chunkDetail({
      ...DETAIL,
      awaitingHuman: undefined,
      questions: [
        questionView({ question_id: 'open', chunk_id: DETAIL.chunk_id, question: 'Open?', answered: false }),
        questionView({ question_id: 'answered', chunk_id: DETAIL.chunk_id, question: 'Answered?', answered: true, answer: 'Yes' }),
      ],
      decision: decisionView({ decision_id: 'decision', chunk_id: DETAIL.chunk_id, node_id: 'gate', node_name: 'gate', transitioned: false }),
    }));
    fixture.componentRef.setInput('workItems', WORK_ITEMS);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="chunk-general-tab"]')).not.toBeNull();
    const sections = Array.from(el.querySelectorAll('.lhs [data-testid="open-question"], .lhs [data-testid="section-work-item"], .lhs [data-testid="section-issues"], .lhs [data-testid="answered-questions"], .lhs [data-testid="open-decision"]')).map((node) =>
      node.getAttribute('data-testid'),
    );
    expect(sections).toEqual([
      'open-question',
      'section-work-item',
      'section-issues',
      'answered-questions',
      'open-decision',
    ]);
    expect(el.querySelector('[data-testid="section-node-history"]')).not.toBeNull();
    expect(el.querySelector('[data-testid="answer-submit"]')).toBeNull();
    expect(el.querySelector('[data-testid="decision-choice"]')).toBeNull();
    expect(el.querySelector('[data-testid="issue-body"]')?.textContent).toContain('reproduces under load');
  });

  it('defaults workItems to a loading state when the caller supplies none', async () => {
    const fixture = TestBed.createComponent(ChunkGeneralTab);
    fixture.componentRef.setInput('detail', DETAIL);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="issue-loading"]')).not.toBeNull();
  });

  it('renders the graph read-only, with no edit row', async () => {
    const fixture = TestBed.createComponent(ChunkGeneralTab);
    fixture.componentRef.setInput('detail', DETAIL);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="graph-input"]')).toBeNull();
  });

  it("links this chunk's own events beside node history when eventsLinkBase is set, and not by default", async () => {
    const fixture = TestBed.createComponent(ChunkGeneralTab);
    fixture.componentRef.setInput('detail', DETAIL);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('[data-testid="chunk-events-link"]')).toBeNull();

    fixture.componentRef.setInput('eventsLinkBase', ['/events']);
    await fixture.whenStable();
    const link = el.querySelector('[data-testid="section-node-history"] [data-testid="chunk-events-link"]');
    expect(link?.getAttribute('href')).toBe(`/events?chunk=${DETAIL.chunk_id}`);

    fixture.componentRef.setInput('showNodeHistory', false);
    await fixture.whenStable();
    expect(el.querySelector('[data-testid="chunk-events-link"]')?.getAttribute('href')).toBe(`/events?chunk=${DETAIL.chunk_id}`);
  });

  it('labels the node history panel with the chunk graph, linked only under graphLinkBase', async () => {
    const graphDetail = { ...DETAIL, graph_id: 'gr_01KXV4DP7T7NKBE8GJJ1GXG857', graph_name: 'glacier', graph_created_at: '2026-07-19T10:00:00Z' };
    const unlinked = TestBed.createComponent(ChunkGeneralTab);
    unlinked.componentRef.setInput('detail', graphDetail);
    unlinked.componentRef.setInput('showNodeHistory', true);
    await unlinked.whenStable();
    const unlinkedValue = (unlinked.nativeElement as HTMLElement).querySelector('[data-testid="section-node-history"] [data-testid="node-history-graph"]');
    expect(unlinkedValue?.tagName).toBe('SPAN');
    expect(unlinkedValue?.textContent?.trim()).toBe('G-G857#glacier-20260719');
    expect(unlinkedValue?.getAttribute('title')).toBe('gr_01KXV4DP7T7NKBE8GJJ1GXG857');

    const linked = TestBed.createComponent(ChunkGeneralTab);
    linked.componentRef.setInput('detail', graphDetail);
    linked.componentRef.setInput('showNodeHistory', true);
    linked.componentRef.setInput('graphLinkBase', ['/graphs']);
    await linked.whenStable();
    const linkedValue = (linked.nativeElement as HTMLElement).querySelector('[data-testid="node-history-graph"]');
    expect(linkedValue?.tagName).toBe('A');
    expect(linkedValue?.getAttribute('href')).toBe('/graphs/gr_01KXV4DP7T7NKBE8GJJ1GXG857');
  });

  it('forwards chunkLinkBase to the work item box’s dependency neighbors', async () => {
    const fixture = TestBed.createComponent(ChunkGeneralTab);
    fixture.componentRef.setInput('detail', {
      ...DETAIL,
      neighborhood: { prerequisites: [{ chunk_id: 'ch_01prereq00000000000000000', satisfied: true, status: 'done', laneStatus: 'done' }], dependents: [] },
    });
    fixture.componentRef.setInput('chunkLinkBase', ['/runner', 'chunk']);
    await fixture.whenStable();
    const link = (fixture.nativeElement as HTMLElement).querySelector('[data-testid="section-work-item"] [data-testid="depends-on-neighbor"]');
    expect(link?.getAttribute('href')).toBe('/runner/chunk/ch_01prereq00000000000000000');
  });

  it('saves an answer from the asks section through its port when canAnswer opts in', async () => {
    const waiting: ChunkDetail = chunkDetail({
      ...DETAIL,
      awaitingHuman: undefined,
      status: 'waiting_on_human',
      questions: [
        questionView({
          question_id: 'qn_01',
          chunk_id: DETAIL.chunk_id,
          question: 'Which API style should the endpoint use?',
          options: [],
          epoch: 1,
          runner_id: 'rn_01',
          session_id: 'se_01',
          asked_at: '2026-07-13T00:00:01Z',
          answered: false,
        }),
      ],
    });
    const fixture = TestBed.createComponent(ChunkGeneralTab);
    fixture.componentRef.setInput('detail', waiting);
    fixture.componentRef.setInput('canAnswer', true);
    const port = recordingAwaitingHumanActions();
    fixture.componentRef.setInput('awaitingHumanActions', port.actions);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    const input = el.querySelector<HTMLInputElement>('[data-testid="answer-input"]')!;
    input.value = 'rest';
    input.dispatchEvent(new Event('input'));
    await fixture.whenStable();
    el.querySelector<HTMLButtonElement>('[data-testid="answer-submit"]')?.click();
    await vi.waitFor(() => expect(port.answers).toHaveLength(1));

    expect(port.answers[0]).toEqual({ chunkId: DETAIL.chunk_id, questionId: 'qn_01', draft: { answer: 'rest' } });
  });

  it('saves a resolution from the decisions section through its port when canResolve opts in', async () => {
    const waiting: ChunkDetail = chunkDetail({
      ...DETAIL,
      awaitingHuman: undefined,
      status: 'waiting_on_human',
      decision: decisionView({
        decision_id: 'de_01',
        chunk_id: DETAIL.chunk_id,
        node_id: 'nd_gate',
        node_name: 'approve-gate',
        epoch: 1,
        submitted_at: '2026-07-13T00:00:01Z',
        choices: [
          { name: 'approve', description: 'Ship it.', requires_checks: false, would_override_red_checks: false },
          { name: 'reject', description: 'Send it back.', requires_checks: false, would_override_red_checks: false },
        ],
        check_results: [],
        transitioned: false,
      }),
    });
    const fixture = TestBed.createComponent(ChunkGeneralTab);
    fixture.componentRef.setInput('detail', waiting);
    fixture.componentRef.setInput('canResolve', true);
    const port = recordingAwaitingHumanActions();
    fixture.componentRef.setInput('awaitingHumanActions', port.actions);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    const buttons = el.querySelectorAll<HTMLButtonElement>('[data-testid="decision-choice"]');
    buttons[1].click(); // reject
    await vi.waitFor(() => expect(port.resolves).toHaveLength(1));

    expect(port.resolves[0]).toEqual({ chunkId: DETAIL.chunk_id, decisionId: 'de_01', choice: 'reject', draft: { note: '' } });
  });

  it('emits pickStep when a row in the node-history summary is activated', async () => {
    const withHistory: ChunkDetail = {
      ...DETAIL,
      status: 'running',
      history: [
        transitionView({
          choice_name: 'pass',
          epoch: 1,
          from_node_id: 'nd_build',
          from_node_name: 'build',
          to_node_id: 'nd_review',
          to_node_name: 'review',
          recorded_at: '2026-08-09T00:00:00.000Z',
          graph_id: null,
          graph_name: null,
        }),
      ],
    };
    const fixture = TestBed.createComponent(ChunkGeneralTab);
    fixture.componentRef.setInput('detail', withHistory);
    let emitted: string | null | undefined;
    fixture.componentInstance.pickStep.subscribe((key) => (emitted = key));
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLElement>('[data-testid="history-step"]')?.click();

    expect(emitted).toBe('nd_build:1');
  });

  it('forwards issuePanePlacement to the issue pane, defaulting to center', async () => {
    const failed: WorkItemsState = { status: 'error', items: [] };

    const centered = TestBed.createComponent(ChunkGeneralTab);
    centered.componentRef.setInput('detail', DETAIL);
    centered.componentRef.setInput('workItems', failed);
    await centered.whenStable();
    expect(
      (centered.nativeElement as HTMLElement).querySelector('[data-testid="issue-error"]')?.classList.contains('inline'),
    ).toBe(false);

    const inlined = TestBed.createComponent(ChunkGeneralTab);
    inlined.componentRef.setInput('detail', DETAIL);
    inlined.componentRef.setInput('workItems', failed);
    inlined.componentRef.setInput('issuePanePlacement', 'inline');
    await inlined.whenStable();
    expect(
      (inlined.nativeElement as HTMLElement).querySelector('[data-testid="issue-error"]')?.classList.contains('inline'),
    ).toBe(true);
  });

  it('holds a skeleton row in the issue pane while the work items load', async () => {
    const fixture = TestBed.createComponent(ChunkGeneralTab);
    fixture.componentRef.setInput('detail', DETAIL);
    fixture.componentRef.setInput('workItems', { status: 'loading', items: [] } satisfies WorkItemsState);
    await fixture.whenStable();
    const loading = (fixture.nativeElement as HTMLElement).querySelector('[data-testid="issue-loading"]');
    expect(loading?.querySelectorAll('fleet-kit-skeleton')).toHaveLength(2);
    expect(loading?.textContent?.trim()).toBe('');
  });

  it.each([['linked', ['/graphs']], ['plain', null]])("draws the chunk graph's mark beside its name on the node history panel, %s", async (_, base) => {
    TestBed.overrideProvider(FLEET_MARKS, { useValue: signal({ ...NO_FLEET_MARKS, graph: new Map([['gr_1', { emoji: '📦', iconUrl: null }]]) }) });
    const fixture = TestBed.createComponent(ChunkGeneralTab);
    fixture.componentRef.setInput('detail', { ...DETAIL, graph_name: 'glacier', graph_created_at: '2026-07-19T10:00:00Z' });
    fixture.componentRef.setInput('graphLinkBase', base);
    await fixture.whenStable();
    const graph = (fixture.nativeElement as HTMLElement).querySelector('[data-testid="node-history-graph"]');
    expect(graph?.tagName).toBe(base ? 'A' : 'SPAN');
    expect(graph?.textContent).toMatch(/^📦.*glacier/u);
  });
});

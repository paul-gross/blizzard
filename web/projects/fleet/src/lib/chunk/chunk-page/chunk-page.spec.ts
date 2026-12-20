import { ApplicationRef, Component, provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { Router, provideRouter } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import {
  type RequestClientStub,
  assetArtifactView,
  chunkDetail,
  chunkEscalationView,
  chunkUsageTotalView,
  chunkUsageView,
  decisionView,
  questionView,
  recordingAwaitingHumanActions,
  settle,
  stubError,
  stubRunnerClient,
  transcriptSegmentIndexEntry,
  transitionView,
  workItemEntry,
  workRefView,
} from 'fleet/testing';

import { client as runnerClient } from '../../api/runner/client.gen';
import { ViewportService } from '../../core/viewport/viewport-service';
import { ChunkPage } from './chunk-page';
import { type ChunkPageActions, provideChunkPageDaemon } from './chunk-page-daemon';

/**
 * The shared chunk detail page (`/board/chunk/:chunkId`) mounted with a runner's daemon —
 * its own target and board and **no** operator-action port — the read-only half of the
 * daemon seam. The hub's half, with its port, is the hub board's own chunk-page spec.
 * Driven through a real router (`RouterTestingHarness`) rather than a stubbed
 * `ActivatedRoute`: the page reads its own route param (`:chunkId`) and independent
 * query params (`?tab=`, `?attempt=`), so the URL round trip is part of what is under
 * test.
 *
 * The runner client's transport is stubbed, so this asserts what the page
 * composes off known reads, not the queries themselves (those have their
 * own specs).
 */
const CHUNK_ID = 'ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9';

const DETAIL = chunkDetail({
  chunk_id: CHUNK_ID,
  graph_id: 'gr_1',
  graph_name: 'default',
  current_node_id: 'nd_review',
  current_node_name: 'review',
  latest_epoch: 2,
  status: 'running',
  work_refs: [workRefView({ source: 'blizzard', ref: '318', label: 'blizzard#318', web_url: 'https://forge.example/issues/318' })],
  history: [
    transitionView({
      choice_name: 'pass',
      epoch: 1,
      from_node_id: 'nd_build',
      from_node_name: 'build',
      graph_id: 'gr_1',
      graph_name: 'default',
      recorded_at: '2026-07-16T11:00:00.000Z',
      to_node_id: 'nd_review',
      to_node_name: 'review',
    }),
  ],
  artifacts: [
    assetArtifactView({
      key: 'build.retrospective.1',
      name: 'retrospective',
      node_id: 'nd_build',
      node_name: 'build',
      epoch: 1,
      content: 'went fine',
      recorded_at: '2026-07-16T11:10:00.000Z',
    }),
  ],
  cost: chunkUsageTotalView({ cost_usd: 0 }),
});

/** Stands in for the board route — only its resolving matters here. */
@Component({ selector: 'fleet-board-stub', template: '' })
class BoardStub {}

const ROUTES = [
  { path: 'board', component: BoardStub },
  {
    path: 'acting/chunk/:chunkId',
    component: ChunkPage,
    providers: [
      provideChunkPageDaemon(() => ({
        target: () => ({ plane: 'runner', client: runnerClient, runnerId: 'rn_1' }),
        boardLinkBase: () => ['/board'],
        actions: () => ACTIONS,
      })),
    ],
  },
  {
    path: 'board/chunk/:chunkId',
    component: ChunkPage,
    providers: [
      provideChunkPageDaemon(() => ({
        target: () => ({ plane: 'runner', client: runnerClient, runnerId: 'rn_1' }),
        boardLinkBase: () => ['/board'],
      })),
    ],
  },
];

/** The step sessions this suite's app provides — empty unless a case sets them. */

/** A hub-shaped actions port, its operator actions off. */
const ACTIONS: ChunkPageActions = {
  canAnswer: signal(false),
  canResolve: signal(false),
  canReadTranscripts: signal(true),
  actionError: signal(null),
  actionOutcome: signal(null),
  graphLinkBase: [],
  eventsLinkBase: [],
  awaitingHuman: recordingAwaitingHumanActions().actions,
};

const SEGMENT = transcriptSegmentIndexEntry({
  segment_id: 'sg_1',
  node_id: 'nd_build',
  epoch: 1,
  spawn_generation: 0,
  turn_range_start: 0,
  turn_range_end: 1,
  final: true,
  truncated: false,
  byte_count: 40,
  normalizer_version: 'v1',
  harness_version: null,
  received_at: '2026-07-16T11:05:00.000Z',
});

type RunnerRoutes = Parameters<typeof stubRunnerClient>[0];

/** Stub the runner reads the page makes, `overrides` replacing any of them. */
function stubRunner(segments: typeof SEGMENT[] = [], overrides: RunnerRoutes = {}): RequestClientStub {
  return stubRunnerClient({
    'GET /runners/{runner_id}/api/chunks/{chunk_id}': () => DETAIL,
    'GET /runners/{runner_id}/api/chunks/{chunk_id}/work-items': () => ({
      items: [workItemEntry({ source: 'blizzard', ref: '318', label: 'blizzard#318', title: 'Chunk detail route', body: 'x'})],
    }),
    'GET /runners/{runner_id}/api/chunks/{chunk_id}/transcripts': () => ({ chunk_id: CHUNK_ID, segments }),
    'GET /runners/{runner_id}/api/chunks/{chunk_id}/transcripts/{segment_id}': (_request, { segment_id }) => ({
      segment_id,
      final: true,
      truncated: false,
      turns: [],
    }),
    ...overrides,
  });
}

describe('ChunkPage on a runner daemon', () => {
  let stub: RequestClientStub;

  beforeEach(() => {
    stub = stubRunner();
    TestBed.configureTestingModule({
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        provideRouter(ROUTES),
      ],
    });
    TestBed.inject(ViewportService).setOverride('desktop');
  });

  afterEach(() => {
    stub.restore();
  });

  async function open(url: string): Promise<HTMLElement> {
    const harness = await RouterTestingHarness.create();
    await harness.navigateByUrl(url);
    await settle(harness.fixture);
    return harness.fixture.nativeElement as HTMLElement;
  }

  it('renders work item, issues, node history, and asks · decisions on the General tab, active by default', async () => {
    const el = await open(`/board/chunk/${CHUNK_ID}`);

    expect(el.querySelector('[data-testid="board-chunk-detail"]')).not.toBeNull();
    expect(el.querySelector('[data-testid="tab-general"]')?.getAttribute('aria-selected')).toBe('true');
    expect(el.querySelector('fleet-chunk-detail-facts')).not.toBeNull();
    expect(el.querySelector('fleet-chunk-detail-issue-pane')).not.toBeNull();
    expect(el.querySelector('fleet-chunk-detail-timeline')).not.toBeNull();
    expect(el.querySelector('fleet-chunk-detail-awaiting-human')).not.toBeNull();
    expect(el.querySelector('fleet-chunk-artifacts-panel')).toBeNull();
  });

  it('places asks before work and history sections after issues', async () => {
    const el = await open(`/board/chunk/${CHUNK_ID}`);
    const lhs = el.querySelector('.lhs')!;
    const sections = [...lhs.children].map((child) => child.getAttribute('section') ?? child.getAttribute('data-testid'));
    expect(sections).toEqual(['asks', 'section-work-item', 'section-issues', 'answered', 'decisions']);
  });

  it('withholds the chunk events link only on mobile', async () => {
    const el = await open(`/acting/chunk/${CHUNK_ID}`);
    expect(el.querySelector('[data-testid="chunk-events-link"]')).not.toBeNull();
    TestBed.inject(ViewportService).setOverride('mobile');
    await TestBed.inject(ApplicationRef).whenStable();
    expect(el.querySelector('[data-testid="chunk-events-link"]')).toBeNull();
  });

  it('opts the issue pane into inline placement, so its error status reads in flow at phone widths', async () => {
    // The `.inline` class only shows up on the pane's own status line, so a real error
    // state is needed to observe it — success renders no status line at all.
    stub.restore();
    stub = stubRunner([], {
      'GET /runners/{runner_id}/api/chunks/{chunk_id}/work-items': () => stubError(503, { detail: 'no work source is configured' }),
    });

    const el = await open(`/board/chunk/${CHUNK_ID}`);

    const status = el.querySelector('[data-testid="issue-error"]');
    expect(status).not.toBeNull();
    expect(status?.classList.contains('inline')).toBe(true);
  });

  it('names the chunk by its full id in the identity header, not a compact ref', async () => {
    const el = await open(`/board/chunk/${CHUNK_ID}`);

    const ref = el.querySelector('[data-testid="mobile-chunk-ref"]');
    expect(ref?.textContent?.trim()).toBe(CHUNK_ID);
    expect(el.querySelector('[data-testid="mobile-chunk-status"]')?.textContent?.trim()).toBe('running');
  });

  it('renders artifacts on the Artifacts tab, not on the default General tab', async () => {
    const el = await open(`/board/chunk/${CHUNK_ID}?tab=artifacts`);

    expect(el.querySelector('[data-testid="tab-artifacts"]')?.getAttribute('aria-selected')).toBe('true');
    expect(el.querySelector('fleet-chunk-artifacts-panel')).not.toBeNull();
    expect(el.querySelector('fleet-kit-select-row[data-artifact-key]')?.getAttribute('data-artifact-key')).toBe(
      'build.retrospective.1',
    );
    expect(el.querySelector('[data-testid="section-work-item"]')).toBeNull();
  });

  it('picking an artifact nav row writes ?artifact= and switches to the Artifacts tab', async () => {
    const harness = await RouterTestingHarness.create();
    await harness.navigateByUrl(`/board/chunk/${CHUNK_ID}?tab=artifacts`);
    await settle(harness.fixture);
    let el = harness.fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLButtonElement>('[data-testid="artifacts-tab-nav-item"]')?.click();
    await settle(harness.fixture);
    el = harness.fixture.nativeElement as HTMLElement;

    expect(TestBed.inject(Router).url).toBe(`/board/chunk/${CHUNK_ID}?tab=artifacts&artifact=build.retrospective.1`);
    expect(el.querySelector('[data-testid="artifacts-tab-nav-item"]')?.classList.contains('selected')).toBe(true);
  });

  it('renders the Node history tab with the shared timeline, row activation on, and no transcript pane before a pick', async () => {
    const el = await open(`/board/chunk/${CHUNK_ID}?tab=node-history`);

    expect(el.querySelector('[data-testid="tab-node-history"]')?.getAttribute('aria-selected')).toBe('true');
    expect(el.querySelector('[data-testid="chunk-node-history-tab"]')).not.toBeNull();
    const row = el.querySelector('[data-testid="chunk-node-history-tab"] [data-testid="history-step"]');
    expect(row?.tagName).toBe('BUTTON');
    expect(el.querySelector('[data-testid^="node-history-transcript"]')).toBeNull();
  });



  it('activating a node-history row writes ?step= and shows that step’s own artifacts', async () => {
    const harness = await RouterTestingHarness.create();
    await harness.navigateByUrl(`/board/chunk/${CHUNK_ID}?tab=node-history`);
    await settle(harness.fixture);
    let el = harness.fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLElement>('[data-testid="chunk-node-history-tab"] [data-testid="history-step"]')?.click();
    await settle(harness.fixture);
    el = harness.fixture.nativeElement as HTMLElement;

    expect(TestBed.inject(Router).url).toBe(`/board/chunk/${CHUNK_ID}?tab=node-history&step=nd_build:1`);
    expect(el.querySelector('[data-testid="node-history-artifact-key"]')?.textContent).toContain('build.retrospective.1');
  });

  it('shows a picked step’s own transcript, read through the runner’s own transcript endpoints', async () => {
    stub.restore();
    stub = stubRunner([SEGMENT]);
    const el = await open(`/board/chunk/${CHUNK_ID}?tab=node-history&step=nd_build:1`);

    expect(stub.forRoute(`/runners/rn_1/api/chunks/${CHUNK_ID}/transcripts`, 'GET').length).toBeGreaterThan(0);
    expect(stub.forRoute(`/runners/rn_1/api/chunks/${CHUNK_ID}/transcripts/sg_1`, 'GET').length).toBeGreaterThan(0);
    expect(el.querySelector('[data-testid="node-history-transcript-body"]')).not.toBeNull();
  });

  it('switches tabs on click, writing ?tab= with no full reload, and keeps an unrelated param across the switch', async () => {
    const harness = await RouterTestingHarness.create();
    await harness.navigateByUrl(`/board/chunk/${CHUNK_ID}?attempt=lease_1`);
    await settle(harness.fixture);
    let el = harness.fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLButtonElement>('[data-testid="tab-transcripts"]')?.click();
    await settle(harness.fixture);
    el = harness.fixture.nativeElement as HTMLElement;

    expect(TestBed.inject(Router).url).toBe(`/board/chunk/${CHUNK_ID}?attempt=lease_1&tab=transcripts`);
    expect(el.querySelector('[data-testid="tab-transcripts"]')?.getAttribute('aria-selected')).toBe('true');
    expect(el.querySelector('[data-testid="chunk-transcripts-tab"]')).not.toBeNull();

    el.querySelector<HTMLButtonElement>('[data-testid="tab-general"]')?.click();
    await settle(harness.fixture);
    el = harness.fixture.nativeElement as HTMLElement;

    expect(TestBed.inject(Router).url).toBe(`/board/chunk/${CHUNK_ID}?attempt=lease_1&tab=general`);
    expect(el.querySelector('[data-testid="section-work-item"]')).not.toBeNull();
  });

  it('switches tabs from the keyboard exactly as a click does, writing ?tab= and showing only that panel', async () => {
    const harness = await RouterTestingHarness.create();
    await harness.navigateByUrl(`/board/chunk/${CHUNK_ID}?attempt=lease_1`);
    await settle(harness.fixture);
    let el = harness.fixture.nativeElement as HTMLElement;
    const general = el.querySelector<HTMLElement>('[data-testid="tab-general"]')!;
    general.focus();

    general.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
    await settle(harness.fixture);
    el = harness.fixture.nativeElement as HTMLElement;

    const tab = TestBed.inject(Router).parseUrl(TestBed.inject(Router).url).queryParams['tab'];
    expect(tab).not.toBe('general');
    expect(el.querySelector(`[data-testid="tab-${tab}"]`)?.getAttribute('aria-selected')).toBe('true');
    expect(el.querySelector('[data-testid="section-work-item"]')).toBeNull();
    expect(TestBed.inject(Router).url).toContain('attempt=lease_1');
  });

  it.each(['build.cr\rname.1', 'build.ff\fname.1', 'build.nul\0name.1'])(
    'on mobile, returns focus to the artifact row it came from when its key is %j',
    async (key) => {
      stub.restore();
      stub = stubRunner([], {
        'GET /runners/{runner_id}/api/chunks/{chunk_id}': () => ({ ...DETAIL, artifacts: [{ ...DETAIL.artifacts![0], key }] }),
      });
      TestBed.inject(ViewportService).setOverride('mobile');
      const harness = await RouterTestingHarness.create();
      await harness.navigateByUrl(`/board/chunk/${CHUNK_ID}?tab=artifacts`);
      await settle(harness.fixture);
      const el = harness.fixture.nativeElement as HTMLElement;

      el.querySelector<HTMLButtonElement>('[data-testid="artifacts-tab-nav-item"]')?.click();
      await settle(harness.fixture);
      el.querySelector<HTMLButtonElement>('[data-testid="artifacts-tab-back"]')?.click();
      await settle(harness.fixture);

      // The row hands its focus to the listbox that holds it.
      const row = el.querySelector('[data-artifact-key]');
      expect(row?.getAttribute('data-artifact-key')).toBe(key);
      expect(document.activeElement).toBe(row?.closest('[role="listbox"]'));
      expect(document.activeElement?.getAttribute('aria-activedescendant')).toBe(row?.id);
    },
  );

  it('defaults to the General tab for a garbage ?tab value', async () => {
    const el = await open(`/board/chunk/${CHUNK_ID}?tab=not-a-real-tab`);

    expect(el.querySelector('[data-testid="tab-general"]')?.getAttribute('aria-selected')).toBe('true');
    expect(el.querySelector('[data-testid="section-work-item"]')).not.toBeNull();
  });

  it('shows the Transcripts tab and switches to it, fetching the segment index through the runner\u2019s own client', async () => {
    const harness = await RouterTestingHarness.create();
    await harness.navigateByUrl(`/board/chunk/${CHUNK_ID}`);
    await settle(harness.fixture);

    let el = harness.fixture.nativeElement as HTMLElement;
    expect(el.querySelector('[data-testid="tab-transcripts"]')).not.toBeNull();

    el.querySelector<HTMLButtonElement>('[data-testid="tab-transcripts"]')?.click();
    await settle(harness.fixture);
    el = harness.fixture.nativeElement as HTMLElement;

    expect(TestBed.inject(Router).url).toBe(`/board/chunk/${CHUNK_ID}?tab=transcripts`);
    expect(stub.forRoute(`/runners/rn_1/api/chunks/${CHUNK_ID}/transcripts`, 'GET').length).toBeGreaterThan(0);
    expect(el.querySelector('[data-testid="chunk-transcripts-tab"]')).not.toBeNull();
    const step = el.querySelector('[data-testid="transcript-step"]');
    expect(step?.querySelector('.step-head')?.textContent?.replace(/\s+/g, ' ').trim()).toBe('build·E1');
    expect(step?.textContent).toContain('No segments.');
  });

  it('renders the open segment\u2019s content on the Transcripts tab, resolved through plane="runner"', async () => {
    stub.restore();
    stub = stubRunner([SEGMENT]);
    const el = await open(`/board/chunk/${CHUNK_ID}?tab=transcripts&segment=sg_1`);

    expect(stub.forRoute(`/runners/rn_1/api/chunks/${CHUNK_ID}/transcripts/sg_1`, 'GET').length).toBeGreaterThan(0);
    expect(el.querySelector('[data-testid="transcript-segment-body"]')).not.toBeNull();
  });

  it('renders an explicit empty state for a chunk with no history transitions and no transcript segments', async () => {
    stub.restore();
    stub = stubRunner([], {
      'GET /runners/{runner_id}/api/chunks/{chunk_id}': () => ({ ...DETAIL, history: [], current_node_id: 'done', current_node_terminal: true }),
    });
    const el = await open(`/board/chunk/${CHUNK_ID}?tab=transcripts`);

    expect(el.querySelector('[data-testid="transcripts-empty"]')?.textContent).toContain('NO TRANSCRIPT SEGMENTS YET');
  });

  it("renders the hub-sourced cost estimate folded into the one cost figure on the General tab's work item box and the Node history tab's timeline", async () => {
    stub.restore();
    stub = stubRunner([], {
      'GET /runners/{runner_id}/api/chunks/{chunk_id}': () => ({
          ...DETAIL,
          cost: chunkUsageTotalView({
            input_tokens: 900,
            output_tokens: 400,
            cache_read_tokens: 0,
            cache_create_tokens: 0,
            cost_usd: 0,
            cost_partial: false,
            estimated_cost_usd: 0.07,
          }),
          usage: [
            chunkUsageView({
              node_id: 'nd_build',
              epoch: 1,
              kind: 'spawn',
              model: 'claude-opus-4-8',
              input_tokens: 900,
              output_tokens: 400,
              cache_read_tokens: 0,
              cache_create_tokens: 0,
              cost_usd: null,
              estimated_cost_usd: 0.07,
            }),
          ],
        }),
    });

    const harness = await RouterTestingHarness.create();
    await harness.navigateByUrl(`/board/chunk/${CHUNK_ID}`);
    await settle(harness.fixture);
    let el = harness.fixture.nativeElement as HTMLElement;
    expect(el.querySelector('[data-testid="chunk-efficiency"] .part')?.textContent).toBe('~$0.07');

    el.querySelector<HTMLButtonElement>('[data-testid="tab-node-history"]')?.click();
    await settle(harness.fixture);
    el = harness.fixture.nativeElement as HTMLElement;
    expect(el.querySelector('[data-testid="chunk-node-history-tab"] [data-testid="history-step-efficiency"] .part')?.textContent).toBe('~$0.07');
  });

  it('renders no ~ marker when the hub-sourced detail carries no estimate — exactly as before this field existed', async () => {
    const el = await open(`/board/chunk/${CHUNK_ID}`);

    expect(el.querySelector('[data-testid="chunk-efficiency"] .part')?.textContent).not.toContain('~');
  });

  it('renders the open escalation beside the shared awaiting-human section', async () => {
    // The proxied aggregate carries `escalation`, so a needs_human chunk
    // reads the same on this route as on the hub board. Asserting the takeover command
    // itself, not just that the section mounts: an aggregate that dropped the field
    // would mount an always-empty sub-panel and satisfy a mount-only assertion.
    stub.restore();
    stub = stubRunner([], {
      'GET /runners/{runner_id}/api/chunks/{chunk_id}': () => ({
          ...DETAIL,
          status: 'needs_human',
          escalation: chunkEscalationView({
            epoch: 2,
            takeover_command: `cd /ws/beta && claude --resume sess-new`,
            wrapped_takeover_command: '',
          }),
        }),
    });
    const el = await open(`/board/chunk/${CHUNK_ID}`);

    const escalation = el.querySelector('fleet-chunk-detail-escalation [data-testid="escalation"]');
    expect(escalation).not.toBeNull();
    expect(el.querySelector('[data-testid="takeover-command"]')?.textContent).toContain('claude --resume sess-new');
  });

  it('sends the back link to the board carrying only its ?chunk= selection', async () => {
    // `?attempt=` is this route's own param — the board has no attempt selection to
    // restore it into, so the back link never writes one.
    const el = await open(`/board/chunk/${CHUNK_ID}?attempt=lease_1`);

    const back = el.querySelector<HTMLAnchorElement>('[data-testid="mobile-chunk-back"]');
    expect(back?.getAttribute('href')).toBe(`/board?chunk=${CHUNK_ID}`);
  });

  it('carries the board layout and the node step the page was opened from on the back link', async () => {
    const el = await open(`/board/chunk/${CHUNK_ID}?layout=tracks&from=lease_1`);

    const back = el.querySelector<HTMLAnchorElement>('[data-testid="mobile-chunk-back"]');
    expect(back?.getAttribute('href')).toBe(`/board?chunk=${CHUNK_ID}&layout=tracks&step=lease_1`);
  });

  it('returns a step named by the instant it began as the board\'s ?at', async () => {
    const el = await open(`/board/chunk/${CHUNK_ID}?layout=tracks&fromAt=2026-07-13T10:00:00Z`);

    const back = el.querySelector<HTMLAnchorElement>('[data-testid="mobile-chunk-back"]');
    expect(back?.getAttribute('href')).toBe(`/board?chunk=${CHUNK_ID}&layout=tracks&at=2026-07-13T10:00:00Z`);
  });

  it('never returns both ?step and ?at, the session winning', async () => {
    const el = await open(`/board/chunk/${CHUNK_ID}?layout=tracks&from=lease_1&fromAt=2026-07-13T10:00:00Z`);

    const back = el.querySelector<HTMLAnchorElement>('[data-testid="mobile-chunk-back"]');
    expect(back?.getAttribute('href')).toBe(`/board?chunk=${CHUNK_ID}&layout=tracks&step=lease_1`);
  });

  it('omits the layout and step from the back link when the page carries none', async () => {
    const el = await open(`/board/chunk/${CHUNK_ID}`);

    const back = el.querySelector<HTMLAnchorElement>('[data-testid="mobile-chunk-back"]');
    expect(back?.getAttribute('href')).not.toMatch(/layout|step|at=/);
  });

  it('shows an error state when the chunk detail read fails', async () => {
    stub.restore();
    stub = stubRunner([], {
      'GET /runners/{runner_id}/api/chunks/{chunk_id}': () => stubError(502, { detail: 'unreachable' }),
    });
    const el = await open(`/board/chunk/${CHUNK_ID}`);

    expect(el.querySelector('[data-testid="mobile-chunk-error"]')?.textContent).toContain('CHUNK UNAVAILABLE');
    expect(el.querySelector('fleet-chunk-detail-facts')).toBeNull();
    expect(el.querySelector('[data-testid="chunk-error-cli"]'), 'this daemon names no command').toBeNull();
  });

  // --- Read-only: a daemon with no actions port ----------------------------

  it('renders no answer or resolve controls for an open question and gate decision', async () => {
    stub.restore();
    stub = stubRunner([], {
      'GET /runners/{runner_id}/api/chunks/{chunk_id}': () => ({
          ...DETAIL,
          status: 'waiting_on_human',
          questions: [
            questionView({
              question_id: 'qn_77',
              chunk_id: CHUNK_ID,
              question: 'Which API style?',
              options: ['rest', 'graphql'],
              epoch: 2,
              runner_id: 'rn_01',
              asked_at: '2026-07-16T11:20:00.000Z',
              answered: false,
            }),
          ],
          decision: decisionView({
            decision_id: 'de_01',
            chunk_id: CHUNK_ID,
            node_id: 'nd_review',
            node_name: 'review',
            epoch: 2,
            submitted_at: '2026-07-16T11:20:00.000Z',
            choices: [
              { name: 'approve', description: 'Ship it.', requires_checks: false, would_override_red_checks: false },
              { name: 'reject', description: 'Send it back.', requires_checks: false, would_override_red_checks: false },
            ],
            transitioned: false,
            check_results: [],
          }),
        }),
    });
    const el = await open(`/board/chunk/${CHUNK_ID}`);

    expect(el.textContent).toContain('Which API style?');
    expect(el.querySelector('[data-testid="answer-input"]')).toBeNull();
    expect(el.querySelector('[data-testid="answer-submit"]')).toBeNull();
    expect(el.querySelector('[data-testid="decision-choice"]')).toBeNull();
    expect(el.querySelector('[data-testid="mobile-chunk-action-error"]')).toBeNull();
    expect(el.querySelector('[data-testid="mobile-chunk-action-outcome"]')).toBeNull();
  });

  it('renders no graph edit for a not-ready chunk', async () => {
    stub.restore();
    stub = stubRunner([], {
      'GET /runners/{runner_id}/api/chunks/{chunk_id}': () => ({ ...DETAIL, status: 'not_ready', graph_editable: true }),
    });
    const el = await open(`/board/chunk/${CHUNK_ID}`);

    expect(el.querySelector('[data-testid="node-history-graph"]')).not.toBeNull();
    expect(el.querySelector('[data-testid="graph-input"]')).toBeNull();
  });

  it("renders no events link — the daemon serves no events feed", async () => {
    const harness = await RouterTestingHarness.create();
    await harness.navigateByUrl(`/board/chunk/${CHUNK_ID}`);
    await settle(harness.fixture);
    const el = harness.fixture.nativeElement as HTMLElement;
    expect(el.querySelector('fleet-chunk-detail-timeline')).not.toBeNull();
    expect(el.querySelector('[data-testid="chunk-events-link"]')).toBeNull();
  });

  it('links nothing to /graphs on the General or Node history tab', async () => {
    const harness = await RouterTestingHarness.create();
    await harness.navigateByUrl(`/board/chunk/${CHUNK_ID}`);
    await settle(harness.fixture);
    let el = harness.fixture.nativeElement as HTMLElement;
    expect(el.querySelector('fleet-chunk-detail-timeline')).not.toBeNull();
    expect(el.querySelector('a[href^="/graphs"]')).toBeNull();

    el.querySelector<HTMLButtonElement>('[data-testid="tab-node-history"]')?.click();
    await settle(harness.fixture);
    el = harness.fixture.nativeElement as HTMLElement;
    expect(el.querySelector('[data-testid="history-step"]')).not.toBeNull();
    expect(el.querySelector('a[href^="/graphs"]')).toBeNull();
  });

  it('offers the Transcripts tab — no permission model to hide it behind', async () => {
    const el = await open(`/board/chunk/${CHUNK_ID}`);

    const tabs = Array.from(el.querySelectorAll('[data-testid^="tab-"]')).map((t) => t.getAttribute('data-testid'));
    expect(tabs).toEqual(['tab-general', 'tab-node-history', 'tab-artifacts', 'tab-transcripts']);
    expect(stub.requests.some((r) => r.path === '/api/me')).toBe(false);
  });
});

import type { ChunkDetailAggregate as ChunkDetail } from 'fleet/chunk-page';
import { assetChunkArtifact as assetArtifactView, domainBounce as bounceView, domainChunkDetail as chunkDetail, FIXTURE_NOW, fixtureInstant, domainLandedRepo as landedRepoView, domainPr as prView, domainTransition as transitionView } from 'fleet/testing';
import { describe, expect, it } from 'vitest';

import { deliveryDrawerView, deliveryHistory } from './delivery-history.model';
import { deliveryFlow, deliveryRepository } from './delivery.builders';

const MIN = 60;
type FlowFactView = ChunkDetail['flow_record'][number];
type ChunkFlowPlaceView = ChunkDetail['flow_places'][number];
type KnownFact = Extract<FlowFactView['kind'], string>;
type KnownPlace = Extract<ChunkFlowPlaceView['state'], string>;

const FLOWS = [deliveryFlow({ flow_id: 'fl_a', repository_id: 'rp_a' }), deliveryFlow({ flow_id: 'fl_b', repository_id: 'rp_b' })];
const REPOSITORIES = [
  deliveryRepository({ repository_id: 'rp_a', name: 'blizzard', repo: 'blizzard' }),
  deliveryRepository({ repository_id: 'rp_b', name: 'blizzard-context', repo: 'blizzard-context' }),
];
const FORGES: ReadonlyMap<string, string> = new Map([
  ['fl_a', 'paul-gross/blizzard'],
  ['fl_b', 'paul-gross/blizzard-context'],
]);

/** What the hub sends a `turn-ended` fact for each outcome these fixtures use, as its `NOT_VERDICTS` and reserved waits
 * judge it: `landed` lands, the reserved waits wait, an interruption, a cut-off, an escalation, or a supersession
 * judges nothing, any other answer bounces, and a conflict bounces as rework. */
const JUDGED: Readonly<Record<string, Pick<FlowFactView, 'verdict' | 'wait' | 'rework'>>> = {
  landed: { verdict: 'landed', wait: false, rework: false },
  pending: { verdict: null, wait: true, rework: false },
  'awaiting-merge': { verdict: null, wait: true, rework: false },
  interrupted: { verdict: null, wait: false, rework: false },
  'cut-off': { verdict: null, wait: false, rework: false },
  escalated: { verdict: null, wait: false, rework: false },
  superseded: { verdict: null, wait: false, rework: false },
  failure: { verdict: 'bounced', wait: false, rework: false },
  conflict: { verdict: 'bounced', wait: false, rework: true },
};
const judged = (kind: KnownFact, outcome: FlowFactView['outcome'] | undefined): Pick<FlowFactView, 'verdict' | 'wait' | 'rework'> => {
  if (kind !== 'turn-ended') return { verdict: null, wait: false, rework: false };
  const judgement = typeof outcome === 'string' ? JUDGED[outcome] : undefined;
  if (judgement === undefined) throw new Error(`no hub judgement for the turn outcome ${String(outcome)}`);
  return judgement;
};

let factId = 0;
/** A flow fact `minutesAgo` before the fixture's now, under submission `sub`. */
const fact = (flowId: string, kind: KnownFact, minutesAgo: number, fields: Partial<FlowFactView> = {}): FlowFactView => ({
  id: ++factId,
  flow_id: flowId,
  chunk_id: 'ch_1',
  kind,
  at: fixtureInstant(-minutesAgo * MIN),
  outcome: null,
  revision: null,
  submission_id: 'sub_1',
  ...judged(kind, fields.outcome),
  ...fields,
});

const place = (flowId: string, position: number, state: KnownPlace | 'mystery', fields: Partial<ChunkFlowPlaceView> = {}): ChunkFlowPlaceView =>
  ({ flow_id: flowId, position, state: state === 'mystery' ? { kind: 'unknown', raw: state } : state, in_line: ['next', 'waiting', 'polling'].includes(state), ...fields, branch: 'master', next_poll_at: null, repository_name: null, repository_slug: null, resource: flowId });

const detail = (fields: Partial<ChunkDetail>): ChunkDetail => chunkDetail({ chunk_id: 'ch_1', history: [], ...fields });
/** An entry's line as it reads: its text, then the commit a landing wrote. */
const line = (entry: { text: string; commit: string | null }) => (entry.commit === null ? entry.text : `${entry.text} ${entry.commit}`);
const texts = (d: ChunkDetail) => deliveryHistory(d, FORGES, FIXTURE_NOW).map(line);

describe('deliveryHistory', () => {
  it('renders a newer fact kind using its raw spelling', () => {
    const unknown: FlowFactView = { ...fact('fl_a', 'submitted', 1), kind: { kind: 'unknown', raw: 'future-fact' } };
    expect(texts(detail({ flow_record: [unknown] }))).toEqual(['future-fact']);
  });
  it('gives an unknown fact kind its own entry with no tone', () => {
    const unknown: FlowFactView = { ...fact('fl_a', 'submitted', 1), kind: { kind: 'unknown', raw: 'future-fact' } };
    const history = deliveryHistory(detail({ flow_record: [unknown] }), FORGES, FIXTURE_NOW);
    expect(history.map((entry) => [entry.text, entry.tone])).toEqual([['future-fact', null]]);
  });

  it('renders an unknown place state raw in the idle tone in the repo block', () => {
    const view = deliveryDrawerView(detail({ flow_places: [place('fl_a', 3, 'mystery')] }), FLOWS, REPOSITORIES, FIXTURE_NOW)!;
    expect(view.repos[0]).toMatchObject({ name: 'blizzard', state: 'mystery', tone: 'idle' });
  });

  it('folds a run of polls into one entry, and a settled turn into its outcome, newest first', () => {
    const record = [
      fact('fl_a', 'submitted', 30),
      fact('fl_a', 'turn-started', 29),
      fact('fl_a', 'turn-ended', 28, { outcome: 'pending' }),
      fact('fl_a', 'turn-started', 20),
      fact('fl_a', 'turn-ended', 19, { outcome: 'pending' }),
      fact('fl_a', 'turn-started', 10),
      fact('fl_a', 'turn-ended', 9, { outcome: 'landed' }),
      fact('fl_a', 'landed', 9, { revision: '9f2c4e1a7b3d5860fedcba98' }),
    ];
    const history = deliveryHistory(detail({ flow_record: record }), FORGES, FIXTURE_NOW);
    expect(history.map(line)).toEqual([
      'landed 9f2c4e1',
      expect.stringMatching(/^waiting on checks · 2 polls · \d\d:\d\d–\d\d:\d\d$/),
      'queued',
    ]);
    expect(history.map((entry) => entry.tone)).toEqual(['done', 'idle', null]);
    expect(history[1].at).toBe(fixtureInstant(-19 * MIN));
    expect(history.every((entry) => entry.repos.join() === 'blizzard')).toBe(true);
  });

  it('names a single poll in the singular', () => {
    const record = [fact('fl_a', 'turn-started', 3), fact('fl_a', 'turn-ended', 2, { outcome: 'pending' })];
    expect(texts(detail({ flow_record: record }))[0]).toMatch(/^waiting on checks · 1 poll · /);
  });

  it('reads a turn still running as started, and one that failed as its outcome, a withdrawal that followed it joined on', () => {
    expect(texts(detail({ flow_record: [fact('fl_a', 'turn-started', 1)] }))).toEqual(['landing attempt started']);
    const withdrawn = [fact('fl_a', 'turn-started', 5), fact('fl_a', 'turn-ended', 4, { outcome: 'failure' }), fact('fl_a', 'withdrawn', 3, { outcome: 'failure' })];
    const history = deliveryHistory(detail({ flow_record: withdrawn }), FORGES, FIXTURE_NOW);
    expect(history.map((entry) => entry.text)).toEqual(['landing attempt delivery failed · withdrawn']);
    expect(history[0].tone).toBe('needs');
    expect(texts(detail({ flow_record: [fact('fl_a', 'turn-ended', 4, { outcome: 'conflict' })] }))).toEqual(['landing attempt merge conflict']);
  });

  it('reads a withdrawal on its own with its reason, and drops one that followed a landing into the landing', () => {
    expect(texts(detail({ flow_record: [fact('fl_a', 'withdrawn', 2, { outcome: { kind: 'unknown', raw: 'parked' } })] }))).toEqual(['withdrawn (parked)']);
    expect(texts(detail({ flow_record: [fact('fl_a', 'withdrawn', 2)] }))).toEqual(['withdrawn']);
    const landing = [fact('fl_a', 'turn-ended', 4, { outcome: 'landed' }), fact('fl_a', 'landed', 4), fact('fl_a', 'withdrawn', 3, { outcome: 'landed' })];
    expect(texts(detail({ flow_record: landing }))).toEqual(['landed']);
  });

  it('reads an unknown outcome as its raw word on an attempt that judged nothing', () => {
    const unknown = { ...fact('fl_a', 'turn-ended', 4, { outcome: 'interrupted' }), outcome: { kind: 'unknown', raw: 'future-outcome' } } satisfies FlowFactView;
    expect(texts(detail({ flow_record: [unknown] }))).toEqual(['landing attempt future-outcome']);
  });

  it('reads a turn that ended judging nothing as its own problem entry, never as a poll', () => {
    for (const outcome of ['escalated', 'cut-off', 'interrupted'] as const) {
      const record = [fact('fl_a', 'turn-started', 6), fact('fl_a', 'turn-ended', 5, { outcome: 'pending' }), fact('fl_a', 'turn-started', 4), fact('fl_a', 'turn-ended', 3, { outcome })];
      const history = deliveryHistory(detail({ flow_record: record }), FORGES, FIXTURE_NOW);
      expect(history.map((entry) => [entry.text, entry.tone])).toEqual([
        [`landing attempt ${outcome}`, 'needs'],
        [expect.stringMatching(/^waiting on checks · 1 poll · /), 'idle'],
      ]);
    }
  });

  it('folds a turn waiting on a merge into the run of waits', () => {
    const record = [fact('fl_a', 'turn-started', 6), fact('fl_a', 'turn-ended', 5, { outcome: 'pending' }), fact('fl_a', 'turn-started', 4), fact('fl_a', 'turn-ended', 3, { outcome: 'awaiting-merge' })];
    expect(texts(detail({ flow_record: record }))).toEqual([expect.stringMatching(/^waiting on checks · 2 polls · /)]);
  });

  it('joins a withdrawal to the cut-off turn before it, and shows one after a wait on its own', () => {
    const cutOff = [fact('fl_a', 'turn-started', 5), fact('fl_a', 'turn-ended', 4, { outcome: 'cut-off' }), fact('fl_a', 'withdrawn', 3, { outcome: 'stopped' })];
    expect(texts(detail({ flow_record: cutOff }))).toEqual(['landing attempt cut-off · withdrawn']);
    const afterWait = [fact('fl_a', 'turn-started', 5), fact('fl_a', 'turn-ended', 4, { outcome: 'pending' }), fact('fl_a', 'withdrawn', 3, { outcome: 'stopped' })];
    const history = deliveryHistory(detail({ flow_record: afterWait }), FORGES, FIXTURE_NOW);
    expect(history.map((entry) => [entry.text, entry.tone])).toEqual([
      ['withdrawn (stopped)', 'needs'],
      [expect.stringMatching(/^waiting on checks · 1 poll · /), 'idle'],
    ]);
  });

  it('merges the same entry said on several flows at once, naming every repository', () => {
    const history = deliveryHistory(detail({ flow_record: [fact('fl_a', 'submitted', 5), fact('fl_b', 'submitted', 5)] }), FORGES, FIXTURE_NOW);
    expect(history).toHaveLength(1);
    expect(history[0].repos).toEqual(['blizzard', 'blizzard-context']);
  });

  it('keeps distinct raw outcomes at the same instant while merging identical diagnostics', () => {
    const first = fact('fl_a', 'turn-ended', 5, { outcome: 'failure' });
    const second = fact('fl_b', 'turn-ended', 5, { outcome: 'failure' });
    const distinct = deliveryHistory(detail({ flow_record: [first, { ...second, outcome: { kind: 'unknown', raw: 'future-outcome' } }] }), FORGES, FIXTURE_NOW);
    expect(distinct.map((entry) => [entry.text, entry.rawOutcome, entry.repos])).toEqual([
      ['landing attempt delivery failed', 'failure', ['blizzard']],
      ['landing attempt future-outcome', 'future-outcome', ['blizzard-context']],
    ]);

    const identical = deliveryHistory(detail({ flow_record: [first, second] }), FORGES, FIXTURE_NOW);
    expect(identical.map((entry) => [entry.text, entry.rawOutcome, entry.repos])).toEqual([
      ['landing attempt delivery failed', 'failure', ['blizzard', 'blizzard-context']],
    ]);
  });

  it('stitches in the graph transitions just before and just after each delivery event, whatever the nodes are named', () => {
    const history = [
      transitionView({ epoch: 1, from_node_name: 'build', to_node_name: 'review', recorded_at: fixtureInstant(-40 * MIN) }),
      transitionView({ epoch: 2, from_node_name: 'review', to_node_name: 'ship', recorded_at: fixtureInstant(-30 * MIN) }),
      transitionView({ epoch: 3, from_node_name: 'ship', to_node_name: 'resolve-scope', choice_name: 'conflict', recorded_at: fixtureInstant(-20 * MIN) }),
      transitionView({ epoch: 4, from_node_name: 'resolve-scope', to_node_name: 'build', recorded_at: fixtureInstant(-10 * MIN) }),
    ];
    const entries = deliveryHistory(detail({ history, flow_record: [fact('fl_a', 'submitted', 25)] }), FORGES, FIXTURE_NOW);
    expect(entries.map((entry) => [entry.text, entry.transition, entry.tone])).toEqual([
      ['ship · conflict → resolve-scope', true, 'idle'],
      ['queued', false, null],
      ['review → ship', true, 'idle'],
    ]);
    expect(entries[0].move).toMatchObject({ from: 'ship', choice: 'conflict', to: 'resolve-scope' });
  });

  it('reads a bounce with its repositories, detail and log, ignoring a step it was stored with', () => {
    const envelope = JSON.stringify({
      cause: 'failure',
      detail: 'checks failed in `test`',
      step: { name: 'test', exit_code: 1, output_tail: 'boom', log_artifact: 'test-log' },
      unlanded: [{ repo: 'paul-gross/blizzard', branch: 'feat/x', commit: 'a'.repeat(40) }],
      action: { name: 'land', choice: 'failure', log_artifact: 'deliver-log' },
    });
    const artifacts = [
      assetArtifactView({ name: 'deliver-log', key: 'log-old', recorded_at: fixtureInstant(-50 * MIN) }),
      assetArtifactView({ name: 'deliver-log', key: 'log-at', recorded_at: fixtureInstant(-10 * MIN) }),
      assetArtifactView({ name: 'deliver-log', key: 'log-later', recorded_at: fixtureInstant(-MIN) }),
    ];
    const [entry] = deliveryHistory(detail({ bounces: [bounceView({ cause: 'failure', envelope, recorded_at: fixtureInstant(-10 * MIN) })], artifacts }), FORGES, FIXTURE_NOW);
    expect(entry).toMatchObject({ text: 'bounced · delivery failed', tone: 'needs', repos: ['blizzard'], detail: 'checks failed in test', logKey: 'log-at', age: '[10m 0s]' });
    expect(entry).not.toHaveProperty('step');
  });

  it('shows a new record from its facts, with a known-none diagnostic leaving the detail column empty', () => {
    const envelope = JSON.stringify({
      cause: 'failure', detail: '', diagnostic: null,
      unlanded: [{ repo: 'acme/one', branch: 'feat/x', commit: 'a1', pr: { number: 7, url: 'https://f/7' } }],
      action: { name: 'land', choice: 'failure', log_artifact: null },
    });
    const [entry] = deliveryHistory(detail({ bounces: [bounceView({ cause: 'failure', envelope })] }), FORGES, FIXTURE_NOW);
    expect(entry.bounce?.reason).toBe('Land: failure');
    expect(entry.detail).toBeNull();
  });

  it('shows a genuine diagnostic verbatim in the detail column', () => {
    const envelope = JSON.stringify({ cause: 'poll-timeout', detail: 'timed out', diagnostic: 'timed out', unlanded: [], action: null });
    const [entry] = deliveryHistory(detail({ bounces: [bounceView({ cause: 'poll-timeout', envelope })] }), FORGES, FIXTURE_NOW);
    expect(entry.detail).toBe('timed out');
  });

  it('reads a bounce whose envelope is not JSON as carrying nothing but its cause', () => {
    const [entry] = deliveryHistory(detail({ bounces: [bounceView({ cause: 'conflict', envelope: '<html>' })] }), FORGES, FIXTURE_NOW);
    expect(entry).toMatchObject({ text: 'bounced · merge conflict', tone: 'needs', repos: [], detail: null, logKey: null });
  });
});

describe('deliveryDrawerView', () => {
  it('draws nothing while the detail is unread', () => {
    expect(deliveryDrawerView(undefined, FLOWS, REPOSITORIES, FIXTURE_NOW)).toBeNull();
  });

  it('draws a block per repository the chunk touches, each in its own state', () => {
    const view = deliveryDrawerView(
      detail({
        flow_record: [fact('fl_a', 'submitted', 30), fact('fl_b', 'submitted', 30)],
        flow_places: [place('fl_b', 2, 'waiting')],
        landed_repos: [landedRepoView({ repo: 'paul-gross/blizzard' })],
        open_prs: [prView({ repo: 'paul-gross/toy-api', number: 4 })],
      }),
      FLOWS,
      REPOSITORIES,
      FIXTURE_NOW,
    )!;
    expect(view.repos.map((repo) => [repo.name, repo.state, repo.tone])).toEqual([
      ['blizzard', 'landed', 'done'],
      ['blizzard-context', 'in line · 2nd', expect.any(String)],
      ['toy-api', 'PR open', 'idle'],
    ]);
    expect(view.repos[0].commit?.text).toBe('9f2c4e1');
    expect(view.repos[2].prs).toEqual([{ text: '#4', url: prView().url }]);
  });

  it('reads each place by the hub\'s classification: raw and idle for an unknown or unaffirmed state', () => {
    const stateOf = (p: ChunkFlowPlaceView) =>
      deliveryDrawerView(detail({ flow_places: [p] }), FLOWS, REPOSITORIES, FIXTURE_NOW)!.repos[0];
    expect(stateOf(place('fl_a', 1, 'landing'))).toMatchObject({ state: 'landing' });
    expect(stateOf(place('fl_a', 1, 'passed-over'))).toMatchObject({ state: 'passed over' });
    expect(stateOf(place('fl_a', 3, 'mystery', { in_line: false }))).toMatchObject({ state: 'mystery', tone: 'idle' });
    expect(stateOf(place('fl_a', 3, 'waiting', { in_line: undefined }))).toMatchObject({ state: 'waiting' });
    expect(stateOf(place('fl_a', 3, 'mystery', { in_line: true }))).toMatchObject({ state: 'in line · 3rd' });
  });

  it('reads a repository whose last attempt bounced as bounced, and one with nothing as not submitted', () => {
    const view = deliveryDrawerView(
      detail({ flow_record: [fact('fl_a', 'turn-ended', 5, { outcome: 'conflict' })], closed_prs: [prView({ repo: 'paul-gross/blizzard-context' })] }),
      FLOWS,
      REPOSITORIES,
      FIXTURE_NOW,
    )!;
    expect(view.repos.map((repo) => repo.state)).toEqual(['bounced · merge conflict', 'not submitted']);
    expect(view.repos[0].lastAttempt).toMatchObject({ outcome: 'conflict', age: '[5m 0s]' });
  });

  it('reads a repository the hub resolved as needing no code as needing none, not as not submitted', () => {
    const view = deliveryDrawerView(
      detail({ flow_record: [fact('fl_b', 'submitted', 5)], landed_repos: [landedRepoView({ repo: 'paul-gross/blizzard' })], no_code_repos: ['paul-gross/blizzard-context'] }),
      FLOWS,
      REPOSITORIES,
      FIXTURE_NOW,
    )!;
    expect(view.repos.map((repo) => [repo.state, repo.tone])).toEqual([['no code needed', 'done'], ['landed', 'done']]);
  });

  it('reads an ended chunk\'s open PR as open, never as awaiting a merge', () => {
    const fields = { open_prs: [prView({ repo: 'paul-gross/blizzard' })], awaiting_external_merge: true, flow_record: [fact('fl_a', 'submitted', 5)] };
    const stateOf = (terminal: boolean) => deliveryDrawerView(detail({ ...fields, terminal }), FLOWS, REPOSITORIES, FIXTURE_NOW)!.repos[0].state;
    expect([stateOf(false), stateOf(true)]).toEqual(['awaiting merge', 'PR open']);
  });

  it('does not attribute a chunk timeout to an uncorrelated repository settlement', () => {
    const view = deliveryDrawerView(detail({
      flow_record: [fact('fl_a', 'turn-ended', 5, { outcome: 'failure' })],
      bounces: [bounceView({ cause: 'poll-timeout' })],
    }), FLOWS, REPOSITORIES, FIXTURE_NOW)!;
    expect(view.repos[0].state).toBe('bounced · delivery failed');
    expect(deliveryHistory(detail({ bounces: [bounceView({ cause: 'poll-timeout' })] }), FORGES, FIXTURE_NOW)[0].text)
      .toBe('bounced · timed out');
  });

  it('retains future raw causes and outcomes beside the open-vocabulary label', () => {
    const entry = deliveryHistory(detail({
      bounces: [bounceView({ cause: { kind: 'unknown', raw: 'future-cause' }, envelope: JSON.stringify({ detail: 'raw diagnostic' }) })],
      flow_record: [{ ...fact('fl_a', 'turn-ended', 5, { outcome: 'failure' }), outcome: { kind: 'unknown', raw: 'future-outcome' } }],
    }), FORGES, FIXTURE_NOW);
    expect(entry.find((item) => item.bounce)?.text).toBe('bounced · future-cause');
    expect(entry.find((item) => item.bounce)?.bounce?.full).toBe('future-cause\nraw diagnostic');
    expect(entry.find((item) => item.rawOutcome === 'future-outcome')?.text).toBe('landing attempt future-outcome');
  });

  it('reads a turn or bounce the hub marks as rework waiting, in the repo block and the history, and any other bounce stale', () => {
    const repo = (outcome: 'conflict' | 'failure') => deliveryDrawerView(detail({ flow_record: [fact('fl_a', 'turn-ended', 5, { outcome })] }), FLOWS, REPOSITORIES, FIXTURE_NOW)!.repos[0];
    expect([repo('conflict').tone, repo('conflict').lastAttempt?.tone]).toEqual(['waiting', 'waiting']);
    expect([repo('failure').tone, repo('failure').lastAttempt?.tone]).toEqual(['stale', 'stale']);
    const history = deliveryHistory(detail({ flow_record: [fact('fl_a', 'turn-started', 6), fact('fl_a', 'turn-ended', 5, { outcome: 'conflict' })] }), FORGES, FIXTURE_NOW);
    expect(history.map((entry) => [entry.text, entry.tone])).toEqual([['landing attempt merge conflict', 'waiting']]);
    const bounces = deliveryHistory(detail({ bounces: [bounceView({ cause: 'conflict', rework: true }), bounceView({ cause: 'failure', recorded_at: fixtureInstant(-30) })] }), FORGES, FIXTURE_NOW);
    expect(bounces.map((entry) => [entry.text, entry.tone])).toEqual([
      ['bounced · delivery failed', 'needs'],
      ['bounced · merge conflict', 'waiting'],
    ]);
  });

  it('reads a landing with nothing to merge — no landed fact written — as its own landed entry, and a landing with one as the landed fact alone', () => {
    const noChanges = [fact('fl_a', 'submitted', 9), fact('fl_a', 'turn-started', 8), fact('fl_a', 'turn-ended', 7, { outcome: 'landed' }), fact('fl_a', 'withdrawn', 7, { outcome: 'landed' })];
    const history = deliveryHistory(detail({ flow_record: noChanges }), FORGES, FIXTURE_NOW);
    expect(history.map((entry) => [entry.text, entry.tone])).toEqual([
      ['landed · no changes', 'done'],
      ['queued', null],
    ]);
    const merged = [fact('fl_a', 'turn-started', 8), fact('fl_a', 'turn-ended', 7, { outcome: 'landed' }), fact('fl_a', 'landed', 7, { revision: '9f2c4e1a7b3d5860fedcba98' })];
    expect(texts(detail({ flow_record: merged }))).toEqual(['landed 9f2c4e1']);
  });

  it('folds a landing turn fenced off its routing — no verdict — into the landed entry its merge wrote', () => {
    const fenced = [fact('fl_a', 'turn-started', 8), fact('fl_a', 'landed', 7, { revision: '9f2c4e1a7b3d5860fedcba98' }), { ...fact('fl_a', 'turn-ended', 7, { outcome: 'landed' }), verdict: null }];
    const history = deliveryHistory(detail({ flow_record: fenced }), FORGES, FIXTURE_NOW);
    expect(history.map((entry) => [entry.text, entry.commit, entry.tone])).toEqual([['landed', '9f2c4e1', 'done']]);
  });

  it('keeps two repositories landing different commits at one moment as two entries', () => {
    const record = [fact('fl_a', 'landed', 7, { revision: '9f2c4e1a7b3d5860fedcba98' }), fact('fl_b', 'landed', 7, { revision: 'a1b2c3d4e5f60718293a4b5c' })];
    expect([...texts(detail({ flow_record: record }))].sort()).toEqual(['landed 9f2c4e1', 'landed a1b2c3d']);
  });

  it('sums the attempts and bounces, and spans the delivery from first submission to landing once every repository has landed', () => {
    const record = [fact('fl_a', 'submitted', 120), fact('fl_a', 'submitted', 60, { submission_id: 'sub_2' }), fact('fl_a', 'landed', 7)];
    const landed = deliveryDrawerView(detail({ flow_record: record, landed_repos: [landedRepoView()], bounces: [bounceView()] }), FLOWS, REPOSITORIES, FIXTURE_NOW)!;
    expect(landed.summary).toEqual({ attempts: 2, bounces: 1, span: '[1h 53m]', spanLanded: true, reposLanded: 1, reposTotal: 1 });

    const open = deliveryDrawerView(detail({ flow_record: record.slice(0, 2) }), FLOWS, REPOSITORIES, FIXTURE_NOW)!;
    expect(open.summary).toMatchObject({ span: '[2h 0m]', spanLanded: false, reposLanded: 0 });
    expect(deliveryDrawerView(detail({}), FLOWS, REPOSITORIES, FIXTURE_NOW)!.summary.span).toBeNull();
  });
});

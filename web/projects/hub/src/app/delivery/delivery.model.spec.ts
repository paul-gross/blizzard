import { domainStatusTone, type LaneStatus, namePartsText } from 'fleet/core';
import { toneColor } from 'fleet/kit';
import { domainBounce, domainLandedRepo, domainPr, FIXTURE_NOW, fixtureInstant } from 'fleet/testing';
import { describe, expect, it } from 'vitest';

import { deliveryChunk, deliveryFlow, deliveryFlowFact, deliveryRepository, deliveryWorkItems } from './delivery.builders';
import type { DeliveryBounceRecord, DeliveryChunk, DeliveryFlowFact, DeliveryFlowPlace } from './delivery.domain';
import {
  cardStageColor,
  stageTone,
  cardStageLabel,
  chunkLine,
  deliveryChunkIds,
  type DeliveryInputs,
  deliveryHoverTitle,
  deliveryList,
  deliveryState,
  deliveryWhen,
  findRow,
  toggledSelection,
} from './delivery.model';
import { rowLandingLabel } from './delivery-landing.model';

type KnownLaneStatus = Extract<LaneStatus, string>;

const MIN = 60;
const HOUR = 60 * MIN;

/** A chunk with the hub's status named as the lane's known word. */
const chunk = (id: string, fields: Partial<DeliveryChunk> & { status?: KnownLaneStatus } = {}): DeliveryChunk => {
  const { status = 'running', ...rest } = fields;
  return deliveryChunk({ chunk_id: id, laneStatus: status, ...rest });
};

const flow = (id: string, repositoryId: string) => deliveryFlow({ flow_id: id, repository_id: repositoryId });

const repository = (id: string, name: string) => deliveryRepository({ repository_id: id, name, repo: name });

/** What the hub sends a `turn-ended` fact for each outcome these fixtures use, as its `NOT_VERDICTS` and reserved waits
 * judge it: `landed` lands, the reserved waits wait, an interruption, a cut-off, an escalation, or a supersession
 * judges nothing, any other answer bounces, and a conflict bounces as rework. */
const JUDGED: Readonly<Record<string, Pick<DeliveryFlowFact, 'verdict' | 'wait' | 'rework'>>> = {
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
type KnownFactKind = Extract<DeliveryFlowFact['kind'], string>;
const judged = (kind: KnownFactKind, outcome: DeliveryFlowFact['outcome'] | undefined): Pick<DeliveryFlowFact, 'verdict' | 'wait' | 'rework'> => {
  if (kind !== 'turn-ended') return { verdict: null, wait: false, rework: false };
  const judgement = typeof outcome === 'string' ? JUDGED[outcome] : undefined;
  if (judgement === undefined) throw new Error(`no hub judgement for the turn outcome ${String(outcome)}`);
  return judgement;
};

let factId = 0;
/** A flow fact `secondsAgo` before the fixture's now. */
const fact = (flowId: string, chunkId: string, kind: KnownFactKind, secondsAgo: number, outcome: DeliveryFlowFact['outcome'] = null): DeliveryFlowFact =>
  deliveryFlowFact({
    id: ++factId,
    flow_id: flowId,
    chunk_id: chunkId,
    kind,
    at: fixtureInstant(-secondsAgo),
    outcome,
    revision: null,
    submission_id: `sub-${chunkId}`,
    ...judged(kind, outcome),
  });

const place = (flowId: string, position: number, state = 'waiting', fields: Partial<DeliveryFlowPlace> = {}): DeliveryFlowPlace => {
  const known = ['landing', 'next', 'waiting', 'polling', 'awaiting-merge', 'passed-over'].includes(state);
  return {
    flow_id: flowId,
    position,
    state: (known ? state : { kind: 'unknown', raw: state }) as DeliveryFlowPlace['state'],
    in_line: ['next', 'waiting', 'polling'].includes(state),
    branch: 'master',
    next_poll_at: null,
    repository_name: null,
    repository_slug: null,
    resource: `res-${flowId}`,
    ...fields,
  };
};

const FLOWS = [flow('fl_a', 'rp_a'), flow('fl_b', 'rp_b')];
const REPOSITORIES = [repository('rp_a', 'blizzard'), repository('rp_b', 'blizzard-context')];

/** The page's reads over `chunks`, every flow's facts newest first. */
function inputs(chunks: readonly DeliveryChunk[], fields: Partial<Omit<DeliveryInputs, 'facts'>> & { facts?: readonly DeliveryFlowFact[] } = {}): DeliveryInputs {
  const facts = new Map<string, DeliveryFlowFact[]>();
  for (const each of [...(fields.facts ?? [])].sort((a, b) => b.at.localeCompare(a.at))) facts.set(each.flow_id, [...(facts.get(each.flow_id) ?? []), each]);
  return {
    flows: FLOWS,
    repositories: REPOSITORIES,
    workItems: new Map(),
    projectColors: null,
    runnerHosts: new Map(),
    now: FIXTURE_NOW,
    ...fields,
    chunks,
    facts,
  };
}

const delivering = (i: DeliveryInputs) => deliveryList(i).delivering;
const only = (i: DeliveryInputs) => {
  const rows = [...deliveryList(i).delivering, ...deliveryList(i).delivered];
  expect(rows).toHaveLength(1);
  return rows[0];
};

describe('the chunks the page reads', () => {
  const CHUNKS = [
    chunk('ch_pr', { open_prs: [domainPr()] }),
    chunk('ch_place', { flow_places: [place('fl_a', 1)] }),
    chunk('ch_merge', { status: 'waiting_on_human', awaiting_external_merge: true }),
    chunk('ch_landed', { landed: true, status: 'done' }),
    chunk('ch_idle', { status: 'ready' }),
  ];

  it('reads titles for every chunk that can hold a row, and every running chunk', () => {
    const facts = new Map([['fl_a', [fact('fl_a', 'ch_onflow', 'turn-ended', MIN, 'failure')]]]);
    const chunks = [...CHUNKS, chunk('ch_run'), chunk('ch_onflow', { status: 'needs_human' }), chunk('ch_bounced', { status: 'needs_human', latest_bounce: domainBounce() })];
    expect(deliveryChunkIds(chunks, facts)).toEqual(['ch_pr', 'ch_place', 'ch_merge', 'ch_landed', 'ch_run', 'ch_onflow', 'ch_bounced']);
  });

  it('reads the titles of every chunk the list draws a row for', () => {
    const chunks = [...CHUNKS, chunk('ch_bounced', { status: 'needs_human', latest_bounce: domainBounce({ recorded_at: fixtureInstant(-MIN) }), bounce_count: 1 })];
    const read = inputs(chunks);
    const rows = [...deliveryList(read).delivering, ...deliveryList(read).delivered].map((row) => row.chunk.chunkId);
    expect(rows).toContain('ch_bounced');
    expect(deliveryChunkIds(chunks, read.facts)).toEqual(expect.arrayContaining(rows));
  });
});

describe('a row\'s stage', () => {
  it('reads an open PR, or an awaited merge, as PR open', () => {
    expect(only(inputs([chunk('ch_1', { open_prs: [domainPr()] })])).stage).toBe(0);
    expect(only(inputs([chunk('ch_1', { awaiting_external_merge: true })])).stage).toBe(0);
  });

  it('reads a place on any flow as in line, and a landing place as landing', () => {
    expect(only(inputs([chunk('ch_1', { flow_places: [place('fl_a', 2)] })])).stage).toBe(1);
    expect(only(inputs([chunk('ch_1', { flow_places: [place('fl_a', 2), place('fl_b', 0, 'landing')] })])).stage).toBe(2);
  });

  it('reads a chunk landed on every repository it delivers to as landed', () => {
    const all = deliveryList(inputs([chunk('ch_1', { landed: true, status: 'done', landed_count: 2, landing_total: 2, landed_repos: [domainLandedRepo()] })]));
    expect(all.delivered.map((row) => [row.chunk.chunkId, row.stage, row.landing])).toEqual([['ch_1', 3, null]]);
  });

  it('reads a chunk with a repository still to land by the stage that repository reached, kept with the delivering', () => {
    const partial = deliveryList(inputs([chunk('ch_1', { landed: true, status: 'delivering', landed_count: 2, landing_total: 3, landed_repos: [domainLandedRepo()], flow_places: [place('fl_b', 1)] })]));
    expect(partial.delivered).toEqual([]);
    expect(partial.delivering.map((row) => [row.stage, row.landing])).toEqual([[1, { landed: 2, total: 3 }]]);
  });

  it('keeps a partly landed chunk listed while its remaining repository holds no place and opened no PR', () => {
    const row = only(inputs([chunk('ch_1', { landed: true, status: 'delivering', landed_count: 1, landing_total: 2, landed_repos: [domainLandedRepo()] })]));
    expect([row.stage, row.landing]).toEqual([-1, { landed: 1, total: 2 }]);
  });

  it('reads a repository resolved as needing no code as no repository left, so the chunk reads landed', () => {
    // The hub leaves a no-code repository out of its total: one landed of one, though two were declared.
    const list = deliveryList(inputs([chunk('ch_1', { landed: true, status: 'done', landed_count: 1, landing_total: 1, landed_repos: [domainLandedRepo()] })]));
    expect(list.delivered.map((row) => row.chunk.chunkId)).toEqual(['ch_1']);
  });

  it('lists a chunk that ended partly landed with the delivered, as ended rather than landed, with its open PR', () => {
    for (const status of ['done', 'stopped'] as const) {
      const list = deliveryList(inputs([chunk('ch_1', { landed: true, terminal: true, status, landed_count: 1, landing_total: 2, landed_repos: [domainLandedRepo()], open_prs: [domainPr({ number: 7 })] })]));
      expect(list.delivering).toEqual([]);
      const [row] = list.delivered;
      expect([row.ended, row.landing, rowLandingLabel(row), cardStageLabel(row), stageTone(row)]).toEqual([true, { landed: 1, total: 2 }, 'ended, landed 1 of 2', 'ended, landed 1 of 2', 'idle']);
      expect(row.stage).toBeLessThan(3);
      expect(row.statusColor).not.toBe(toneColor(domainStatusTone('done')));
      expect(row.links.map((link) => [link.kind, link.text])).toEqual([['pr', '#7'], ['commit', '9f2c4e1']]);
      expect(row.icon).toEqual(status === 'stopped' ? { lane: 'done', status: 'stopped' } : { lane: 'ended', status: 'done' });
    }
  });

  it('reads a turn that landed with nothing to merge as landed once nothing is left to land', () => {
    // Every repo needing no code: the hub reads it unlanded, none of none.
    const list = deliveryList(inputs([chunk('ch_1', { landed: false, landed_count: 0, landing_total: 0 })], { facts: [fact('fl_a', 'ch_1', 'turn-ended', MIN, 'landed')] }));
    expect(list.delivering).toEqual([]);
    expect(list.delivered.map((row) => [row.chunk.chunkId, row.stage])).toEqual([['ch_1', 3]]);
  });

  it('lists a chunk that ended with nothing landed and an open PR as ended, with the finished', () => {
    const list = deliveryList(inputs([chunk('ch_1', { landed: false, terminal: true, status: 'stopped', open_prs: [domainPr({ number: 7 })] })]));
    expect(list.delivering).toEqual([]);
    const [row] = list.delivered;
    expect([row.ended, row.landing, cardStageLabel(row), stageTone(row), row.icon]).toEqual([true, null, 'ended', 'idle', { lane: 'done', status: 'stopped' }]);
    expect(row.links.map((link) => [link.kind, link.text])).toEqual([['pr', '#7']]);
  });

  it('reads a turn the hub judged landed as landed, though it left no landed repository, and an ended chunk as finished', () => {
    const list = deliveryList(inputs([
      chunk('ch_1'),
      chunk('ch_2', { status: 'done', terminal: true, open_prs: [domainPr()] }),
      chunk('ch_3', { landed: true }),
    ], { facts: [fact('fl_a', 'ch_1', 'turn-ended', MIN, 'landed')] }));
    expect(list.delivering).toEqual([]);
    expect(list.delivered.map((row) => [row.chunk.chunkId, row.stage, row.ended]).sort()).toEqual([['ch_1', 3, false], ['ch_2', 0, true], ['ch_3', 3, false]]);
  });

  it('lists no row for a chunk with no footprint and no bounce', () => {
    expect(deliveryList(inputs([chunk('ch_1')]))).toEqual({ delivering: [], delivered: [] });
  });
});

describe('a row\'s bounce', () => {
  const ENVELOPE = JSON.stringify({ cause: 'failure', detail: 'pre-release checks failed in `lint`', unlanded: [] });
  const bounced = (minutesAgo: number, fields: Partial<DeliveryChunk> & { status?: KnownLaneStatus } = {}) =>
    chunk('ch_1', { latest_bounce: domainBounce({ cause: 'failure', envelope: ENVELOPE, recorded_at: fixtureInstant(-minutesAgo * MIN) }), bounce_count: 2, ...fields });

  it('reads the hub\'s latest bounce, its reason without code ticks, and the chunk\'s bounce count', () => {
    const row = only(inputs([bounced(50, { open_prs: [domainPr()] })]));
    expect(row.bounce).toMatchObject({ cause: 'failure', reason: 'pre-release checks failed in lint', count: 2, at: fixtureInstant(-50 * MIN) });
    expect(row.bounce?.title).toContain('failure\npre-release checks failed in lint');
    expect(row.statusColor).toBe(toneColor('stale'));
  });

  it('reads the bounce, not the turn that wrote it a moment later, as the row\'s one bounce', () => {
    const turnEnd = { ...fact('fl_a', 'ch_1', 'turn-ended', 0, 'failure'), at: new Date(Date.parse(fixtureInstant(-50 * MIN)) + 3).toISOString() };
    const row = only(inputs([bounced(50, { bounce_count: 1, open_prs: [domainPr()] })], { facts: [turnEnd] }));
    expect(row.bounce).toMatchObject({ cause: 'failure', reason: 'pre-release checks failed in lint', count: 1 });
    expect(row.bounce?.title).not.toContain('No bounce recorded');
  });

  it('drops the bounce once the chunk is back in line — resubmitted, the bounce is history — or has landed', () => {
    const placed = only(inputs([bounced(5, { flow_places: [place('fl_a', 1)] })]));
    expect(placed.bounce).toBeNull();
    expect(placed.statusColor).toBe(toneColor(domainStatusTone('running')));
    expect(only(inputs([bounced(5, { landed: true, status: 'done' })])).bounce).toBeNull();
  });

  it('keeps a footprintless chunk\'s bounce for a day, and one with an open change however old', () => {
    expect(only(inputs([bounced(23 * 60)])).stage).toBe(-1);
    expect(delivering(inputs([bounced(25 * 60)]))).toEqual([]);
    expect(only(inputs([bounced(25 * 60, { open_prs: [domainPr()] })])).bounce?.cause).toBe('failure');
  });

  it('keeps a partly landed chunk\'s bounce however old, its remaining repo having opened no PR', () => {
    const row = only(inputs([bounced(25 * 60, { landed: true, landed_count: 1, landing_total: 2, landed_repos: [domainLandedRepo()] })]));
    expect([row.bounce?.cause, row.landing]).toEqual(['failure', { landed: 1, total: 2 }]);
  });

  it('names the bounce withdrawn as the hub records it, whatever the flow record holds', () => {
    const withdrawn = (bounce: Partial<DeliveryBounceRecord>, facts: readonly DeliveryFlowFact[] = []) =>
      only(inputs([chunk('ch_1', { open_prs: [domainPr()], latest_bounce: domainBounce({ cause: 'failure', envelope: ENVELOPE, recorded_at: fixtureInstant(-50 * MIN), ...bounce }), bounce_count: 1 })], { facts }));
    const row = withdrawn({ withdrawn: true });
    expect(row.bounce?.withdrawn).toBe(true);
    expect(cardStageLabel(row)).toBe('delivery failed · withdrawn');
    const turn = fact('fl_a', 'ch_1', 'turn-ended', 50 * MIN, 'failure');
    const withdrawal = { ...fact('fl_a', 'ch_1', 'withdrawn', 50 * MIN, 'failure'), at: turn.at };
    expect(withdrawn({ withdrawn: false }, [turn, withdrawal]).bounce?.withdrawn).toBe(false);
    expect(withdrawn({}).bounce?.withdrawn).toBe(false);
  });

  it('falls back to the recorded cause when an envelope has no detail', () => {
    const row = only(inputs([bounced(5, { open_prs: [domainPr()], latest_bounce: domainBounce({ cause: 'failure', envelope: JSON.stringify({ cause: 'failure' }), recorded_at: fixtureInstant(-5 * MIN) }) })]));
    expect(row.bounce?.reason).toBe('failure');
    expect(row.bounce?.compact).toEqual({ identity: null, reason: 'failure', full: 'failure' });
    expect(row.bounce?.title.split('\n')).toHaveLength(2);
  });

  it('reads no bounce from a turn the hub judged bounced with no bounce recorded', () => {
    expect(delivering(inputs([chunk('ch_1')], { facts: [fact('fl_a', 'ch_1', 'turn-ended', MIN, 'failure')] }))).toEqual([]);
  });
});

describe('a vocabulary value this build does not list', () => {
  const unknownFact = (verdict: DeliveryFlowFact['verdict'], kind: DeliveryFlowFact['kind']): DeliveryFlowFact =>
    deliveryFlowFact({ id: ++factId, chunk_id: 'ch_1', flow_id: 'fl_a', at: fixtureInstant(-MIN), kind, verdict, submission_id: 'sub-ch_1' });

  it('counts an unknown place state as in line when the hub says so, not as landing', () => {
    const row = only(inputs([chunk('ch_1', { flow_places: [place('fl_a', 1, 'mystery', { in_line: true })] })]));
    expect(row.stage).toBe(1);
    expect(row.line?.best).toBe('#1');
  });

  it('lands no row, and moves no stage, for an unknown fact kind or verdict', () => {
    const odd = unknownFact({ kind: 'unknown', raw: 'maybe' }, { kind: 'unknown', raw: 'rewound' });
    const row = only(inputs([chunk('ch_1', { open_prs: [domainPr()] })], { facts: [odd] }));
    expect(row.stage).toBe(0);
    const landedChunk = only(inputs([chunk('ch_1', { landed: true, status: 'done' })], { facts: [odd] }));
    expect(landedChunk.at).toBe(null);
  });
});

describe('the list\'s read state', () => {
  const settled = { isPending: () => false, isError: () => false };
  const list = deliveryList(inputs([chunk('ch_1', { open_prs: [domainPr()] })]));
  const read = (size: number, pending: boolean) => ({ facts: new Map(Array.from({ length: size }, (_, i) => [`fl_${i}`, []])), pending });

  it('loads until the first of the flows\' records is read, and not again when another flow\'s record is', () => {
    expect(deliveryState([settled], read(0, true), list)).toBe('loading');
    expect(deliveryState([settled], read(1, true), list)).toBe('ready');
  });

  it('answers the reads\' own pending and error, and empty for a list with no row', () => {
    expect(deliveryState([{ isPending: () => true, isError: () => false }], read(1, false), list)).toBe('loading');
    expect(deliveryState([{ isPending: () => false, isError: () => true }], read(1, false), list)).toBe('error');
    expect(deliveryState([settled], read(0, false), { delivering: [], delivered: [] })).toBe('empty');
  });
});

describe('the phone\'s cards', () => {
  it('names a bounce, a place in line, or the furthest stage, and colours it', () => {
    const bounce = only(inputs([chunk('ch_1', { open_prs: [domainPr()], latest_bounce: domainBounce({ cause: 'conflict', recorded_at: fixtureInstant(-MIN) }), bounce_count: 1 })]));
    const inLine = only(inputs([chunk('ch_1', { flow_places: [place('fl_a', 2)] })]));
    const landed = only(inputs([chunk('ch_1', { landed: true, status: 'done' })]));
    expect([bounce, inLine, landed].map(cardStageLabel)).toEqual(['merge conflict', 'in line #2', 'landed']);
    expect([bounce, inLine, landed].map(cardStageColor)).toEqual([toneColor('stale'), toneColor('spawning'), toneColor('done')]);
    expect([bounce, inLine, landed].map(stageTone)).toEqual(['stale', 'spawning', 'done']);
  });

  it('names a partly landed chunk\'s count apart from landed, with its remaining repository\'s place or bounce', () => {
    const fields = { landed: true, status: 'delivering' as const, landed_count: 2, landing_total: 3, landed_repos: [domainLandedRepo()] };
    const inLine = only(inputs([chunk('ch_1', { ...fields, flow_places: [place('fl_a', 2)] })]));
    const awaiting = only(inputs([chunk('ch_1', { ...fields, flow_places: [place('fl_a', 1, 'awaiting-merge')], open_prs: [domainPr()], awaiting_external_merge: true })]));
    const bounced = only(inputs([chunk('ch_1', { ...fields, open_prs: [domainPr()], latest_bounce: domainBounce({ cause: 'conflict', recorded_at: fixtureInstant(-MIN) }), bounce_count: 1 })]));
    expect([inLine, awaiting, bounced].map(cardStageLabel)).toEqual(['partly landed 2 of 3 · in line #2', 'partly landed 2 of 3', 'partly landed 2 of 3 · merge conflict']);
    expect([inLine, awaiting, bounced].map(stageTone)).toEqual(['waiting', 'waiting', 'stale']);
    expect(stageTone(inLine)).not.toBe(stageTone(only(inputs([chunk('ch_1', { landed: true, status: 'done' })]))));
  });

  it('draws a row with no stage in the idle tone', () => {
    expect(stageTone({ ...only(inputs([chunk('ch_1', { flow_places: [place('fl_a', 2)] })])), stage: -1 })).toBe('idle');
  });
});

describe('the list\'s order', () => {
  it('splits the delivering from the delivered, each newest first, an undated row last', () => {
    const chunks = [
      chunk('ch_old', { open_prs: [domainPr()] }),
      chunk('ch_undated', { open_prs: [domainPr()] }),
      chunk('ch_new', { flow_places: [place('fl_a', 1)] }),
      chunk('ch_land_old', { landed: true, status: 'done', completed_at: fixtureInstant(-5 * HOUR) }),
      chunk('ch_land_new', { landed: true, status: 'done', completed_at: fixtureInstant(-9 * HOUR) }),
    ];
    const list = deliveryList(
      inputs(chunks, {
        facts: [fact('fl_a', 'ch_old', 'submitted', 3 * HOUR), fact('fl_a', 'ch_new', 'submitted', HOUR), fact('fl_b', 'ch_land_new', 'landed', 2 * HOUR)],
      }),
    );
    expect(list.delivering.map((row) => row.chunk.chunkId)).toEqual(['ch_new', 'ch_old', 'ch_undated']);
    expect(list.delivered.map((row) => row.chunk.chunkId)).toEqual(['ch_land_new', 'ch_land_old']);
    expect(list.delivered[0].at).toBe(fixtureInstant(-2 * HOUR));
    expect(list.delivered[1].at).toBe(fixtureInstant(-5 * HOUR));
  });

  it('finds a listed row by chunk id across both runs, and nothing for none', () => {
    const list = deliveryList(inputs([chunk('ch_pr', { open_prs: [domainPr()] }), chunk('ch_done', { landed: true, status: 'done' })]));
    expect(findRow(list, 'ch_done')?.chunk.chunkId).toBe('ch_done');
    expect(findRow(list, 'ch_missing')).toBeNull();
    expect(findRow(list, null)).toBeNull();
  });

  it('toggles a pick off when the picked row is picked again', () => {
    expect(toggledSelection(null, 'ch_1')).toBe('ch_1');
    expect(toggledSelection('ch_2', 'ch_1')).toBe('ch_1');
    expect(toggledSelection('ch_1', 'ch_1')).toBeNull();
  });
});

describe('a row\'s line, links, step and icon', () => {
  it('names the best place, and every flow\'s place by repository only when there are several', () => {
    const multi = chunk('ch_1', { flow_places: [place('fl_a', 2), place('fl_b', 1), place('fl_x', 0, 'landing')] });
    expect(chunkLine(multi, inputs([multi]))).toEqual({ best: '#1', perRepo: '1st on blizzard-context · 2nd on blizzard' });
    const single = chunk('ch_1', { flow_places: [place('fl_a', 3)] });
    expect(chunkLine(single, inputs([single]))).toEqual({ best: '#3', perRepo: null });
  });

  it('holds no line while every place is landing, awaiting a merge or passed over', () => {
    const off = chunk('ch_1', { flow_places: [place('fl_a', 0, 'landing'), place('fl_b', 1, 'awaiting-merge'), place('fl_a', 2, 'passed-over')] });
    expect(chunkLine(off, inputs([off]))).toBeNull();
  });

  it('falls back to the place\'s own repository name for a flow it does not know', () => {
    const unknown = chunk('ch_1', { flow_places: [place('fl_a', 1), place('fl_z', 2, 'waiting', { repository_name: 'toy-api' })] });
    expect(chunkLine(unknown, inputs([unknown]))?.perRepo).toBe('1st on blizzard · 2nd on toy-api');
  });

  it('links an in-flight row\'s open PRs, and a landed row\'s commits then its merged PRs', () => {
    const open = only(inputs([chunk('ch_1', { open_prs: [domainPr({ number: 7 })] })]));
    expect(open.links).toEqual([{ kind: 'pr', repo: 'blizzard', text: '#7', url: domainPr().url, title: 'paul-gross/blizzard#7' }]);
    const landed = only(inputs([chunk('ch_1', { landed: true, status: 'done', landed_repos: [domainLandedRepo()], closed_prs: [domainPr({ number: 8 })] })]));
    expect(landed.links.map((link) => [link.kind, link.text])).toEqual([['commit', '9f2c4e1'], ['pr', '#8']]);
  });

  it('links a partly landed row\'s open PR as well as its landed commits', () => {
    const row = only(inputs([chunk('ch_1', { landed: true, status: 'delivering', landed_count: 1, landing_total: 2, landed_repos: [domainLandedRepo()], open_prs: [domainPr({ number: 7 })] })]));
    expect(row.links.map((link) => [link.kind, link.text])).toEqual([['pr', '#7'], ['commit', '9f2c4e1']]);
  });

  it('keeps the last step as the fallback for a graph stop mark', () => {
    const stopped = chunk('ch_1', { status: 'stopped', terminal: true, open_prs: [domainPr()], graph_id: 'gr_1', graph_name: 'release', current_node_name: 'build' });
    const { step } = only(inputs([stopped]));
    expect(namePartsText(step)).toBe('release/build');
    expect(step.at(-1)?.of).toEqual({ owner: 'stopped', id: 'gr_1' });
  });

  it('writes the step as graph/node · host/runner, the runner only while one holds it', () => {
    const held = chunk('ch_1', { open_prs: [domainPr()], current_node_name: 'deliver', graph_name: 'adv-dwf', runner_id: 'rn_1', runner_name: 'r-claude' });
    expect(namePartsText(only(inputs([held], { runnerHosts: new Map([['rn_1', 'xps']]) })).step)).toBe('adv-dwf/deliver · xps/r-claude');
    expect(namePartsText(only(inputs([chunk('ch_1', { open_prs: [domainPr()], current_node_name: 'deliver' })])).step)).toBe('deliver');
    expect(only(inputs([chunk('ch_1', { open_prs: [domainPr()] })])).step).toEqual([]);
  });

  it('keeps human-waiting and stopped icons, draws other in-flight chunks as running, an ended one never done, and landed ones as done', () => {
    expect(only(inputs([chunk('ch_1', { status: 'needs_human', open_prs: [domainPr()] })])).icon).toEqual({ lane: 'needs', status: 'needs_human' });
    expect(only(inputs([chunk('ch_1', { status: 'delivering', open_prs: [domainPr()] })])).icon).toEqual({ lane: 'running', status: 'running' });
    expect(only(inputs([chunk('ch_1', { status: 'done', terminal: true, open_prs: [domainPr()] })])).icon).toEqual({ lane: 'ended', status: 'done' });
    expect(only(inputs([chunk('ch_1', { status: 'stopped', terminal: true, open_prs: [domainPr()] })])).icon).toEqual({ lane: 'done', status: 'stopped' });
    expect(only(inputs([chunk('ch_1', { landed: true, status: 'done' })])).icon).toEqual({ lane: 'done', status: 'done' });
  });

  it('uses the projected status for title reads, lane and tone, including unknown statuses', () => {
    const projected = chunk('ch_1', { status: 'needs_human', open_prs: [domainPr()] });
    const row = only(inputs([projected]));
    expect(row.icon).toEqual({ lane: 'needs', status: 'needs_human' });
    expect(row.statusColor).toBe(toneColor('needs'));
    expect(deliveryChunkIds([{ ...projected, open_prs: [], laneStatus: 'running' }], new Map())).toEqual(['ch_1']);
    const unknown = only(inputs([{ ...projected, laneStatus: { kind: 'unknown', raw: 'future' } }]));
    expect(unknown.icon).toEqual({ lane: 'running', status: 'running' });
    expect(unknown.statusColor).toBe(toneColor('idle'));
  });

  it('holds a title skeleton until the chunk\'s work items are read', () => {
    const pr = chunk('ch_1', { open_prs: [domainPr()] });
    expect(only(inputs([pr])).chunk.titlesPending).toBe(true);
    expect(only(inputs([pr], { workItems: new Map([['ch_1', deliveryWorkItems({ items: [] })]]) })).chunk.titlesPending).toBe(false);
  });
});

describe('chunkLine on the hub\'s classification', () => {
  it('lists only the places the hub affirms are in line, an unknown state included', () => {
    const unknown = place('fl_a', 2, 'mystery', { in_line: false });
    const affirmed = place('fl_b', 4, 'mystery', { in_line: true });
    const chunkA = chunk('ch_1', { flow_places: [unknown] });
    const chunkB = chunk('ch_2', { flow_places: [unknown, affirmed] });
    expect(chunkLine(chunkA, inputs([chunkA]))).toBeNull();
    expect(chunkLine(chunkB, inputs([chunkB]))?.best).toBe('#4');
  });

  it('lists no place lacking in_line', () => {
    const bare = { ...place('fl_a', 2, 'waiting'), in_line: undefined } as unknown as DeliveryFlowPlace;
    const c = chunk('ch_1', { flow_places: [bare] });
    expect(chunkLine(c, inputs([c]))).toBeNull();
  });
});

describe('deliveryWhen', () => {
  const now = new Date(2026, 0, 15, 12, 0).getTime();
  const at = (...parts: [number, number, number, number]) => new Date(2026, 0, parts[0], parts[1], parts[2], parts[3]).toISOString();

  it('draws a same-day instant by its time alone', () => {
    expect(deliveryWhen(at(15, 9, 30, 0), now)).toMatchObject({ day: null, time: '09:30' });
  });

  it('heads yesterday\'s instant Yesterday, and an older one with its date', () => {
    expect(deliveryWhen(at(14, 23, 52, 0), now)).toMatchObject({ day: 'Yesterday', time: '23:52' });
    expect(deliveryWhen(at(10, 8, 5, 0), now)).toMatchObject({ day: '2026/01/10', time: '08:05' });
  });

  it('draws nothing for no instant, or an unreadable one', () => {
    expect(deliveryWhen(null, now)).toBeNull();
    expect(deliveryWhen('not a date', now)).toBeNull();
  });
});

describe('deliveryHoverTitle', () => {
  const failed = { label: 'hub#1', title: null, failure: 'rate limited' };
  const row = (bounce: string | null, lines: readonly (typeof failed)[]) => ({
    bounce: bounce === null ? null : ({ title: bounce } as NonNullable<Parameters<typeof deliveryHoverTitle>[0]['bounce']>),
    chunk: { chunkId: 'ch_1', shortId: 'C-1', lines, titlesPending: false, tint: null, projectName: null },
  });

  it("joins the bounce's account and the failed lines' messages, or answers null for neither", () => {
    expect(deliveryHoverTitle(row('conflict', [failed]))).toBe('conflict\nrate limited');
    expect(deliveryHoverTitle(row('conflict', []))).toBe('conflict');
    expect(deliveryHoverTitle(row(null, [failed]))).toBe('rate limited');
    expect(deliveryHoverTitle(row(null, []))).toBeNull();
  });
});

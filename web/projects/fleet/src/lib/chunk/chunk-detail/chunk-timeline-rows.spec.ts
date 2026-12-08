import type { ChunkDetail } from '../chunk-page/chunk-detail.model';
import { domainBounce as bounceView, domainChunkDetail as chunkDetail, domainTransition as transitionView } from 'fleet/testing';
import { deriveActiveRow, deriveHistoryRows, deriveMultiGraph, rowChoice, rowMark, usageForStep } from './chunk-timeline-rows';
import { openUnknown } from '../../core/open-vocabulary.domain';

const BASE: ChunkDetail = chunkDetail({
  chunk_id: 'ch_01rows00000000000000000000000',
  graph_id: 'gr_2',
  graph_name: 'second',
  status: 'running',
  current_node_id: 'nd_build',
  latest_epoch: 3,
  work_refs: [],
  artifacts: [],
  history: [
    transitionView({ from_node_id: 'nd_build', to_node_id: 'nd_review', choice_name: 'pass', epoch: 1, recorded_at: '2026-07-13T00:00:01Z', from_node_name: null, to_node_name: null, graph_id: 'gr_2', graph_name: null }),
    transitionView({ from_node_id: 'nd_review', to_node_id: 'nd_build', choice_name: 'fail', epoch: 2, recorded_at: '2026-07-13T00:00:05Z', from_node_name: null, to_node_name: null, graph_id: 'gr_2', graph_name: null }),
  ],
  migrations: [
    {
      epoch: 2,
      from_graph_id: 'gr_1',
      from_node_id: 'nd_review',
      to_graph_id: 'gr_2',
      landed_node_id: 'nd_build',
      source: 'authored-edge',
      choice_name: 'escalate',
      recorded_at: '2026-07-13T00:00:03Z',
      from_graph_name: null,
      from_node_name: null,
      landed_node_name: null,
      model: null,
      to_graph_name: null,
    },
  ],
  bounces: [{ cause: openUnknown('schema-mismatch'), envelope: '{"cause":"schema-mismatch","detail":"verdict `???` is not a choice"}', recorded_at: '2026-07-13T00:00:02Z', withdrawn: false, rework: false }],
  restarts: [
    {
      epoch: 3,
      graph_id: 'gr_2',
      graph_name: 'second',
      from_node_id: 'nd_build',
      from_node_name: 'build',
      to_node_id: 'nd_plan',
      to_node_name: 'plan',
      restarted_by: 'operator@example.test',
      recorded_at: '2026-07-13T00:00:04Z',
      decision_id: null,
      note: null,
      from_graph_id: null,
      from_graph_name: null,
    },
  ],
  current_node_name: null,
});

const NOW = new Date(2026, 6, 13, 12, 0);

describe('deriveHistoryRows', () => {
  it('interleaves transitions, migrations, bounces and restarts by recorded_at', () => {
    expect(deriveHistoryRows(BASE, NOW).map((r) => r.kind)).toEqual(['transition', 'bounce', 'migration', 'restart', 'transition']);
  });

  it('stamps a row as Yesterday from the supplied now alone', () => {
    const dayAfter = new Date(Date.parse('2026-07-13T00:00:00Z') + 86_400_000);
    expect(deriveHistoryRows(BASE, dayAfter).some((r) => r.when.startsWith('Yesterday '))).toBe(true);
  });

  it('keys neither a bounce nor a restart', () => {
    const rows = deriveHistoryRows(BASE, NOW).filter((r) => r.kind === 'bounce' || r.kind === 'restart');
    expect(rows.map((r) => r.key)).toEqual([null, null]);
  });

  it('reads a bounce as its cause with the readable reason as its title, routing nowhere', () => {
    const bounce = deriveHistoryRows(BASE, NOW).find((r) => r.kind === 'bounce')!;
    expect(bounce).toMatchObject({ verdict: 'schema-mismatch', title: 'verdict ??? is not a choice', toName: null, epoch: null });
    expect(rowMark(bounce)).toBe('');
    expect(rowChoice(bounce)).toBe('bounced');
  });

  it.each(['{}', ''])('keeps the recorded cause when the bounce envelope has no account: %s', (envelope) => {
    const detail = chunkDetail({ ...BASE, bounces: [bounceView({ cause: 'poll-timeout', envelope })] });
    const bounce = deriveHistoryRows(detail, NOW).find((r) => r.kind === 'bounce')!;
    expect(bounce.title).toBe('poll-timeout');
    expect(bounce.bounce).toEqual({ identity: null, reason: 'poll-timeout', full: 'poll-timeout' });
  });

  it('preserves a nonempty unknown JSON diagnostic in the bounce and its title', () => {
    const raw = '{"error":"permission denied","code":403}';
    const detail = { ...BASE, bounces: [{ cause: openUnknown('x'), envelope: raw, recorded_at: '2026-07-13T00:00:02Z', withdrawn: false, rework: false }] } as ChunkDetail;
    const bounce = deriveHistoryRows(detail, NOW).find((r) => r.kind === 'bounce')!;
    expect(bounce.title).toBe(raw);
    expect(bounce.bounce).toEqual({ identity: null, reason: raw, full: raw });
  });

  it('reads a same-graph restart as from → to, by its operator, with no usage of its own', () => {
    const detail = {
      ...BASE,
      usage: [{ node_id: 'nd_build', epoch: 3, kind: 'spawn', model: 'm', input_tokens: 1, output_tokens: 1, cache_read_tokens: 0, cache_create_tokens: 0, cost_usd: 0.01 }],
    } as ChunkDetail;
    const restart = deriveHistoryRows(detail, NOW).find((r) => r.kind === 'restart')!;
    expect(restart).toMatchObject({ nodeName: 'build', toName: 'plan', actor: 'operator@example.test', crossesGraph: false });
    expect(rowChoice(restart)).toBe('restarted');
    expect(usageForStep(detail, restart)).toBeNull();
  });

  it('folds a cross-graph restart’s own migration into the one restart row', () => {
    const detail = {
      ...BASE,
      migrations: [
        ...BASE.migrations!,
        {
          epoch: 3,
          from_graph_id: 'gr_1',
          from_node_id: 'nd_build',
          to_graph_id: 'gr_2',
          landed_node_id: 'nd_plan',
          source: 'restart',
          recorded_at: '2026-07-13T00:00:04Z',
        },
      ],
      restarts: [{ ...BASE.restarts![0], from_graph_id: 'gr_1', from_graph_name: 'first' }],
    } as ChunkDetail;
    const rows = deriveHistoryRows(detail, NOW);
    expect(rows.filter((r) => r.kind === 'migration')).toHaveLength(1);
    const restart = rows.find((r) => r.kind === 'restart')!;
    expect(restart).toMatchObject({ graphName: 'first', graphId: 'gr_1', toName: 'second/plan', crossesGraph: true });
  });

  it('counts a graph-crossing restart as multi-graph on its own', () => {
    const detail = {
      ...BASE,
      history: [],
      migrations: [],
      bounces: [],
      restarts: [{ ...BASE.restarts![0], from_graph_id: 'gr_1' }],
    } as ChunkDetail;
    expect(deriveMultiGraph(deriveHistoryRows(detail, NOW))).toBe(true);
  });

  it('renders unchanged when bounces and restarts are absent', () => {
    const rest = { ...BASE, bounces: [], restarts: [] };
    expect(deriveHistoryRows(rest, NOW).map((r) => r.kind)).toEqual(['transition', 'migration', 'transition']);
  });
});

describe('deriveActiveRow', () => {
  it('renders the in-flight verb for a status with a node mid-flight', () => {
    expect(deriveActiveRow({ ...BASE, status: 'running', history: [] })).toMatchObject({ nodeId: 'nd_build', choice: 'run', label: 'run' });
    expect(deriveActiveRow({ ...BASE, status: 'needs_human', history: [] })).toMatchObject({ choice: 'needs-human', label: 'needs human' });
  });

  it('renders no row for a status with no node mid-flight', () => {
    for (const status of ['not_ready', 'ready', 'stopped', 'done'] as const) {
      expect(deriveActiveRow({ ...BASE, status: status })).toBeNull();
    }
  });

  it('renders no row for a status the client does not know', () => {
    expect(deriveActiveRow({ ...BASE, status: { kind: 'unknown', raw: 'archived' } })).toBeNull();
  });
});

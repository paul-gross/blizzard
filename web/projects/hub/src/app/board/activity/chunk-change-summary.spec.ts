import { HubChunkCauseKind } from 'fleet/shell';
import { summarizeChunkChange } from './chunk-change-summary';
import { type LoggedEvent } from '../../core/live/hub-live-updates';

/** No runner's host known — every runner keeps its compact-id name. */
const NO_HOSTS: ReadonlyMap<string, string> = new Map();

type ChunkChangedData = LoggedEvent['data'];

describe('summarizeChunkChange', () => {
  it('renders the cause and runner rather than current state', () => {
    const data: ChunkChangedData = {
      chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYN1RJ1',
      status: 'failed',
      prev_status: 'running',
      prev_node: 'review',
      node: 'build',
      runner_id: 'rn_01KXKVVF1J3D6H6VYZ3XYNABF3',
      runner_name: 'r-claude',
      cause: 'node-completed',
      graph_id: 'gr_01KXKVVF1J3D6H6VYZ3XYN0001',
    };
    const summary = summarizeChunkChange(data, NO_HOSTS);
    expect(summary.transition).toBe('C-1RJ1 completed');
    expect(summary.runner).toBe('R-ABF3.r-claude');
  });

  const wording: Readonly<Record<HubChunkCauseKind, string>> = {
    minted: 'minted',
    promoted: 'promoted',
    demoted: 'demoted',
    grouped: 'grouped',
    claimed: 'claimed',
    'node-completed': 'completed',
    migrated: 'migrated',
    'decision-submitted': 'decision-submitted',
    'decision-resolved': 'decision-resolved',
    'question-asked': 'question-asked',
    'question-answered': 'question-answered',
    escalated: 'escalated',
    requeued: 'requeued',
    restarted: 'restarted',
    detached: 'detached',
    released: 'released',
    paused: 'paused',
    resumed: 'resumed',
    stopped: 'stopped',
    completed: 'completed',
    'hub-advanced': 'transitioned',
    deleted: 'deleted',
    edited: 'edited',
  };

  it.each(Object.values(HubChunkCauseKind))('words the %s cause', (cause) => {
    const data: ChunkChangedData = { chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYN1RJ1', cause };
    expect(summarizeChunkChange(data, NO_HOSTS).transition).toBe(`C-1RJ1 ${wording[cause]}`);
  });

  it('renders an unforeseen cause raw', () => {
    const data: ChunkChangedData = { chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYN1RJ1', cause: { kind: 'unknown', raw: 'quarantined' } };
    expect(summarizeChunkChange(data, NO_HOSTS).transition).toBe('C-1RJ1 quarantined');
  });

  it('names the claiming runner by display name, a runner with no name by its compact id', () => {
    const claimed: ChunkChangedData = { chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYN1RJ1', cause: 'claimed', status: 'running' };
    expect(
      summarizeChunkChange({ ...claimed, runner_id: 'rn_01KXKVVF1J3D6H6VYZ3XYNABF3', runner_name: 'r-claude' }, NO_HOSTS),
    ).toEqual({ transition: 'C-1RJ1 claimed', runner: 'R-ABF3.r-claude' });
    expect(summarizeChunkChange({ ...claimed, runner_id: 'rn_01KXKVVF1J3D6H6VYZ3XYN7Q2M' }, NO_HOSTS).runner).toBe('R-7Q2M');
  });

  it('names the runner host/name where its host is known', () => {
    const claimed: ChunkChangedData = { chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYN1RJ1', cause: 'claimed', status: 'running' };
    const hosts = new Map([['rn_01KXKVVF1J3D6H6VYZ3XYNABF3', 'atlas']]);
    expect(
      summarizeChunkChange({ ...claimed, runner_id: 'rn_01KXKVVF1J3D6H6VYZ3XYNABF3', runner_name: 'r-claude' }, hosts).runner,
    ).toBe('atlas/r-claude');
    const nameless: ChunkChangedData = { ...claimed, cause: 'node-completed', runner_id: 'rn_01KXKVVF1J3D6H6VYZ3XYNABF3' };
    expect(summarizeChunkChange(nameless, hosts).runner).toBe('atlas/R-ABF3');
  });

  it('reads a release as released with its reason, the releasing runner on line 2', () => {
    const released: ChunkChangedData = {
      chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYN1RJ1',
      cause: 'released',
      status: 'ready',
      node: 'build',
      runner_id: 'rn_01KXKVVF1J3D6H6VYZ3XYNABF3',
      runner_name: 'r-claude',
      reason: 'throttled',
    };
    expect(summarizeChunkChange(released, NO_HOSTS)).toEqual({ transition: 'C-1RJ1 released (throttled)', runner: 'R-ABF3.r-claude' });
    expect(summarizeChunkChange({ ...released, reason: undefined }, NO_HOSTS).transition).toBe('C-1RJ1 released');
  });

  it('omits the runner line entirely when the frame names no runner', () => {
    const data: ChunkChangedData = { chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYN1RJ1', status: 'ready' };
    expect(summarizeChunkChange(data, NO_HOSTS).runner).toBeUndefined();
  });

  it('degrades a frame with neither node to a one-line transition', () => {
    const data: ChunkChangedData = { chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9', status: 'running' };
    expect(summarizeChunkChange(data, NO_HOSTS).transition).toBe('C-3YJ9');
  });

  it('ignores current-state nodes even when one is absent', () => {
    // No prev_node (e.g. a fresh promote — the chunk has never transitioned).
    const noPrev: ChunkChangedData = { chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9', status: 'ready', node: 'build' };
    expect(summarizeChunkChange(noPrev, NO_HOSTS).transition).toBe('C-3YJ9');
    // No node (e.g. the chunk just landed the terminal transition).
    const noNext: ChunkChangedData = {
      chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9',
      status: 'done',
      prev_node: 'deliver',
    };
    expect(summarizeChunkChange(noNext, NO_HOSTS).transition).toBe('C-3YJ9');
  });

  // --- Delete's actor -------------------------------------

  it('falls back to the deleting actor when a deleted-cause frame carries no runner_id', () => {
    const data: ChunkChangedData = {
      chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9',
      status: 'not_ready',
      cause: 'deleted',
      by: 'operator',
    };
    const summary = summarizeChunkChange(data, NO_HOSTS);
    expect(summary.transition).toBe('C-3YJ9 deleted');
    expect(summary.runner).toBe('operator');
  });

  it('prefers runner_id over by when a frame somehow carries both', () => {
    const data: ChunkChangedData = {
      chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9',
      status: 'running',
      cause: 'deleted',
      runner_id: 'runner-local',
      by: 'operator',
    };
    expect(summarizeChunkChange(data, NO_HOSTS).runner).toBe('runner-local');
  });

  it('does not surface by for a non-deleted cause even when the frame carries one', () => {
    const data: ChunkChangedData = {
      chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9',
      status: 'running',
      cause: 'node-completed',
      by: 'operator',
    };
    expect(summarizeChunkChange(data, NO_HOSTS).runner).toBeUndefined();
  });

  // --- Pause and resume's person --------------------------

  it.each(['paused', 'resumed'] as const)('names the person on a %s frame, over any runner', (cause) => {
    const data: ChunkChangedData = {
      chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9',
      status: cause === 'paused' ? 'paused' : 'ready',
      cause,
      runner_id: 'runner-local',
      by: 'dana',
    };
    const summary = summarizeChunkChange(data, NO_HOSTS);
    expect(summary.transition).toBe(`C-3YJ9 ${cause}`);
    expect(summary.runner).toBe('dana');
  });

  it.each(['paused', 'resumed'] as const)('omits the person line on a %s frame that names no one', (cause) => {
    const data: ChunkChangedData = { chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9', status: 'ready', cause };
    expect(summarizeChunkChange(data, NO_HOSTS).runner).toBeUndefined();
  });

  it('never surfaces graph_id in either rendered line', () => {
    const data: ChunkChangedData = {
      chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9',
      status: 'running',
      runner_id: 'runner-local',
      graph_id: 'gr_01KXKVVF1J3D6H6VYZ3XYN0001',
    };
    const summary = summarizeChunkChange(data, NO_HOSTS);
    expect(summary.transition).not.toContain('gr_');
    expect(summary.runner).not.toContain('gr_');
  });
});

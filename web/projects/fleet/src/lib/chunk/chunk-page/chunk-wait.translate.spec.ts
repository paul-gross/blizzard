import { fromChunkDeleteRefusal, fromChunkWaitKind, fromMigrationMode, fromMigrationSource, fromUsageKind, fromFlowState, fromFlowFactKind, fromFlowVerdict, fromFlowFactView, fromChunkFlowPlaceView, fromBounceView, fromBounceCause, fromFlowOutcome } from './chunk-wait.translate';

describe('fromChunkWaitKind', () => {
  it('translates known waits and retains an unknown spelling', () => {
    expect(fromChunkWaitKind('pending')).toEqual('pending');
    expect(fromChunkWaitKind('awaiting-merge')).toEqual('awaiting-merge');
    expect(fromChunkWaitKind('future-wait')).toEqual({ kind: 'unknown', raw: 'future-wait' });
  });
});

describe('flow vocabularies', () => {
  it('preserves known and newer values for state, fact kind, and verdict', () => {
    expect(fromFlowState('polling')).toEqual('polling');
    expect(fromFlowState('new-state')).toEqual({ kind: 'unknown', raw: 'new-state' });
    expect(fromFlowFactKind('turn-ended')).toEqual('turn-ended');
    expect(fromFlowFactKind('new-fact')).toEqual({ kind: 'unknown', raw: 'new-fact' });
    expect(fromFlowVerdict('bounced')).toEqual('bounced');
    expect(fromFlowVerdict('new-verdict')).toEqual({ kind: 'unknown', raw: 'new-verdict' });
  });
});

describe('migration and usage vocabularies', () => {
  it('keeps known cases distinct and preserves newer values', () => {
    expect(fromMigrationSource('authored-edge')).toEqual('authored-edge');
    expect(fromMigrationSource('new-source')).toEqual({ kind: 'unknown', raw: 'new-source' });
    expect(fromMigrationMode('forced')).toEqual('forced');
    expect(fromMigrationMode('new-mode')).toEqual({ kind: 'unknown', raw: 'new-mode' });
    expect(fromUsageKind('spawn')).toEqual('spawn');
    expect(fromUsageKind('new-kind')).toEqual({ kind: 'unknown', raw: 'new-kind' });
  });
});

describe('bounce cause and flow outcome vocabularies', () => {
  it('translates every known value to itself and keeps a newer one raw', () => {
    for (const cause of ['conflict', 'failure', 'inherited-failure', 'poll-timeout'] as const) expect(fromBounceCause(cause)).toEqual(cause);
    expect(fromBounceCause('checks')).toEqual({ kind: 'unknown', raw: 'checks' });
    expect(fromFlowOutcome('superseded')).toEqual('superseded');
    expect(fromFlowOutcome('master-moved')).toEqual({ kind: 'unknown', raw: 'master-moved' });
  });
});

describe('fromChunkDeleteRefusal', () => {
  it('preserves known refusals and unrecognized reasons', () => {
    expect(fromChunkDeleteRefusal('status')).toEqual('status');
    expect(fromChunkDeleteRefusal('dependents')).toEqual('dependents');
    expect(fromChunkDeleteRefusal('future')).toEqual({ kind: 'unknown', raw: 'future' });
  });
});

describe('fromFlowFactView', () => {
  const wire = { at: 't', chunk_id: 'ch', flow_id: 'fl', id: 7, kind: 'landed', outcome: 'landed', revision: 'abc',
    rework: false, submission_id: 's1', verdict: 'bounced', wait: null } as never;
  it('carries every field and opens kind and verdict', () => {
    expect(fromFlowFactView(wire)).toEqual({ at: 't', chunk_id: 'ch', flow_id: 'fl', id: 7, kind: 'landed', outcome: 'landed',
      revision: 'abc', rework: false, submission_id: 's1', verdict: 'bounced', wait: null });
  });
  it('keeps an unforeseen outcome raw and a null outcome', () => {
    expect(fromFlowFactView({ ...(wire as object), outcome: 'future-outcome' } as never).outcome).toEqual({ kind: 'unknown', raw: 'future-outcome' });
    expect(fromFlowFactView({ ...(wire as object), outcome: null } as never).outcome).toBeNull();
  });
  it('keeps an unforeseen kind or verdict and a null verdict', () => {
    const f = fromFlowFactView({ ...(wire as object), kind: 'new-kind', verdict: 'new-verdict' } as never);
    expect(f.kind).toEqual({ kind: 'unknown', raw: 'new-kind' });
    expect(f.verdict).toEqual({ kind: 'unknown', raw: 'new-verdict' });
    expect(fromFlowFactView({ ...(wire as object), verdict: null } as never).verdict).toBeNull();
  });
});

describe('fromChunkFlowPlaceView', () => {
  const wire = { branch: 'b', flow_id: 'fl', in_line: true, next_poll_at: 'n', position: 2, repository_name: 'r',
    repository_slug: 'o/r', resource: 'res', state: 'landing' } as never;
  it('carries every field and opens state', () => {
    expect(fromChunkFlowPlaceView(wire)).toEqual({ branch: 'b', flow_id: 'fl', in_line: true, next_poll_at: 'n', position: 2,
      repository_name: 'r', repository_slug: 'o/r', resource: 'res', state: 'landing' });
    expect(fromChunkFlowPlaceView({ ...(wire as object), state: 'new-state' } as never).state).toEqual({ kind: 'unknown', raw: 'new-state' });
  });
});

describe('fromBounceView', () => {
  it('carries every field', () => {
    expect(fromBounceView({ cause: 'conflict', envelope: '{}', recorded_at: 't', rework: true, withdrawn: false } as never))
      .toEqual({ cause: 'conflict', envelope: '{}', recorded_at: 't', rework: true, withdrawn: false });
  });
  it('keeps an unforeseen cause raw', () => {
    expect(fromBounceView({ cause: 'checks', envelope: '{}', recorded_at: 't', rework: false, withdrawn: false } as never).cause)
      .toEqual({ kind: 'unknown', raw: 'checks' });
  });
});

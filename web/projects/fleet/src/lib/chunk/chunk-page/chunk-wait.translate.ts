import { openUnknown } from '../../core/open-vocabulary.domain';
import type { BounceView, ChunkFlowPlaceView, FlowFactView, ChunkDeleteRefusal as WireChunkDeleteRefusal, WaitKind, MigrationSource as WireMigrationSource, MigrationMode as WireMigrationMode, UsageKind as WireUsageKind, FlowPlaceState, FlowFactKind as WireFlowFactKind, FlowVerdict as WireFlowVerdict, BounceCause as WireBounceCause, FlowOutcome as WireFlowOutcome } from '../../api/hub';
import { openLookup } from '../../core/open-lookup';
import type { ChunkDetail, ChunkDeleteRefusal, ChunkWaitKind, MigrationSource, MigrationMode, UsageKind, FlowState, FlowFactKind, FlowVerdict, BounceCause, FlowOutcome } from './chunk-detail.model';

export const fromChunkWaitKind = openLookup<WaitKind, ChunkWaitKind>({
  pending: 'pending',
  'awaiting-merge': 'awaiting-merge',
}, openUnknown);

export const fromChunkDeleteRefusal = openLookup<WireChunkDeleteRefusal, ChunkDeleteRefusal>({
  status: 'status',
  dependents: 'dependents',
}, openUnknown);

export const fromMigrationSource = openLookup<WireMigrationSource, MigrationSource>({
  'authored-edge': 'authored-edge', intent: 'intent',
  'follow-latest': 'follow-latest', restart: 'restart',
}, openUnknown);

export const fromMigrationMode = openLookup<WireMigrationMode, MigrationMode>({
  auto: 'auto', forced: 'forced',
}, openUnknown);

export const fromUsageKind = openLookup<WireUsageKind, UsageKind>({
  spawn: 'spawn', resume: 'resume', judge: 'judge',
}, openUnknown);

export const fromFlowState = openLookup<FlowPlaceState, FlowState>({
  landing: 'landing', next: 'next', waiting: 'waiting', polling: 'polling',
  'awaiting-merge': 'awaiting-merge', 'passed-over': 'passed-over',
}, openUnknown);

export const fromFlowFactKind = openLookup<WireFlowFactKind, FlowFactKind>({
  submitted: 'submitted', 'turn-started': 'turn-started', 'turn-ended': 'turn-ended',
  landed: 'landed', withdrawn: 'withdrawn',
}, openUnknown);

export const fromFlowVerdict = openLookup<WireFlowVerdict, FlowVerdict>({
  landed: 'landed', bounced: 'bounced',
}, openUnknown);

export const fromBounceCause = openLookup<WireBounceCause, BounceCause>({
  conflict: 'conflict', failure: 'failure', 'inherited-failure': 'inherited-failure', 'poll-timeout': 'poll-timeout',
}, openUnknown);

export const fromFlowOutcome = openLookup<WireFlowOutcome, FlowOutcome>({
  landed: 'landed', conflict: 'conflict', failure: 'failure', 'inherited-failure': 'inherited-failure',
  pending: 'pending', 'awaiting-merge': 'awaiting-merge', interrupted: 'interrupted', 'cut-off': 'cut-off',
  escalated: 'escalated', superseded: 'superseded', stopped: 'stopped', restarted: 'restarted', completed: 'completed',
}, openUnknown);

/** One flow place of a chunk, its state kept open. */
export function fromChunkFlowPlaceView(f: ChunkFlowPlaceView): ChunkDetail['flow_places'][number] {
  return { branch: f.branch, flow_id: f.flow_id, in_line: f.in_line, next_poll_at: f.next_poll_at,
    position: f.position, repository_name: f.repository_name, repository_slug: f.repository_slug, resource: f.resource, state: fromFlowState(f.state) };
}

/** One recorded flow fact, its kind, outcome and verdict kept open. */
export function fromFlowFactView(f: FlowFactView): ChunkDetail['flow_record'][number] {
  return { at: f.at, chunk_id: f.chunk_id, flow_id: f.flow_id, id: f.id, kind: fromFlowFactKind(f.kind),
    outcome: f.outcome === null ? null : fromFlowOutcome(f.outcome), revision: f.revision, rework: f.rework, submission_id: f.submission_id, verdict: f.verdict === null ? null : fromFlowVerdict(f.verdict), wait: f.wait };
}

/** One bounce of a chunk, its cause kept open. */
export function fromBounceView(b: BounceView): ChunkDetail['bounces'][number] {
  return { cause: fromBounceCause(b.cause), envelope: b.envelope, recorded_at: b.recorded_at, rework: b.rework, withdrawn: b.withdrawn };
}

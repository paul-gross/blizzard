import type * as hubApi from '../api/hub';
import type * as runnerApi from '../api/runner';
import type { TranscriptSegmentIndex } from './transcript-turn';

type WireSegmentIndex = hubApi.TranscriptSegmentIndexView | runnerApi.TranscriptSegmentIndexView;

/** The wire segment index — either plane's identically-shaped view — as the domain {@link TranscriptSegmentIndex}. */
export function fromTranscriptSegmentIndexView(view: WireSegmentIndex): TranscriptSegmentIndex {
  return {
    chunk_id: view.chunk_id,
    segments: view.segments.map((segment) => ({
      segment_id: segment.segment_id,
      node_id: segment.node_id,
      epoch: segment.epoch,
      spawn_generation: segment.spawn_generation,
      turn_range_start: segment.turn_range_start,
      turn_range_end: segment.turn_range_end,
      byte_count: segment.byte_count,
      final: segment.final,
      truncated: segment.truncated,
      harness_id: segment.harness_id,
      harness_version: segment.harness_version,
      normalizer_version: segment.normalizer_version,
      received_at: segment.received_at,
    })),
  };
}

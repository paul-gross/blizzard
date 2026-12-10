import type * as hubApi from '../api/hub';
import type * as runnerApi from '../api/runner';
import { fromTranscriptSegmentIndexView } from './transcript-segments.translate';

const entry = {
  segment_id: 'seg_1',
  node_id: 'nd_1',
  epoch: 2,
  spawn_generation: 1,
  turn_range_start: 0,
  turn_range_end: 9,
  byte_count: 1234,
  final: true,
  truncated: false,
  harness_id: 'claude',
  harness_version: '1.0',
  normalizer_version: 'n1',
  received_at: '2026-01-01T00:00:00Z',
};

describe('fromTranscriptSegmentIndexView', () => {
  it.each<[string, hubApi.TranscriptSegmentIndexView | runnerApi.TranscriptSegmentIndexView]>([
    ['hub', { chunk_id: 'ch_1', segments: [entry] } as hubApi.TranscriptSegmentIndexView],
    ['runner', { chunk_id: 'ch_1', segments: [entry] } as runnerApi.TranscriptSegmentIndexView],
  ])('maps every segment field of a %s-shaped view', (_plane, view) => {
    expect(fromTranscriptSegmentIndexView(view)).toEqual({ chunk_id: 'ch_1', segments: [entry] });
  });

  it('keeps null harness fields and an empty segment list', () => {
    const view = { chunk_id: 'ch_2', segments: [{ ...entry, harness_id: null, harness_version: null }] } as hubApi.TranscriptSegmentIndexView;
    expect(fromTranscriptSegmentIndexView(view).segments[0]).toMatchObject({ harness_id: null, harness_version: null });
    expect(fromTranscriptSegmentIndexView({ chunk_id: 'ch_3', segments: [] }).segments).toEqual([]);
  });
});

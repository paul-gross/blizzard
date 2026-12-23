import { ChunkChangeCause, RunnerChangeKind } from '../api/hub';
import { HubChunkCauseKind, HubEventKind, HubRunnerKind } from './hub-events.domain';
import { HUB_EVENT_TYPES, translateChunkCause, translateHubEvent, translateRunnerKind } from './hub-events.translate';

describe('translateHubEvent', () => {
  it('maps known frames to independent facts, retaining unknown vocabulary raw', () => {
    const raw = { chunk_id: 'ch_1', cause: 'future-cause', terminal: true, key: 'fact', extra: 42 };
    expect(translateHubEvent('chunk-changed', raw)).toEqual({
      type: HubEventKind.CHUNK_CHANGED,
      data: { chunk_id: 'ch_1', cause: { kind: 'unknown', raw: 'future-cause' }, terminal: true, key: 'fact' },
    });
  });

  it('retains unfamiliar kinds and their original payload; rejects malformed known frames', () => {
    const raw = { future: { value: 42 } };
    expect(translateHubEvent('future-kind', raw)).toEqual({ type: { kind: 'unknown', raw: 'future-kind' }, data: { raw } });
    for (const raw of [null, 'not json', 1, []]) expect(translateHubEvent('chunk-changed', raw)).toBeNull();
  });

  it('names every wire chunk cause and runner kind as a domain value', () => {
    expect(Object.values(ChunkChangeCause).map(translateChunkCause)).toEqual(Object.values(HubChunkCauseKind));
    expect(new Set(Object.values(HubRunnerKind))).toEqual(new Set(Object.values(RunnerChangeKind)));
    expect(Object.values(RunnerChangeKind).map(translateRunnerKind)).toEqual(Object.values(RunnerChangeKind));
    expect(translateChunkCause('future')).toEqual({ kind: 'unknown', raw: 'future' });
    expect(translateRunnerKind('future')).toEqual({ kind: 'unknown', raw: 'future' });
  });

  it('carries a runner change\'s kind as runner_kind, every other frame\'s as the open kind', () => {
    expect(translateHubEvent('runner-changed', { kind: 'heartbeat' })?.data).toEqual({ runner_kind: HubRunnerKind.HEARTBEAT });
    expect(translateHubEvent('runner-changed', { kind: 'future' })?.data).toEqual({ runner_kind: { kind: 'unknown', raw: 'future' } });
    expect(translateHubEvent('runner-changed', { kind: null })?.data).toEqual({ runner_kind: null });
    for (const type of ['event-logged', 'host-changed', 'flow-changed']) {
      expect(translateHubEvent(type, { kind: 'paused' })?.data).toEqual({ kind: 'paused' });
    }
    expect(translateHubEvent('chunk-changed', { cause: null })?.data).toEqual({ cause: null });
    expect(translateHubEvent('chunk-changed', {})?.data).toEqual({});
  });

  it('carries a garden change\'s record, project and kind', () => {
    const raw = { kind: 'cadence-edited', subject_id: 'cad_1', project_id: 'prj_1', by: 'alice' };
    expect(translateHubEvent('garden-changed', raw)).toEqual({
      type: HubEventKind.GARDEN_CHANGED,
      data: { kind: 'cadence-edited', subject_id: 'cad_1', project_id: 'prj_1', by: 'alice' },
    });
  });

  it('subscribes to every known event kind', () => {
    expect(HUB_EVENT_TYPES).toEqual(Object.values(HubEventKind));
  });
});

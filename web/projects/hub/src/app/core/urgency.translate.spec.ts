import type { UrgencyView } from 'fleet/hub-api';
import { fromUrgencyRef, fromUrgencyView } from './urgency.translate';

const wire: UrgencyView = {
  urgency_id: 'urg-1', slug: 'now', name: 'Now', color: 'red', emoji: null,
  icon: { media_type: 'image/png', digest: 'sha256:123' }, retired: true, default: true,
  place: null, revision: 7, open_chunks: 3, created_at: '2026-01-02T00:00:00Z', created_by: 'operator',
  retire_refusal: null,
};

describe('urgency translation', () => {
  it('carries every read fact without changing hub judgments', () => {
    expect(fromUrgencyView(wire)).toEqual({
      id: 'urg-1', slug: 'now', name: 'Now', color: 'red', emoji: null,
      icon: { mediaType: 'image/png', digest: 'sha256:123' }, retired: true, default: true,
      place: null, revision: 7, openChunks: 3, createdAt: '2026-01-02T00:00:00Z', createdBy: 'operator',
      retireRefusal: null,
    });
    expect(fromUrgencyView({ ...wire, icon: null, emoji: '🔥', place: 0 }).icon).toBeNull();
  });
  it('holds the retire refusal as an open word', () => {
    expect(fromUrgencyView({ ...wire, retire_refusal: 'in_use' }).retireRefusal).toBe('in_use');
    expect(fromUrgencyView({ ...wire, retire_refusal: 'frozen' as UrgencyView['retire_refusal'] }).retireRefusal).toEqual({ kind: 'unknown', raw: 'frozen' });
  });
  it('translates references by identity and slug', () => {
    expect(fromUrgencyRef({ urgency_id: 'urg-1', slug: 'now' })).toEqual({ id: 'urg-1', slug: 'now' });
  });
});

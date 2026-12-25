import { hostRegistryView, runnerRegistryView } from 'fleet/testing';

import { fromGraphMarksView, markedHosts, markedRunners } from './mark.translate';

describe('marks off the wire', () => {
  it('reads the marked graphs and nodes by id', () => {
    expect(
      fromGraphMarksView({
        ends: [{ graph_id: 'gr_1', end: 'done', mark: { emoji: '✅', icon_digest: null } }],
        graphs: [{ graph_id: 'gr_1', mark: { emoji: '📦', icon_digest: null } }],
        nodes: [{ node_id: 'nd_1', mark: { emoji: null, icon_digest: 'd1' } }],
      }),
    ).toEqual({
      done: [{ id: 'gr_1', mark: { emoji: '✅', iconDigest: null } }],
      stopped: [],
      graphs: [{ id: 'gr_1', mark: { emoji: '📦', iconDigest: null } }],
      nodes: [{ id: 'nd_1', mark: { emoji: null, iconDigest: 'd1' } }],
    });
  });

  it('keeps only the marked of each registry', () => {
    const mark = { emoji: '🤖', icon_digest: null };
    expect(markedRunners([runnerRegistryView({ runner_id: 'rn_1', mark }), runnerRegistryView({ runner_id: 'rn_2', mark: null })])).toEqual([
      { id: 'rn_1', mark: { emoji: '🤖', iconDigest: null } },
    ]);
    expect(markedHosts([hostRegistryView({ host_id: 'ho_1', runner_ids: ['rn_1'], mark }), hostRegistryView({ host_id: 'ho_2', mark: null })])).toEqual([
      { id: 'ho_1', runnerIds: ['rn_1'], mark: { emoji: '🤖', iconDigest: null } },
    ]);
  });
});

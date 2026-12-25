import type { Mark } from './mark.domain';
import { fleetMarks, type HeldMarks, markIconDigests } from './marks.model';

const emoji = (value: string): Mark => ({ emoji: value, iconDigest: null });
const image = (digest: string): Mark => ({ emoji: null, iconDigest: digest });

const HELD: HeldMarks = {
  done: [{ id: 'gr_1', mark: image('d3') }],
  stopped: [{ id: 'gr_1', mark: emoji('🛑') }],
  graphs: [{ id: 'gr_1', mark: image('d1') }],
  nodes: [{ id: 'nd_1', mark: image('d1') }],
  runners: [{ id: 'rn_1', mark: image('d2') }],
  hosts: [{ id: 'ho_1', runnerIds: ['rn_1', 'rn_2'], mark: emoji('🏠') }],
};

describe('hub marks', () => {
  it('names each distinct image once', () => {
    expect(markIconDigests(HELD)).toEqual(['d1', 'd3', 'd2']);
  });

  it('resolves each owner by its own id, a host by its runners too', () => {
    const marks = fleetMarks(HELD, { d1: 'blob:1', d3: 'blob:3' });
    expect(marks.done.get('gr_1')?.iconUrl).toBe('blob:3');
    expect(marks.stopped.get('gr_1')?.emoji).toBe('🛑');
    expect(marks.graph.get('gr_1')).toEqual({ emoji: null, iconUrl: 'blob:1' });
    expect(marks.node.get('nd_1')).toEqual({ emoji: null, iconUrl: 'blob:1' });
    expect(marks.host.get('ho_1')).toEqual({ emoji: '🏠', iconUrl: null });
    expect([...marks.runnerHost.keys()]).toEqual(['rn_1', 'rn_2']);
    expect(marks.runner.get('rn_9')).toBeUndefined();
  });

  it('leaves an image not read yet without a URL', () => {
    expect(fleetMarks(HELD, {}).runner.get('rn_1')).toEqual({ emoji: null, iconUrl: null });
  });
});

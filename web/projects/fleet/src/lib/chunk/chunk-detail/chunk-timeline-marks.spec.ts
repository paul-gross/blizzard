import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';

import { FLEET_MARKS, NO_FLEET_MARKS } from '../../core/marks/fleet-marks';
import { domainChunkDetail as chunkDetail, domainTransition as transitionView } from 'fleet/testing';
import { ChunkTimeline } from './chunk-timeline';

describe('ChunkTimeline marks', () => {
  async function render(graphLinkBase: readonly string[] | null, terminal = false, completed = false): Promise<HTMLElement> {
    TestBed.configureTestingModule({
      imports: [ChunkTimeline],
      providers: [
        provideZonelessChangeDetection(),
        provideRouter([]),
        { provide: FLEET_MARKS, useValue: signal({
          ...NO_FLEET_MARKS,
          done: new Map([['gr_1', { emoji: '🏁', iconUrl: null }], ['gr_old', { emoji: '✅', iconUrl: null }]]),
          stopped: new Map([['gr_1', { emoji: '🛑', iconUrl: null }]]),
          graph: new Map([['gr_1', { emoji: '📦', iconUrl: null }]]),
          node: new Map([['nd_build', { emoji: '🔨', iconUrl: null }], ['nd_review', { emoji: '🔎', iconUrl: null }]]),
        }) },
      ],
    });
    const fixture = TestBed.createComponent(ChunkTimeline);
    fixture.componentRef.setInput('graphLinkBase', graphLinkBase);
    fixture.componentRef.setInput('detail', chunkDetail({
      graph_id: 'gr_1',
      graph_name: 'adv-dwf',
      graph_created_at: '2026-07-19T10:00:00Z',
      stopped_at: terminal ? '2026-07-20T11:00:00Z' : null,
      operator_completed_at: completed ? '2026-07-20T12:00:00Z' : null,
      status: completed ? 'done' : terminal ? 'stopped' : 'running',
      current_node_id: 'nd_review',
      current_node_name: 'review',
      latest_epoch: 2,
      history: [transitionView({
        graph_id: terminal ? 'gr_old' : 'gr_1', graph_name: 'adv-dwf', epoch: 1,
        from_node_id: 'nd_build', from_node_name: 'build', to_node_id: terminal ? 'done' : 'nd_review', to_node_name: terminal ? null : 'review',
      })],
    }));
    await fixture.whenStable();
    return fixture.nativeElement as HTMLElement;
  }

  const text = (el: HTMLElement, selector: string) => el.querySelector(selector)?.textContent;

  it('uses the transition graph for done and the final graph for a stop', async () => {
    const el = await render(null, true);
    expect(text(el, '.jg-to')).toBe('→ ✅done');
    expect(text(el, '[data-testid="history-stop"]')?.trim()).toBe('🛑stopped');
  });

  it('keeps the recorded stop before manual completion on the unchanged node', async () => {
    const el = await render(null, true, true);
    const events = el.querySelectorAll('[data-testid="history-stop"], [data-testid="history-completion"]');
    expect(Array.from(events, row => row.textContent?.trim())).toEqual(['🛑stopped', '🏁done']);
  });

  it('shows manual completion without inventing a stop', async () => {
    const el = await render(null, false, true);
    expect(text(el, '[data-testid="history-completion"]')?.trim()).toBe('🏁done');
    expect(el.querySelector('[data-testid="history-stop"]')).toBeNull();
  });

  it.each([
    ['linked', ['/graphs'], 'A'],
    ['plain', null, 'SPAN'],
  ] as const)("draws the graph's mark beside its name in the heading and over its run, %s", async (_, base, tag) => {
    const el = await render(base);
    for (const testid of ['node-history-graph', 'history-graph']) {
      const graph = el.querySelector(`[data-testid="${testid}"]`);
      expect(graph?.tagName).toBe(tag);
      expect(graph?.textContent).toMatch(/^📦.*adv-dwf/u);
    }
  });

  it("draws the mark of the node a step routed to, and of the node in flight, beside their names", async () => {
    const el = await render(null);
    expect(text(el, '[data-testid="history-step"] .jg-to')).toBe('→ 🔎review');
    expect(text(el, '[data-testid="history-active"] .nd')).toBe('🔎review');
  });
});

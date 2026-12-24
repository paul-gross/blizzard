import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { FLEET_MARKS, NO_FLEET_MARKS, openUnknown } from 'fleet/core';
import { eventLogEntry } from './event-log.builders';
import type { EventSeverity } from './event-log.domain';
import { EventsView } from './events-view';

describe('EventsView', () => {
  beforeEach(() => TestBed.configureTestingModule({
    imports: [EventsView],
    providers: [provideZonelessChangeDetection(), provideRouter([])],
  }));

  async function render(state = 'ready', mobile = false) {
    const fixture = TestBed.createComponent(EventsView);
    fixture.componentRef.setInput('events', [eventLogEntry({
      id: 12, kind: 'lease-minted', severity: 'info', recordedAt: '2026-07-16T00:00:00Z',
      runnerId: 'rn_01', chunkId: 'ch_1234', message: 'Lease minted',
    })]);
    fixture.componentRef.setInput('state', state);
    fixture.componentRef.setInput('mobile', mobile);
    fixture.componentRef.setInput('hosts', [{ host_id: 'host_01', runner_ids: ['rn_01'] }]);
    await fixture.whenStable();
    return fixture;
  }

  it('renders three standard filters and compact cards with separate routed links', async () => {
    const fixture = await render();
    const root = fixture.nativeElement as HTMLElement;
    expect(root.querySelectorAll('fleet-kit-select')).toHaveLength(3);
    expect(root.querySelector('[data-testid="events-message"]')?.textContent).toContain('Lease minted');
    expect(root.querySelector('[data-testid="events-open"]')?.getAttribute('href')).toContain('/events/12');
    expect(root.querySelector('[data-testid="events-runner"]')?.getAttribute('href')).toContain('/fleet/host_01');
    expect(root.querySelector('[data-testid="events-chunk"]')?.getAttribute('href')).toContain('/board?chunk=ch_1234');
  });

  it('links chunks to the mobile detail route', async () => {
    const fixture = await render('ready', true);
    expect((fixture.nativeElement as HTMLElement).querySelector('[data-testid="events-chunk"]')?.getAttribute('href'))
      .toContain('/board/chunk/ch_1234');
  });

  it.each(['loading', 'error', 'empty'])('renders the %s state', async (state) => {
    const fixture = await render(state);
    expect((fixture.nativeElement as HTMLElement).querySelector(`[data-testid="events-${state}"]`)).not.toBeNull();
  });

  it('renders one kit glyph per severity, named for it', async () => {
    const fixture = TestBed.createComponent(EventsView);
    const severities: EventSeverity[] = ['info', 'warning', 'critical', openUnknown('mystery')];
    fixture.componentRef.setInput('events', severities.map((severity, id) => eventLogEntry({
      id, kind: 'k', severity, recordedAt: '2026-07-16T00:00:00Z',
    })));
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('hosts', []);
    await fixture.whenStable();
    const glyphs = [...(fixture.nativeElement as HTMLElement).querySelectorAll('[data-testid="events-row"] fleet-kit-glyph')];
    expect(glyphs.map((g) => g.getAttribute('data-glyph'))).toEqual(['info', 'warning', 'critical', 'unknown']);
    expect(glyphs.map((g) => g.getAttribute('title'))).toEqual(['info', 'warning', 'critical', 'mystery']);
  });

  it("draws the runner's and the host's marks beside their names", async () => {
    TestBed.overrideProvider(FLEET_MARKS, {
      useValue: signal({ ...NO_FLEET_MARKS, runner: new Map([['rn_01', { emoji: '🤖', iconUrl: null }]]), runnerHost: new Map([['rn_01', { emoji: '🏠', iconUrl: null }]]) }),
    });
    const fixture = await render();
    fixture.componentRef.setInput('runnerHosts', new Map([['rn_01', 'atlas']]));
    await fixture.whenStable();
    expect((fixture.nativeElement as HTMLElement).querySelector('[data-testid="events-runner"]')?.textContent).toMatch(/^🏠atlas\/🤖/u);
  });
});

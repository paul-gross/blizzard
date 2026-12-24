import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { FLEET_MARKS, NO_FLEET_MARKS } from 'fleet/core';
import { eventLogEntry } from './event-log.builders';
import { EventDetailView } from './event-detail-view';

describe('EventDetailView', () => {
  it.each([false, true])('links runner and chunk independently, mobile=%s', async (mobile) => {
    TestBed.configureTestingModule({
      imports: [EventDetailView],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    });
    const fixture = TestBed.createComponent(EventDetailView);
    fixture.componentRef.setInput('event', eventLogEntry({ runnerId: 'rn_1', chunkId: 'ch_1' }));
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('mobile', mobile);
    fixture.componentRef.setInput('hosts', [{ host_id: 'hs_1', runner_ids: ['rn_1'] }]);
    await fixture.whenStable();
    const root = fixture.nativeElement as HTMLElement;
    const runner = root.querySelector<HTMLAnchorElement>('[data-testid="event-detail-runner"]')!;
    const chunk = root.querySelector<HTMLAnchorElement>('[data-testid="event-detail-chunk"]')!;
    expect(runner.getAttribute('href')).toBe('/fleet/hs_1');
    expect(chunk.getAttribute('href')).toBe(mobile ? '/board/chunk/ch_1' : '/board?chunk=ch_1');
    expect(runner.hasAttribute('fleetKitLink')).toBe(true);
    expect(chunk.hasAttribute('fleetKitRef')).toBe(true);
  });

  it("draws the runner's mark beside its name", async () => {
    TestBed.configureTestingModule({
      imports: [EventDetailView],
      providers: [
        provideZonelessChangeDetection(),
        provideRouter([]),
        { provide: FLEET_MARKS, useValue: signal({ ...NO_FLEET_MARKS, runner: new Map([['rn_1', { emoji: '🤖', iconUrl: null }]]) }) },
      ],
    });
    const fixture = TestBed.createComponent(EventDetailView);
    fixture.componentRef.setInput('event', eventLogEntry({ runnerId: 'rn_1', runnerName: 'r-claude' }));
    fixture.componentRef.setInput('state', 'ready');
    await fixture.whenStable();
    const runner = (fixture.nativeElement as HTMLElement).querySelector('[data-testid="event-detail-runner"]');
    expect(runner?.textContent).toMatch(/🤖.*r-claude \(rn_1\)$/u);
  });
});

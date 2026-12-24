import { Component, provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { FLEET_MARKS, NO_FLEET_MARKS } from 'fleet/core';
import { FleetTitleBar } from './fleet-title-bar';

@Component({
  imports: [FleetTitleBar],
  template: `
    <app-fleet-title-bar
      owner="runner"
      [light]="{ kind: 'never' }"
      name="build-box"
      nameTitle="build-box title"
      ref="H-0001"
      refTitle="hst_1"
      [state]="{ label: 'ONLINE', tone: 'running' }"
      [report]="report"
      reportTitle="Last report"
    >
      <span data-testid="projected">go</span>
    </app-fleet-title-bar>
  `,
})
class Host {
  report: string | null = '[4s]';
}

describe('FleetTitleBar', () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({ imports: [Host], providers: [provideZonelessChangeDetection()] }).compileComponents();
  });

  it('draws the name, ref, state and report with their titles, and projects the actions', async () => {
    const fixture = TestBed.createComponent(Host);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;
    const text = (id: string) => el.querySelector(`[data-testid="${id}"]`);
    expect(text('fleet-detail-name')?.textContent?.trim()).toBe('build-box');
    expect(text('fleet-detail-name')?.getAttribute('title')).toBe('build-box title');
    expect(text('fleet-detail-ref')?.textContent?.trim()).toBe('H-0001');
    expect(text('fleet-detail-ref')?.getAttribute('title')).toBe('hst_1');
    expect(text('fleet-detail-state')?.textContent?.trim()).toBe('ONLINE');
    expect(text('fleet-detail-report')?.textContent?.trim()).toBe('[4s]');
    expect(text('fleet-detail-report')?.getAttribute('title')).toBe('Last report');
    expect(el.querySelector('.actions [data-testid="projected"]')).not.toBeNull();
  });

  it('leaves the report and its dot out when there is none', async () => {
    const fixture = TestBed.createComponent(Host);
    fixture.componentInstance.report = null;
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('[data-testid="fleet-detail-report"]')).toBeNull();
    expect(el.querySelectorAll('.sep').length).toBe(2);
  });

  it("draws the mark of what it names beside the name, looked up by the full id", async () => {
    TestBed.overrideProvider(FLEET_MARKS, { useValue: signal({ ...NO_FLEET_MARKS, runner: new Map([['hst_1', { emoji: '🤖', iconUrl: null }]]) }) });
    const fixture = TestBed.createComponent(Host);
    await fixture.whenStable();
    expect((fixture.nativeElement as HTMLElement).querySelector('[data-testid="fleet-detail-name"]')?.textContent?.trim()).toBe('🤖build-box');
  });
});

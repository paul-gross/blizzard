import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { openUnknown } from 'fleet/core';

import { hostRunner } from '../../core/host-runner.builders';
import type { HostRunnerState } from '../../core/host-runner.domain';
import { hostPanelRunners } from './host-panel.model';
import { HostPanelView } from './host-panel-view';

async function stateBadge(state: HostRunnerState): Promise<{ text: string; color: string } | null> {
  await TestBed.configureTestingModule({
    imports: [HostPanelView],
    providers: [provideZonelessChangeDetection()],
  }).compileComponents();
  const fixture = TestBed.createComponent(HostPanelView);
  fixture.componentRef.setInput('subscriptions', []);
  fixture.componentRef.setInput('subscriptionsState', 'empty');
  fixture.componentRef.setInput('runners', hostPanelRunners([hostRunner({ state })], new Map()));
  fixture.componentRef.setInput('pools', []);
  fixture.componentRef.setInput('poolsState', 'empty');
  fixture.detectChanges();
  const badge = (fixture.nativeElement as HTMLElement).querySelector<HTMLElement>('[data-testid="host-panel-runner-halted"] .badge');
  return badge === null ? null : { text: badge.textContent?.trim() ?? '', color: badge.style.color };
}

describe('HostPanelView', () => {
  it('badges an unknown runner state raw, in the idle tone', async () => {
    expect(await stateBadge(openUnknown('draining'))).toEqual({ text: 'draining', color: 'var(--label-dim)' });
  });

  it('badges a halted runner HALTED, in the needs tone', async () => {
    expect(await stateBadge('halted')).toEqual({ text: 'HALTED', color: 'var(--red)' });
  });

  it('badges nothing while a runner serves', async () => {
    expect(await stateBadge('serving')).toBeNull();
  });
});

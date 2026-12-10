import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { GlanceCardSkeleton } from './glance-card-skeleton';

async function render(inputs: { rows?: number; nodes?: boolean } = {}) {
  await TestBed.configureTestingModule({
    imports: [GlanceCardSkeleton],
    providers: [provideZonelessChangeDetection()],
  }).compileComponents();
  const fixture = TestBed.createComponent(GlanceCardSkeleton);
  for (const [name, value] of Object.entries(inputs)) fixture.componentRef.setInput(name, value);
  await fixture.whenStable();
  return fixture.nativeElement as HTMLElement;
}

describe('GlanceCardSkeleton', () => {
  it('hides itself from assistive tech', async () => {
    const el = await render();
    expect(el.getAttribute('aria-hidden')).toBe('true');
  });

  it('draws the lane track, the ref and id pair, the title rows, and the meta pair', async () => {
    const el = await render({ rows: 2 });
    expect(el.querySelector('.lane')).not.toBeNull();
    expect(el.querySelectorAll('.title .bar')).toHaveLength(2);
    expect(el.querySelectorAll('.pair')).toHaveLength(2);
  });

  it('draws the step-node strip only when asked', async () => {
    expect((await render()).querySelector('[data-testid="glance-card-skeleton-nodes"]')).toBeNull();
    TestBed.resetTestingModule();
    const el = await render({ nodes: true });
    expect(el.querySelectorAll('[data-testid="glance-card-skeleton-nodes"] fleet-kit-skeleton')).toHaveLength(5);
  });
});

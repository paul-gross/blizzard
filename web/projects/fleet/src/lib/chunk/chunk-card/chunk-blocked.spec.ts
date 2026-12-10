import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { ChunkBlocked } from './chunk-blocked';
import type { ChunkCardBlocked } from './chunk-card.model';

describe('ChunkBlocked', () => {
  async function render(blocked: ChunkCardBlocked): Promise<HTMLElement> {
    await TestBed.configureTestingModule({
      imports: [ChunkBlocked],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    const fixture = TestBed.createComponent(ChunkBlocked);
    fixture.componentRef.setInput('blocked', blocked);
    await fixture.whenStable();
    return fixture.nativeElement as HTMLElement;
  }
  const phrase = (el: HTMLElement): string => (el.textContent ?? '').replace(/\s+/g, ' ').trim();

  it('names one blocker and its state', async () => {
    const el = await render({ label: 'C-NGDA', counted: false, title: 'ch_prereq', state: 'running' });
    expect(phrase(el)).toBe('blocked by C-NGDA (running)');
    expect(el.querySelector('[data-testid="chunk-blocked-by"]')?.getAttribute('title')).toBe('ch_prereq');
    expect(el.querySelector('[data-testid="chunk-blocked-by-state"]')).not.toBeNull();
    expect(el.querySelector('.count')).toBeNull();
  });

  it('names one blocker alone when its state is not known', async () => {
    const el = await render({ label: 'C-NGDA', counted: false, title: 'ch_prereq', state: null });
    expect(phrase(el)).toBe('blocked by C-NGDA');
    expect(el.querySelector('[data-testid="chunk-blocked-by-state"]')).toBeNull();
  });

  it('weights a count of several blockers', async () => {
    const el = await render({ label: '3 chunks', counted: true, title: 'ch_prereq', state: null });
    expect(phrase(el)).toBe('blocked by 3 chunks');
    expect(el.querySelector('.count')?.textContent).toBe('3 chunks');
  });

  it('reads blocked alone for an empty label', async () => {
    const el = await render({ label: '', counted: false, title: '', state: null });
    expect(phrase(el)).toBe('blocked');
  });
});

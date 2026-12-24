import { Component, provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import type { KitMarkValue } from './kit-mark';
import { KitMarkedName } from './kit-marked-name';

@Component({
  selector: 'fleet-test-host',
  imports: [KitMarkedName],
  template: `<fleet-kit-marked-name name="r-claude" [mark]="mark()" [beside]="beside()" />`,
})
class TestHost {
  readonly mark = signal<KitMarkValue | null>(null);
  readonly beside = signal(false);
}

describe('KitMarkedName', () => {
  beforeEach(() => TestBed.configureTestingModule({ imports: [TestHost], providers: [provideZonelessChangeDetection()] }));

  async function mount(mark: KitMarkValue | null, beside = false) {
    const fixture = TestBed.createComponent(TestHost);
    fixture.componentInstance.mark.set(mark);
    fixture.componentInstance.beside.set(beside);
    await fixture.whenStable();
    const el = (fixture.nativeElement as HTMLElement).querySelector('fleet-kit-marked-name') as HTMLElement;
    return { fixture, el, text: () => el.textContent?.trim() };
  }

  it('shows the name alone without a mark', async () => {
    const { el, text } = await mount(null);
    expect(text()).toBe('r-claude');
    expect(el.querySelector('.mark')).toBeNull();
  });

  it('puts an emoji in place of the name, which is its tooltip and accessible name', async () => {
    const { el, text } = await mount({ emoji: '🤖', iconUrl: null });
    expect(text()).toBe('🤖');
    const mark = el.querySelector('[role="img"]');
    expect(mark?.getAttribute('aria-label')).toBe('r-claude');
    expect(mark?.getAttribute('title')).toBe('r-claude');
    expect(el.classList).toContain('alone');
  });

  it('keeps the name beside a decorative mark when asked to', async () => {
    const { el, text } = await mount({ emoji: '🤖', iconUrl: null }, true);
    expect(text()).toContain('🤖');
    expect(text()).toContain('r-claude');
    expect(el.querySelector('[role="img"]')).toBeNull();
    expect(el.querySelector('.mark')?.getAttribute('aria-hidden')).toBe('true');
    expect(el.classList).not.toContain('alone');
  });

  it('shows the name until an image has loaded, and again while a new one loads', async () => {
    const { fixture, el, text } = await mount({ emoji: null, iconUrl: '/a.png' });
    expect(text()).toBe('r-claude');
    el.querySelector('img')!.dispatchEvent(new Event('load'));
    await fixture.whenStable();
    expect(text()).toBe('');
    expect(el.querySelector('[role="img"]')?.getAttribute('aria-label')).toBe('r-claude');
    fixture.componentInstance.mark.set({ emoji: null, iconUrl: '/b.png' });
    await fixture.whenStable();
    expect(text()).toBe('r-claude');
  });

  it('keeps the name when the image fails', async () => {
    const { fixture, el, text } = await mount({ emoji: null, iconUrl: '/a.png' });
    el.querySelector('img')!.dispatchEvent(new Event('error'));
    await fixture.whenStable();
    expect(text()).toBe('r-claude');
    expect(el.querySelector('[role="img"]')).toBeNull();
  });

  it('shows the name for an image whose URL is not read yet', async () => {
    const { text } = await mount({ emoji: null, iconUrl: null });
    expect(text()).toBe('r-claude');
  });
});

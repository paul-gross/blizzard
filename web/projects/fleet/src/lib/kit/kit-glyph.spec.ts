import { Component, provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { KitGlyph, type KitGlyphName } from './kit-glyph';

@Component({
  selector: 'fleet-test-host',
  imports: [KitGlyph],
  template: `<fleet-kit-glyph [glyph]="glyph()" [label]="label()" />`,
})
class TestHost {
  readonly glyph = signal<KitGlyphName>('pause');
  readonly label = signal('Paused by runner');
}

async function render(glyph: KitGlyphName): Promise<HTMLElement> {
  const fixture = TestBed.createComponent(TestHost);
  fixture.componentInstance.glyph.set(glyph);
  await fixture.whenStable();
  return fixture.nativeElement as HTMLElement;
}

describe('KitGlyph', () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [TestHost],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
  });

  it('draws pause as bars in a square', async () => {
    const el = await render('pause');

    expect(el.querySelector('fleet-kit-glyph')?.getAttribute('data-glyph')).toBe('pause');
    expect(el.querySelector('svg rect')).not.toBeNull();
  });

  it('draws stop as a barred octagon, not a square', async () => {
    const el = await render('stop');

    expect(el.querySelector('fleet-kit-glyph')?.getAttribute('data-glyph')).toBe('stop');
    expect(el.querySelector('svg rect')).toBeNull();
    expect(el.querySelectorAll('svg path')).toHaveLength(2);
  });

  it('carries its label as both tooltip and accessible name', async () => {
    const el = await render('pause');

    expect(el.querySelector('fleet-kit-glyph')?.getAttribute('title')).toBe('Paused by runner');
    expect(el.querySelector('svg')?.getAttribute('role')).toBe('img');
    expect(el.querySelector('svg')?.getAttribute('aria-label')).toBe('Paused by runner');
  });

  it.each([
    { glyph: 'info', outline: 'circle', mark: 'M6 5v3M6 3.5v.1' },
    { glyph: 'warning', outline: null, mark: 'M6 1.5 11 10H1L6 1.5ZM6 4.5v2.5M6 8.5v.1' },
    { glyph: 'critical', outline: null, mark: 'M4 1h4l3 3v4l-3 3H4L1 8V4l3-3ZM6 3.5v3.5M6 8.5v.1' },
    { glyph: 'unknown', outline: 'circle', mark: 'M4.75 4.5a1.25 1.25 0 1 1 2 1c-.5.35-.75.6-.75 1.25M6 8.5v.1' },
  ] as const)('draws $glyph as its own shape, with round caps', async ({ glyph, outline, mark }) => {
    const el = await render(glyph);
    const drawn = el.querySelector('svg g.round');

    expect(el.querySelector('fleet-kit-glyph')?.getAttribute('data-glyph')).toBe(glyph);
    expect([...drawn!.children].map((child) => child.tagName.toLowerCase())).toEqual(outline ? [outline, 'path'] : ['path']);
    expect(drawn!.querySelector('path')?.getAttribute('d')).toBe(mark);
  });
});

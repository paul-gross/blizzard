import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { KitSkeleton } from './kit-skeleton';

/**
 * The skeleton's shimmer under a real browser — see
 * `blizzard-context:/verification/blizzard/commands/web/shell-sweep.md` §web:shell-sweep. The loop runs as long as a
 * list is loading, so it has to stay on the compositor.
 */
describe('kit skeleton shell sweep (web:shell-sweep)', () => {
  it('animates only transform, on a layer its bar clips', async () => {
    await TestBed.configureTestingModule({ imports: [KitSkeleton], providers: [provideZonelessChangeDetection()] }).compileComponents();
    const fixture = TestBed.createComponent(KitSkeleton);
    const root = fixture.nativeElement as HTMLElement;
    root.style.width = '300px';
    document.body.appendChild(root);
    try {
      await fixture.whenStable();
      const bars = [...root.querySelectorAll<HTMLElement>('.bar')];
      const animations = root.getAnimations({ subtree: true });
      expect(animations).toHaveLength(bars.length);
      for (const animation of animations) {
        const effect = animation.effect as KeyframeEffect;
        const properties = new Set(effect.getKeyframes().flatMap((frame) => Object.keys(frame)));
        for (const meta of ['offset', 'computedOffset', 'easing', 'composite']) properties.delete(meta);
        expect([...properties]).toEqual(['transform']);
        expect(effect.pseudoElement).toBe('::before');
        expect(animation.playState).toBe('running');
      }
      for (const bar of bars) {
        expect(getComputedStyle(bar).overflow).toBe('hidden');
        expect(getComputedStyle(bar).animationName).toBe('none');
        expect(parseFloat(getComputedStyle(bar, '::before').width)).toBe(4 * bar.clientWidth);
      }
    } finally {
      root.remove();
    }
  });
});

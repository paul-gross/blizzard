import { Component, provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { commands, page } from 'vitest/browser';

import { KitDotJoin, KitJoinPart } from './kit-dot-join';

/**
 * `KitDotJoin`'s wrap, rendered — where a line breaks is layout jsdom never performs. A wrapped line may end with a
 * dot but never starts with one: between short parts, inside one long part that breaks anywhere, as a locus or a
 * workspace id does, and after an unbreakable last word that fills its line. A `oneLine` join holds one row instead:
 * the part its consumer lets shrink clips, and the dots and the other parts keep their width.
 *
 * Excluded from the default `ng test fleet` run (`angular.json`'s `test.exclude`) because it needs
 * `--browsers=ChromiumHeadless`, not jsdom — run it via `npm run shell-sweep` (`web/scripts/shell-sweep.js`).
 */

const longPart = 'web/projects/hub/src/app/gardening/routines/routine-panel/routine-panel-recent-runs.css';
const longWord = 'test_cart_concurrent_update';
const shortParts = ['amd-9950x', 'blizzard-workspace', 'bz5', '2 runners', 'last seen 4 minutes ago', 'r-claude', 'idle'];

@Component({
  imports: [KitDotJoin, KitJoinPart],
  template: `
    <div style="font-family: monospace; font-size: 15px" [style.padding-right.px]="squeeze()">
      <fleet-kit-dot-join data-testid="short">
        @for (part of shortParts; track part) {
          <ng-template fleetKitJoinPart>{{ part }}</ng-template>
        }
      </fleet-kit-dot-join>
      <fleet-kit-dot-join data-testid="long">
        <ng-template fleetKitJoinPart>finding</ng-template>
        <ng-template fleetKitJoinPart>{{ longPart }}</ng-template>
        <ng-template fleetKitJoinPart>line 42</ng-template>
      </fleet-kit-dot-join>
      <fleet-kit-dot-join data-testid="word">
        <ng-template fleetKitJoinPart><b style="font-size: 18px">Quarantine {{ longWord }}</b></ng-template>
        <ng-template fleetKitJoinPart>flaky-test</ng-template>
      </fleet-kit-dot-join>
    </div>
  `,
})
class Host {
  readonly shortParts = shortParts;
  readonly longPart = longPart;
  readonly longWord = longWord;
  readonly squeeze = signal(0);
}

@Component({
  imports: [KitDotJoin, KitJoinPart],
  template: `
    <fleet-kit-dot-join oneLine style="font-family: monospace; font-size: 15px">
      <ng-template fleetKitJoinPart><span class="lead" style="flex: none">finding</span></ng-template>
      <ng-template fleetKitJoinPart><span class="long" style="min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap">{{ longPart }}</span></ng-template>
      <ng-template fleetKitJoinPart><span class="last" style="flex: none">line 42</span></ng-template>
    </fleet-kit-dot-join>
  `,
})
class OneLineHost {
  readonly longPart = longPart;
}

async function loadDesignTokens(): Promise<void> {
  const css = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
  const styleEl = document.createElement('style');
  styleEl.textContent = css;
  document.head.appendChild(styleEl);
}

/** The rect of the last visible character before `dot` inside its part. */
function lastCharRect(dot: Element): DOMRect {
  const part = dot.parentElement!;
  const walker = document.createTreeWalker(part, NodeFilter.SHOW_TEXT);
  let last: Text | null = null;
  for (let node = walker.nextNode() as Text | null; node; node = walker.nextNode() as Text | null) {
    if (dot.contains(node)) break;
    if (node.data.replace(/[\s\u2060]/g, '').length > 0) last = node;
  }
  const text = last!.data.replace(/[\s\u2060]+$/, '');
  const range = document.createRange();
  range.setStart(last!, text.length - 1);
  range.setEnd(last!, text.length);
  return range.getBoundingClientRect();
}

/** The distinct line tops of a join's rendered text. */
function lineTops(join: Element): Set<number> {
  const range = document.createRange();
  range.selectNodeContents(join);
  return new Set(Array.from(range.getClientRects()).map((r) => Math.round(r.top)));
}

describe('KitDotJoin shell sweep', () => {
  for (const width of [390, 320]) {
    it(`never starts a wrapped line with a dot at ${width}px`, async () => {
      await page.viewport(width, 800);
      await loadDesignTokens();
      await TestBed.configureTestingModule({ imports: [Host], providers: [provideZonelessChangeDetection()] }).compileComponents();
      const fixture = TestBed.createComponent(Host);
      const root = fixture.nativeElement as HTMLElement;
      document.body.appendChild(root);
      try {
        // Narrow the line a pixel at a time so some step puts a line's end exactly at each part's last character.
        for (let squeeze = 0; squeeze <= 120; squeeze += 1) {
          fixture.componentInstance.squeeze.set(squeeze);
          await fixture.whenStable();
          for (const testid of ['short', 'long', 'word']) {
            const join = root.querySelector(`[data-testid="${testid}"]`)!;
            expect(lineTops(join).size, `${testid} wraps at squeeze ${squeeze}`).toBeGreaterThan(1);
            for (const dot of Array.from(join.querySelectorAll('.dot'))) {
              const dotRect = dot.getBoundingClientRect();
              const charRect = lastCharRect(dot);
              // By centre, not top: a part's own type size may differ from the dot's.
              const drop = (dotRect.top + dotRect.bottom - charRect.top - charRect.bottom) / 2;
              expect(Math.abs(drop), `${testid} dot on its part's line at squeeze ${squeeze}`).toBeLessThan(6);
              expect(dotRect.left).toBeGreaterThanOrEqual(charRect.right - 1);
              expect(dotRect.right, `${testid} dot inside the join at squeeze ${squeeze}`).toBeLessThanOrEqual(join.getBoundingClientRect().right + 1);
            }
          }
        }
        const long = root.querySelector('[data-testid="long"]')!.querySelectorAll('.part')[1];
        const longRange = document.createRange();
        longRange.selectNodeContents(long);
        expect(new Set(Array.from(longRange.getClientRects()).map((r) => Math.round(r.top))).size).toBeGreaterThan(1);
        expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(document.documentElement.clientWidth);
      } finally {
        root.remove();
      }
    });
  }

  for (const width of [390, 320]) {
    it(`holds a one-line join to one row, clipping the part allowed to shrink, at ${width}px`, async () => {
      await page.viewport(width, 800);
      await loadDesignTokens();
      await TestBed.configureTestingModule({ imports: [OneLineHost], providers: [provideZonelessChangeDetection()] }).compileComponents();
      const fixture = TestBed.createComponent(OneLineHost);
      const root = fixture.nativeElement as HTMLElement;
      document.body.appendChild(root);
      try {
        await fixture.whenStable();
        const join = root.querySelector('fleet-kit-dot-join')!;
        const [lead, long, last] = ['.lead', '.long', '.last'].map((name) => join.querySelector<HTMLElement>(name)!);
        const dots = Array.from(join.querySelectorAll<HTMLElement>('.dot'));
        expect(dots).toHaveLength(2);
        expect(long.scrollWidth, 'the long part clips').toBeGreaterThan(long.clientWidth);
        for (const whole of [lead, last]) expect(whole.scrollWidth).toBeLessThanOrEqual(whole.clientWidth);
        // In order along one row, each clear of the one before it, all inside the join.
        const rects = [lead, dots[0], long, dots[1], last].map((el) => el.getBoundingClientRect());
        const gap = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--join-gap'));
        rects.forEach((rect, index) => {
          expect(rect.width).toBeGreaterThan(0);
          if (index > 0) expect(rect.left - rects[index - 1].right).toBeCloseTo(gap, 0);
          expect(Math.abs(rect.top + rect.height / 2 - rects[0].top - rects[0].height / 2)).toBeLessThan(3);
        });
        expect(rects[4].right).toBeLessThanOrEqual(join.getBoundingClientRect().right + 0.5);
        expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(document.documentElement.clientWidth);
      } finally {
        root.remove();
      }
    });
  }
});

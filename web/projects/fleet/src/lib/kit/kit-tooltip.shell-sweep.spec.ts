import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { page, userEvent } from 'vitest/browser';

import { KitTooltip } from './kit-tooltip';
import { KitUrgencyPill } from './kit-urgency-pill';

/**
 * `KitTooltip`'s own half of `web:shell-sweep`
 * (`blizzard-context:/verification/blizzard.md` bzh:web-shell-sweep) — a real
 * hover and a real keyboard focus, neither of which jsdom resolves against a
 * pointer or a genuine tab order, plus the `aria-describedby`/panel-id relationship
 * resolving against an actual element in the rendered DOM rather than a string
 * comparison of ids nothing else checks exist.
 *
 * Excluded from the default `ng test fleet` run (`angular.json`'s `test.exclude`)
 * because it needs `--browsers=ChromiumHeadless`, not jsdom — run it via
 * `npm run shell-sweep` (`web/scripts/shell-sweep.js`).
 */
@Component({
  imports: [KitTooltip],
  template: `<button type="button" [fleetTooltip]="'Ships the selected chunk'" data-testid="trigger">Ship</button>`,
})
class SweepHost {}

/** Park real keyboard focus on a sentinel ahead of the host, so the next Tab starts from a known
 * point in the tab order. A focused element an earlier case removed leaves the browser's sequential
 * focus starting point behind it, and a Tab from there can run off the end of the page. */
async function startTabOrderBefore(root: HTMLElement): Promise<() => void> {
  const sentinel = document.createElement('button');
  document.body.insertBefore(sentinel, root);
  sentinel.focus();
  return () => sentinel.remove();
}

const longName = 'SupercalifragilisticexpialidociousSupercalifragilisticexpialidocious';

@Component({
  imports: [KitUrgencyPill],
  template: `<fleet-kit-urgency-pill [name]="name" color="#555555" />`,
})
class UrgencyHost {
  readonly name = longName;
}

describe('KitTooltip shell sweep (web:shell-sweep)', () => {
  it('wraps an unbroken urgency name within the viewport on hover and focus', async () => {
    await page.viewport(320, 768);
    await TestBed.configureTestingModule({
      imports: [UrgencyHost],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    const fixture = TestBed.createComponent(UrgencyHost);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    let removeSentinel: () => void = () => undefined;
    try {
      const trigger = root.querySelector<HTMLElement>('.pill')!;
      await userEvent.unhover(trigger);
      await fixture.whenStable();

      const assertPanelFits = () => {
        const panel = document.querySelector<HTMLElement>('[role="tooltip"]')!;
        expect(panel.textContent?.trim()).toBe(longName);
        const box = panel.getBoundingClientRect();
        expect(box.left).toBeGreaterThanOrEqual(0);
        expect(box.right).toBeLessThanOrEqual(window.innerWidth);
        expect(box.top).toBeGreaterThanOrEqual(0);
        expect(box.bottom).toBeLessThanOrEqual(window.innerHeight);
        expect(panel.scrollWidth).toBeLessThanOrEqual(panel.clientWidth);
        expect(panel.scrollHeight).toBeLessThanOrEqual(panel.clientHeight);
      };

      await userEvent.hover(trigger);
      await fixture.whenStable();
      assertPanelFits();
      await userEvent.unhover(trigger);
      await fixture.whenStable();
      removeSentinel = await startTabOrderBefore(root);
      await userEvent.tab();
      await fixture.whenStable();
      expect(document.activeElement).toBe(trigger);
      assertPanelFits();
    } finally {
      removeSentinel();
      fixture.destroy();
      root.remove();
    }
  });

  it('opens on real hover and real keyboard focus, and wires aria-describedby to the rendered panel', async () => {
    await page.viewport(1024, 768);
    await TestBed.configureTestingModule({
      imports: [SweepHost],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    const fixture = TestBed.createComponent(SweepHost);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    let removeSentinel: () => void = () => undefined;
    try {
      const trigger = root.querySelector<HTMLElement>('[data-testid="trigger"]')!;

      // A prior spec in the same real-browser session can leave the pointer sitting
      // wherever it last moved to; move it away first so this case's own starting
      // state is deterministic rather than inherited.
      await userEvent.unhover(trigger);
      await fixture.whenStable();

      // A real pointer hover opens the panel.
      expect(document.querySelector('[role="tooltip"]')).toBeNull();
      await userEvent.hover(trigger);
      await fixture.whenStable();
      const hoveredPanel = document.querySelector<HTMLElement>('[role="tooltip"]');
      expect(hoveredPanel?.textContent?.trim()).toBe('Ships the selected chunk');

      // aria-describedby resolves to that same panel's real id in the DOM.
      const describedBy = trigger.getAttribute('aria-describedby');
      expect(describedBy).not.toBeNull();
      expect(document.getElementById(describedBy!)).toBe(hoveredPanel);

      await userEvent.unhover(trigger);
      await fixture.whenStable();
      expect(document.querySelector('[role="tooltip"]')).toBeNull();

      // A real Tab press focusing the trigger also opens it.
      removeSentinel = await startTabOrderBefore(root);
      await userEvent.tab();
      await fixture.whenStable();
      expect(document.activeElement).toBe(trigger);
      const focusedPanel = document.querySelector<HTMLElement>('[role="tooltip"]');
      expect(focusedPanel?.textContent?.trim()).toBe('Ships the selected chunk');
      expect(document.getElementById(trigger.getAttribute('aria-describedby')!)).toBe(focusedPanel);
    } finally {
      removeSentinel();
      root.remove();
    }
  });
});

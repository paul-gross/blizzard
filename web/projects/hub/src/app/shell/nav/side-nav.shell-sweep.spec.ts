import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { AppShell, BoardHeader } from 'fleet/shell';
import { meTenant, settle } from 'fleet/testing';
import { page, userEvent } from 'vitest/browser';

import type { LensChoice } from './project-lens.model';
import { SideNav } from './side-nav';

@Component({ selector: 'app-test-side-nav-view', template: '' })
class TestView {}

const CHOICES: readonly LensChoice[] = [
  { slug: null, label: 'All', color: null },
  { slug: 'blizzard', label: 'blizzard', color: 'teal' },
  { slug: 'northwind', label: 'Northwind Interplanetary Logistics and Freight Forwarding', color: 'amber' },
];

/** Several memberships, one with a long name, so the tenant box is a live switcher showing it. */
const MEMBERSHIPS = [
  meTenant({ tenant_id: 'ten_acme', name: 'Acme', role: 'admin', permissions: [] }),
  meTenant({
    tenant_id: 'ten_northwind',
    name: 'Northwind Interplanetary Logistics and Freight Forwarding, Research Division',
    role: 'admin',
    permissions: [],
  }),
];

/** The desktop shell as `App` lays it out: its geometry on the host, the sidebar beside the `bar` header. */
@Component({
  selector: 'app-test-side-nav-shell',
  imports: [AppShell, BoardHeader, SideNav],
  template: `
    <fleet-app-shell [sidebar]="true">
      <fleet-board-header shell-header variant="bar" />
      <app-side-nav
        shell-sidebar
        [access]="{ setup: true, hubSettings: true, members: true }"
        [memberships]="memberships"
        tenantId="ten_northwind"
        [lensChoices]="choices"
        lensCurrent="northwind"
      />
      <div style="flex: 1"></div>
    </fleet-app-shell>
  `,
  // The shell's real geometry tokens, from `App`'s own stylesheet; only the height is the fixture's.
  styleUrl: '../app.css',
  styles: ':host { height: 700px; }',
})
class TestShell {
  readonly choices = CHOICES;
  readonly memberships = MEMBERSHIPS;
}

/** Asserts `box`'s text truncates inside it: `name` is clipped, not overflowing, and `box` stays within `bound`. */
function expectTruncated(label: string, box: HTMLElement, name: HTMLElement, bound: DOMRect): void {
  const rect = box.getBoundingClientRect();
  expect(rect.left, `${label}: starts outside its column`).toBeGreaterThanOrEqual(bound.left - 0.5);
  expect(rect.right, `${label}: runs past its column (${rect.right} > ${bound.right})`).toBeLessThanOrEqual(bound.right + 0.5);
  expect(box.scrollWidth, `${label}: overflows its box`).toBeLessThanOrEqual(box.clientWidth);
  expect(getComputedStyle(name).textOverflow, `${label}: does not ellipsize`).toBe('ellipsis');
  expect(name.scrollWidth, `${label}: the long name is not clipped — the fixture no longer tests truncation`).toBeGreaterThan(
    name.clientWidth,
  );
  expect(name.getBoundingClientRect().right, `${label}: the name runs past its box`).toBeLessThanOrEqual(rect.right + 0.5);
  expect(name.closest('[title]')?.getAttribute('title'), `${label}: the clipped name has no full-name title`).toBe(
    name.textContent?.trim(),
  );
}

/**
 * The desktop sidebar under `web:shell-sweep`: a real, headless-Chromium proof that the sidebar takes its declared
 * widths expanded and collapsed, that its brand block ends level with the header bar, that the collapsed rail's
 * label flyout shows beside a focused item and inside the viewport, and that a switcher's panel opens beside the
 * rail rather than over it. A long tenant name and a long project name truncate inside their switcher's trigger and
 * its panel rather than widening either, each
 * carrying its full name as a title.
 */
describe('side nav sweep (web:shell-sweep)', () => {
  it('holds its widths, the brand level with the bar, and the rail flyouts and panels on screen', async () => {
    const pageErrors: string[] = [];
    const onError = (e: ErrorEvent) => pageErrors.push(e.message);
    window.addEventListener('error', onError);
    localStorage.clear();
    await page.viewport(1280, 800);

    await TestBed.configureTestingModule({
      imports: [TestShell],
      providers: [provideZonelessChangeDetection(), provideRouter([{ path: '**', component: TestView }])],
    }).compileComponents();
    const fixture = TestBed.createComponent(TestShell);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await settle(fixture);

    try {
      const px = (token: string) => parseFloat(getComputedStyle(root).getPropertyValue(token));
      const expanded = px('--side-nav-width');
      const collapsed = px('--side-nav-rail-width');
      expect(expanded, 'the shell declares no sidebar width').toBeGreaterThan(collapsed);
      const nav = root.querySelector<HTMLElement>('app-side-nav')!;
      const column = nav.getBoundingClientRect();
      expect(column.width, 'the expanded sidebar').toBeCloseTo(expanded, 0);

      const probe = root.appendChild(document.createElement('span'));
      probe.style.color = 'var(--c-selected)';
      const selected = getComputedStyle(probe).color;
      nav.querySelector<HTMLElement>('[data-testid="nav-graphs"]')!.click();
      await settle(fixture);
      const active = getComputedStyle(nav.querySelector<HTMLElement>('[data-testid="nav-graphs"].active')!);
      expect(active.color, "the active item's label").toBe(selected);
      expect(active.borderLeftColor, "the active item's edge").toBe(selected);
      probe.remove();

      for (const testid of ['tenant-switcher', 'project-switcher']) {
        const trigger = nav.querySelector<HTMLElement>(`[data-testid="${testid}"]`)!;
        expect(trigger, `${testid}: no live trigger`).not.toBeNull();
        expectTruncated(`${testid} trigger`, trigger, trigger.querySelector<HTMLElement>('.name')!, column);
        trigger.click();
        await settle(fixture);
        const panel = document.body.querySelector<HTMLElement>(`[data-testid="${testid}-panel"]`)!;
        expect(panel, `${testid}: opened no panel`).not.toBeNull();
        const name = [...panel.querySelectorAll<HTMLElement>('.name')].find((node) => node.textContent?.includes('Northwind'));
        expect(name, `${testid}: the panel lists no long name`).toBeDefined();
        const box = panel.getBoundingClientRect();
        expect(box.right, `${testid}: the panel is past the viewport`).toBeLessThanOrEqual(window.innerWidth);
        expectTruncated(`${testid} panel row`, name!.closest<HTMLElement>('.opt') ?? name!.parentElement!, name!, box);
        trigger.click();
        await settle(fixture);
      }
      const brand = nav.querySelector<HTMLElement>('app-side-nav-brand')!.getBoundingClientRect();
      const header = root.querySelector<HTMLElement>('[data-testid="board-header"]')!.getBoundingClientRect();
      expect(brand.bottom, 'the brand ends level with the header bar').toBeCloseTo(header.bottom, 0);

      nav.querySelector<HTMLElement>('[data-testid="side-nav-toggle"]')!.click();
      await settle(fixture);
      await new Promise((resolve) => setTimeout(resolve, 200)); // the width transition
      const rail = nav.getBoundingClientRect();
      expect(rail.width, 'the collapsed rail').toBeCloseTo(collapsed, 0);

      for (const testid of ['nav-graphs', 'nav-settings']) {
        const item = nav.querySelector<HTMLElement>(`[data-testid="${testid}"]`)!;
        const label = item.querySelector<HTMLElement>('.label')!;
        expect(getComputedStyle(label).opacity, `${testid}: the flyout shows before focus`).toBe('0');
        await userEvent.hover(item);
        expect(getComputedStyle(label).opacity, `${testid}: no flyout on hover`).toBe('1');
        await userEvent.unhover(item);
        // A key press first, so the focus that follows is keyboard focus (`:focus-visible`), as a Tab would give.
        await userEvent.keyboard('{Shift}');
        item.focus();
        expect(item.matches(':focus-visible'), `${testid}: not keyboard-focused`).toBe(true);
        expect(getComputedStyle(label).opacity, `${testid}: no flyout on keyboard focus`).toBe('1');
        const flyout = label.getBoundingClientRect();
        expect(flyout.left, `${testid}: the flyout overlaps the rail`).toBeGreaterThanOrEqual(rail.right);
        expect(flyout.right, `${testid}: the flyout is past the viewport`).toBeLessThanOrEqual(window.innerWidth);
        expect(flyout.top, `${testid}: the flyout is above the viewport`).toBeGreaterThanOrEqual(0);
        expect(flyout.bottom, `${testid}: the flyout is below the viewport`).toBeLessThanOrEqual(window.innerHeight);
        // The flyout takes no pointer events, which hit-testing would skip: let it take them while it is tested.
        label.style.pointerEvents = 'auto';
        const hit = document.elementFromPoint(flyout.left + flyout.width / 2, flyout.top + flyout.height / 2);
        label.style.pointerEvents = '';
        expect(label.contains(hit), `${testid}: the flyout is covered`).toBe(true);
        item.blur();
      }

      nav.querySelector<HTMLElement>('[data-testid="project-switcher"]')!.click();
      await settle(fixture);
      const panel = document.body.querySelector<HTMLElement>('[data-testid="project-switcher-panel"]')!;
      expect(panel, 'the project switcher opened no panel').not.toBeNull();
      const box = panel.getBoundingClientRect();
      expect(box.left, 'the panel opens over the rail').toBeGreaterThanOrEqual(rail.right);
      expect(box.right, 'the panel is past the viewport').toBeLessThanOrEqual(window.innerWidth);
      expect(box.bottom, 'the panel is below the viewport').toBeLessThanOrEqual(window.innerHeight);
    } finally {
      fixture.destroy();
      root.remove();
      localStorage.clear();
      window.removeEventListener('error', onError);
    }

    expect(pageErrors, `page errors fired during the sweep: ${pageErrors.join('; ')}`).toEqual([]);
  });
});

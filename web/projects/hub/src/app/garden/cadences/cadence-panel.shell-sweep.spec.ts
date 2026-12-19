import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { form } from '@angular/forms/signals';
import { provideRouter } from '@angular/router';
import { commands, page } from 'vitest/browser';

import {
  gardenCadence,
  gardenCadenceAttention,
  gardenCadenceErrand,
  gardenChore,
  gardenErrandRun,
} from '../core/cadence.builders';

import { type ChoreDraft } from '../core/cadence.domain';
import { toChoreDraft } from '../core/cadence.translate';
import { type CadencePanelVm, type ChoreFormVm, FleetCadencePanel } from './cadence-panel';
import { choreEditRules } from './chore.form';
import { cadencePanelVm } from './gardening-cadence-detail.model';

/**
 * The gardening cadence panel (`FleetCadencePanel`) at a desktop and a phone width — a real, headless-Chromium proof
 * that its header, rhythm and next moment, attention, and its Chores panel with their errands tables stack with no horizontal
 * overflow, that a long routine slug and a long attention reason wrap inside the panel, and that each errands table
 * scrolls inside its own box rather than widening the panel. jsdom lays out none of this, and gardening sits in the
 * hub's mobile bottom tab bar, so the phone width binds (`bzh:narrow-viewport-tier-rule`).
 *
 * Excluded from the default `ng test hub` run (`angular.json`'s `test.exclude`) — run it via `npm run shell-sweep`
 * (`web/scripts/shell-sweep.js`).
 */
const CADENCE = gardenCadence({
  slug: 'evening',
  name: 'Evening sweep over every scope the project keeps',
  chores: [
    gardenChore({ note: 'the nightly docs pass, over every linked scope, promoting what it finds' }),
    gardenChore({
      id: 'chr_2',
      key: 'samples',
      routine: 'a-routine-with-a-rather-long-slug-that-must-wrap-inside-its-row',
      scopes: ['web', 'hub', 'a-scope-the-project-does-not-hold'],
      mode: { kind: 'unknown', raw: 'sampled' },
      promote: false,
    }),
  ],
  attention: [gardenCadenceAttention({ chore: 'samples', scope: 'a-scope-the-project-does-not-hold' })],
});

const ERRANDS = [
  gardenCadenceErrand({ scope: 'blizzard', lastRun: gardenErrandRun() }),
  gardenCadenceErrand({ scope: 'blizzard-context', state: 'running', dueAt: null, lastRun: gardenErrandRun() }),
  gardenCadenceErrand({ chore: 'samples', scope: 'web', state: 'due' }),
  gardenCadenceErrand({
    chore: 'samples',
    scope: 'a-scope-the-project-does-not-hold',
    state: 'stopped',
    dueAt: null,
    attention: [{ chore: 'samples', scope: 'a-scope-the-project-does-not-hold', reason: 'scope_unknown' }],
  }),
];

const VM: CadencePanelVm = cadencePanelVm(CADENCE, null, ERRANDS)!;

async function render() {
  await TestBed.configureTestingModule({
    imports: [FleetCadencePanel],
    providers: [provideZonelessChangeDetection(), provideRouter([])],
  }).compileComponents();
  const fixture = TestBed.createComponent(FleetCadencePanel);
  fixture.componentRef.setInput('state', 'ready');
  fixture.componentRef.setInput('vm', VM);
  fixture.componentRef.setInput('canEdit', true);
  await fixture.whenStable();
  return fixture;
}

/** The design tokens are a global stylesheet the app build loads, never a standalone mount. */
async function loadDesignTokens(): Promise<void> {
  const styleEl = document.createElement('style');
  styleEl.textContent = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
  document.head.appendChild(styleEl);
}

/** The vertical gaps between a stack's laid-out children, in order. */
function stackGaps(stack: HTMLElement): number[] {
  const boxes = [...stack.children]
    .filter((c) => getComputedStyle(c).display !== 'none')
    .map((c) => c.getBoundingClientRect());
  return boxes.slice(1).map((box, i) => Math.round(box.top - boxes[i].bottom));
}

/** Whether any panel body opened a scrollport of its own, which would take the drag from the page column. */
function panelBodyScrolls(root: HTMLElement): boolean {
  return [...root.querySelectorAll<HTMLElement>('.p-body')].some((body) => {
    const overflowY = getComputedStyle(body).overflowY;
    return overflowY === 'auto' || overflowY === 'scroll';
  });
}

describe('gardening cadence panel layout shell sweep (web:shell-sweep)', () => {
  it.each([1280, 390])('renders unlinked errand dates in the metadata role at %ipx', async (width) => {
    const fixture = await render();
    fixture.componentRef.setInput('vm', {
      ...VM,
      chores: VM.chores.map((chore) => ({
        ...chore,
        errands: chore.errands.map((errand) =>
          errand.scope === 'blizzard' ? { ...errand, lastRunChunkId: null } : errand,
        ),
      })),
    });
    const root = fixture.nativeElement as HTMLElement;
    root.style.setProperty('--c-body', 'rgb(1, 2, 3)');
    root.style.setProperty('--c-meta', 'rgb(4, 5, 6)');
    document.body.appendChild(root);
    await fixture.whenStable();
    try {
      await page.viewport(width, 900);
      const row = root.querySelector<HTMLElement>('[data-testid="gardening-cadence-errand-nightly-blizzard"]')!;
      const cells = row.querySelectorAll('td');
      const lastRun = cells[2].querySelector<HTMLElement>('fleet-when')!;
      const due = cells[3].querySelector<HTMLElement>('fleet-when')!;
      expect(cells[2].querySelector('a')).toBeNull();
      for (const date of [lastRun, due]) {
        expect(date.textContent?.trim()).toBeTruthy();
        expect(getComputedStyle(date).color).toBe('rgb(4, 5, 6)');
      }
      expect(getComputedStyle(cells[0]).color).toBe('rgb(1, 2, 3)');
      expect(root.querySelector('[data-testid="gardening-cadence-errand-run"]')).not.toBeNull();
      const moment = root.querySelector<HTMLElement>('[data-testid="gardening-cadence-panel-moment"]')!;
      expect(moment.firstChild?.textContent?.trim()).toBeTruthy();
      expect(getComputedStyle(moment).color).toBe('rgb(4, 5, 6)');
      expect(getComputedStyle(moment.querySelector('fleet-when')!).color).toBe('rgb(4, 5, 6)');
    } finally {
      root.remove();
      await page.viewport(1280, 800);
    }
  });

  it.each([1280, 390])('stacks every block with no horizontal overflow at %ipx', async (width) => {
    const pageErrors: string[] = [];
    const onError = (e: ErrorEvent) => pageErrors.push(e.message);
    window.addEventListener('error', onError);

    const fixture = await render();
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(width, 900);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      const panel = root.querySelector<HTMLElement>('[data-testid="gardening-cadence-panel"]')!;
      expect(panel).not.toBeNull();
      const blocks = [
        'gardening-cadence-panel-facts',
        'gardening-cadence-panel-attention',
        'gardening-cadence-chore-nightly',
        'gardening-cadence-chore-samples',
      ].map((id) => root.querySelector<HTMLElement>(`[data-testid="${id}"]`)!);
      for (const block of blocks) expect(block).not.toBeNull();
      const tops = blocks.map((b) => b.getBoundingClientRect().top);
      expect(new Set(tops).size, `blocks did not stack — tops were ${tops.join(', ')}`).toBe(blocks.length);
      expect(root.querySelectorAll('[data-testid="gardening-cadence-panel-moment"]')).toHaveLength(1);
      const chores = root.querySelector<HTMLElement>('[data-testid="gardening-cadence-panel-chores"]')!;

      expect(
        panel.scrollWidth,
        `panel overflows horizontally at ${width}px (${panel.scrollWidth} > ${panel.clientWidth})`,
      ).toBeLessThanOrEqual(panel.clientWidth);
      for (const id of ['gardening-cadence-chore-samples', 'gardening-cadence-panel-attention']) {
        const block = root.querySelector<HTMLElement>(`[data-testid="${id}"]`)!;
        expect(block.scrollWidth, `${id} overflows at ${width}px`).toBeLessThanOrEqual(block.clientWidth);
      }
      expect(chores.scrollWidth, `the chores overflow at ${width}px`).toBeLessThanOrEqual(chores.clientWidth);
      for (const wrap of Array.from(root.querySelectorAll<HTMLElement>('.cp-table-wrap'))) {
        expect(wrap.getBoundingClientRect().right).toBeLessThanOrEqual(chores.getBoundingClientRect().right + 1);
      }
      // An edit dialog open on the long-routine chore, touched so any rule error shows, fits the viewport.
      const editTree = TestBed.runInInjectionContext(() =>
        form(signal<ChoreDraft>(toChoreDraft(CADENCE.chores[1])), choreEditRules),
      );
      editTree().markAsTouched();
      const choreForm: ChoreFormVm = { key: 'samples', form: editTree, scopeOptions: ['web', 'hub', 'gone'], scopesState: 'ready' };
      fixture.componentRef.setInput('choreForm', choreForm);
      await fixture.whenStable();
      const dialog = root.querySelector<HTMLElement>('[data-testid="gardening-chore-edit-dialog-samples"]')!;
      expect(dialog, 'the chore edit dialog is not rendered').not.toBeNull();
      expect(dialog.getBoundingClientRect().right).toBeLessThanOrEqual(width);
      expect(dialog.scrollWidth, `the chore edit dialog overflows at ${width}px`).toBeLessThanOrEqual(dialog.clientWidth);
      const urgency = root.querySelector<HTMLElement>('[data-testid="gardening-chore-edit-samples-urgency"]')!;
      expect(urgency).not.toBeNull();
      expect(urgency.getBoundingClientRect().right).toBeLessThanOrEqual(dialog.getBoundingClientRect().right + 1);
      fixture.componentRef.setInput('choreForm', null);
      await fixture.whenStable();
      const retire = root.querySelector<HTMLElement>('[data-testid="gardening-cadence-panel-retire"]')!;
      expect(retire.getBoundingClientRect().right).toBeLessThanOrEqual(width);
      for (const state of ['loading', 'error', 'empty'] as const) {
        fixture.componentRef.setInput('vm', { ...VM, chores: VM.chores.map((chore) => ({ ...chore, errandsState: state })) });
        await fixture.whenStable();
        const status = root.querySelector<HTMLElement>(`[data-testid="gardening-cadence-errands-${state}-nightly"]`)!;
        expect(status).not.toBeNull();
        expect(status.getBoundingClientRect().right).toBeLessThanOrEqual(chores.getBoundingClientRect().right + 1);
        expect(chores.scrollWidth).toBeLessThanOrEqual(chores.clientWidth);
      }
      expect(pageErrors).toEqual([]);
    } finally {
      root.remove();
      window.removeEventListener('error', onError);
      await page.viewport(1280, 800);
    }
  });

  it.each([390, 320])('lists the chosen scopes as checkboxes inside the chore edit dialog at %ipx', async (width) => {
    const fixture = await render();
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(width, 900);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      const editTree = TestBed.runInInjectionContext(() =>
        form(signal<ChoreDraft>(toChoreDraft(CADENCE.chores[1])), choreEditRules),
      );
      expect(editTree.scopesMode().value()).toBe('chosen');
      const scopeOptions = ['web', 'hub', 'a-scope-the-project-does-not-hold', 'another-linked-scope-with-a-long-operator-chosen-slug'];
      const choreForm: ChoreFormVm = { key: 'samples', form: editTree, scopeOptions, scopesState: 'ready' };
      fixture.componentRef.setInput('choreForm', choreForm);
      await fixture.whenStable();

      const dialog = root.querySelector<HTMLElement>('[data-testid="gardening-chore-edit-dialog-samples"]')!;
      expect(dialog, 'the chore edit dialog is not rendered').not.toBeNull();
      const edge = dialog.getBoundingClientRect().right;
      expect(edge).toBeLessThanOrEqual(width);
      expect(dialog.scrollWidth, `the chore edit dialog overflows at ${width}px`).toBeLessThanOrEqual(dialog.clientWidth);
      for (const slug of scopeOptions) {
        const box = root.querySelector<HTMLElement>(`[data-testid="gardening-chore-edit-samples-scope-${slug}"]`);
        expect(box, `the ${slug} checkbox is not rendered`).not.toBeNull();
        expect(box!.getBoundingClientRect().right, `the ${slug} checkbox leaves the dialog at ${width}px`).toBeLessThanOrEqual(edge + 1);
      }
    } finally {
      root.remove();
      await page.viewport(1280, 800);
    }
  });
});

/** On All with several projects the cadence panel leads with its project's labelled swatch, inside the header at each width; with
 * no marker it draws none. */
describe('gardening cadence panel project marker shell sweep (web:shell-sweep)', () => {
  it.each([1280, 390, 320])('leads the header with the project swatch, named for the project, at %ipx', async (width) => {
    const fixture = await render();
    fixture.componentRef.setInput('projectMarker', { color: '#336699', name: 'Platform engineering' });
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    try {
      await page.viewport(width, 900);
      await new Promise((resolve) => requestAnimationFrame(resolve));
      const swatch = root.querySelector<HTMLElement>('[data-testid="gardening-project-swatch"] [role="img"]')!;
      expect(swatch, 'the project swatch is not rendered').not.toBeNull();
      expect(swatch.getAttribute('aria-label')).toBe('Platform engineering');
      expect(swatch.getAttribute('title')).toBe('Platform engineering');
      expect(swatch.getBoundingClientRect().width).toBeGreaterThan(0);
      expect(swatch.getBoundingClientRect().right).toBeLessThanOrEqual(width);
      const header = swatch.closest<HTMLElement>('header')!;
      expect(header.scrollWidth, `the header overflows at ${width}px`).toBeLessThanOrEqual(header.clientWidth);

      fixture.componentRef.setInput('projectMarker', null);
      await fixture.whenStable();
      expect(root.querySelector('fleet-kit-swatch')).toBeNull();
    } finally {
      root.remove();
      await page.viewport(1280, 800);
    }
  });
});

describe('gardening cadence panel stack shell sweep (web:shell-sweep)', () => {
  it.each([1280, 390, 320])('spaces the panels one equal gap apart and leaves the page column the one scroller at %ipx', async (width) => {
    await loadDesignTokens();
    const fixture = await render();
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(width, 900);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      const stack = root.querySelector<HTMLElement>('fleet-kit-panel-stack')!;
      const gaps = stackGaps(stack);
      expect(gaps.length, 'the cadence and chores panels did not both stack').toBe(1);
      expect(gaps[0]).toBeGreaterThan(0);
      expect(panelBodyScrolls(root), 'a panel body opened its own scrollport').toBe(false);

      const chores = ['nightly', 'samples'].map(
        (key) => root.querySelector<HTMLElement>(`[data-testid="gardening-cadence-chore-${key}"]`)!.closest('li')!,
      );
      expect(getComputedStyle(chores[0]).borderTopWidth, 'the first chore opens on a hairline').toBe('0px');
      expect(getComputedStyle(chores[1]).borderTopWidth, 'consecutive chores lack their hairline').toBe('1px');
      const article = chores[1].querySelector<HTMLElement>('article')!;
      expect(getComputedStyle(article).borderTopWidth, 'a chore draws a second hairline of its own').toBe('0px');
      expect(root.scrollWidth, `the panels overflow at ${width}px`).toBeLessThanOrEqual(root.clientWidth);
    } finally {
      root.remove();
      await page.viewport(1280, 800);
    }
  });
});

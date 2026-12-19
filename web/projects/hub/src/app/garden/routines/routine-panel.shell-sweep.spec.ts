import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { form } from '@angular/forms/signals';
import { provideRouter } from '@angular/router';
import { commands, page } from 'vitest/browser';

import { FleetRoutinePanel, type RoutinePanelVm } from './routine-panel';
import { routineEditSchema } from './routine.form';

/** The design tokens are a global stylesheet the app build loads, never a standalone mount —
 * injected so the kit badges' tone colours resolve to real colours. */
async function loadDesignTokens(): Promise<void> {
  const css = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
  const styleEl = document.createElement('style');
  styleEl.textContent = css;
  document.head.appendChild(styleEl);
}

/** The computed colour a design token resolves to, read off a probe element. */
function tokenColor(token: string): string {
  const probe = document.createElement('span');
  probe.style.color = `var(${token})`;
  document.body.appendChild(probe);
  const color = getComputedStyle(probe).color;
  probe.remove();
  return color;
}

/**
 * The gardening routine panel's health blocks (the tooled half of
 * `blizzard-context:/verification/blizzard.md`'s `web:shell-sweep` method) — a real,
 * headless-Chromium proof that the record, related-scopes, strategy, trend,
 * measurement, and last-swept blocks genuinely stack at phone widths with no
 * horizontal overflow, and that the last-swept table's own long revision hashes wrap
 * inside their column rather than forcing the table wider than its section. jsdom lays
 * out a flex column and a
 * `table-layout: fixed` grid without ever checking whether either actually clips, so
 * this is exactly the class of layout claim `web:unit-test` cannot make good on
 * (`bzh:narrow-viewport-tier-rule`) — gardening sits in the hub's mobile bottom tab
 * bar, so the narrow widths are load-bearing, not incidental.
 *
 * Excluded from the default `ng test hub` run (`angular.json`'s `test.exclude`)
 * because it needs `--browsers=ChromiumHeadless`, not jsdom — run it via
 * `npm run shell-sweep` (`web/scripts/shell-sweep.js`).
 */
const VM: RoutinePanelVm = {
  record: {
    slug: 'nightly',
    name: 'nightly',
    graphName: 'garden-routine',
    graphId: 'gr_1',
    defaultScopeSlug: 'blizzard',
    modelEffort: 'claude-sonnet-5 · medium',
  },
  blockedReason: null,
  strategy: [
    { name: 'survey', prompt: 'Survey the repo for stale docstrings and dead code, one weed per finding.' },
    { name: 'deliver', prompt: 'Record the delta against the routine baseline.' },
  ],
  trend: { created: 4, outflow: 2, withdrawn: 1, reopened: 1 },
  measurements: [
    { scopeSlug: 'blizzard', producedAt: '2026-01-10T00:00:00Z', measurement: '3 findings resolved this sweep' },
  ],
  lastSwept: [
    {
      scopeSlug: 'blizzard',
      findingSetId: 'fins_01ABCDEFGHJKMNPQRSTVWXYZ0123',
      producedAt: '2026-01-10T00:00:00Z',
      revisions: [{ repo: 'blizzard', revision: '0123456789abcdef0123456789abcdef01234567' }, { repo: 'blizzard-context', revision: 'fedcba9876543210fedcba9876543210fedcba98' }],
    },
    { scopeSlug: 'never-swept-scope', findingSetId: null, producedAt: null, revisions: [] },
  ],
  windowLabel: 'last 28 days',
  relatedScopes: [{ slug: 'blizzard', isDefault: true }],
  retired: false,
  renderedRetired: false,
  recentRuns: [
    {
      chunkId: 'ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9',
      scopeSlug: 'a-scope-with-a-long-slug-that-must-wrap-inside-its-row',
      mode: 'delta',
      findings: 3,
      mintedAt: '2026-01-10T00:00:00Z',
    },
    { chunkId: 'ch_01KXKVVF1J3D6H6VYZ3XYN3YJA', scopeSlug: 'blizzard', mode: 'full', findings: 0, mintedAt: '2026-01-03T00:00:00Z' },
  ],
  recentRunsState: 'ready',
  measurementsState: 'ready',
  keptBy: [
    {
      cadenceSlug: 'evening',
      cadenceName: 'a-cadence-with-a-long-name-that-must-wrap-inside-its-fact',
      choreKey: 'nightly',
      nextMoment: '2026-01-11T02:00:00Z',
    },
    { cadenceSlug: 'weekly', cadenceName: 'weekly', choreKey: 'deep', nextMoment: null },
  ],
  keptByState: 'ready',
};

async function render(vm: RoutinePanelVm | null = VM, canEdit = false, state: 'loading' | 'empty' | 'ready' = 'ready') {
  await TestBed.configureTestingModule({
    imports: [FleetRoutinePanel],
    providers: [provideZonelessChangeDetection(), provideRouter([])],
  }).compileComponents();
  const fixture = TestBed.createComponent(FleetRoutinePanel);
  fixture.componentRef.setInput('state', state);
  fixture.componentRef.setInput('vm', vm);
  fixture.componentRef.setInput('canEdit', canEdit);
  fixture.componentRef.setInput('editable', canEdit);
  await fixture.whenStable();
  return fixture;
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

describe('gardening routine panel layout shell sweep (web:shell-sweep, blizzard#397)', () => {
  it.each([1280, 390])('renders the last-swept date in the metadata role at %ipx', async (width) => {
    const fixture = await render();
    const root = fixture.nativeElement as HTMLElement;
    root.style.setProperty('--c-body', 'rgb(1, 2, 3)');
    root.style.setProperty('--c-meta', 'rgb(4, 5, 6)');
    document.body.appendChild(root);
    try {
      await page.viewport(width, 900);
      const row = root.querySelector<HTMLElement>('[data-testid="gardening-routine-last-swept-blizzard"]')!;
      const date = row.querySelector<HTMLElement>('fleet-when')!;
      expect(date.textContent?.trim()).toBeTruthy();
      expect(getComputedStyle(date).color).toBe('rgb(4, 5, 6)');
      expect(getComputedStyle(row.querySelector('td')!).color).toBe('rgb(1, 2, 3)');
      const kept = root.querySelector<HTMLElement>('[data-testid="gardening-routine-kept-by-evening-nightly"]')!;
      const next = kept.querySelector<HTMLElement>('fleet-when')!;
      expect(next.textContent?.trim()).toBeTruthy();
      expect(getComputedStyle(next).color).toBe('rgb(4, 5, 6)');
      expect(kept.querySelector('a')).not.toBeNull();
    } finally {
      root.remove();
      await page.viewport(1280, 800);
    }
  });

  it.each([1280, 390, 320])('stacks every block with no horizontal overflow at %ipx', async (width) => {
    const pageErrors: string[] = [];
    const onError = (e: ErrorEvent) => pageErrors.push(e.message);
    const onRejection = (e: PromiseRejectionEvent) => pageErrors.push(String(e.reason));
    window.addEventListener('error', onError);
    window.addEventListener('unhandledrejection', onRejection);

    const fixture = await render();
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(width, 900);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      const panel = root.querySelector<HTMLElement>('[data-testid="gardening-routine-panel"]')!;
      expect(panel).not.toBeNull();

      const blockIds = [
        'gardening-routine-record',
        'gardening-routine-record-facts',
        'gardening-routine-recent-runs',
        'gardening-routine-scopes',
        'gardening-routine-strategy',
        'gardening-routine-trend',
        'gardening-routine-measurements',
        'gardening-routine-last-swept',
      ];
      const blocks = blockIds.map((id) => root.querySelector<HTMLElement>(`[data-testid="${id}"]`)!);
      for (const block of blocks) expect(block).not.toBeNull();

      const tops = blocks.map((b) => b.getBoundingClientRect().top);
      expect(new Set(tops).size, `blocks did not stack — tops were ${tops.join(', ')}`).toBe(blocks.length);

      expect(
        panel.scrollWidth,
        `panel overflows horizontally at ${width}px (${panel.scrollWidth} > ${panel.clientWidth})`,
      ).toBeLessThanOrEqual(panel.clientWidth);

      const table = root.querySelector<HTMLElement>('[data-testid="gardening-routine-last-swept"] table')!;
      expect(
        table.scrollWidth,
        `last-swept table overflows its own width at ${width}px (${table.scrollWidth} > ${table.clientWidth})`,
      ).toBeLessThanOrEqual(table.clientWidth);
    } finally {
      root.remove();
      window.removeEventListener('error', onError);
      window.removeEventListener('unhandledrejection', onRejection);
    }

    expect(pageErrors, `page errors fired during the sweep: ${pageErrors.join('; ')}`).toEqual([]);
  });
});

describe('gardening routine record label column shell sweep (web:shell-sweep)', () => {
  it.each([1280, 390, 320])('keeps every record label on one line at %ipx', async (width) => {
    const fixture = await render();
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(width, 900);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      // `Default urgency`, `Default scope` and `Model · effort` are wider than the kit fact grid's own
      // label column and would wrap to a second line against it — `routine-panel.css`
      // sizes this list's column to `max-content` instead. Line count is what the fix
      // is about, so the claim is that every label is exactly as tall as the shortest
      // one (`Graph`, one line at any width): a wrapped label is taller, and jsdom lays
      // out text without ever measuring it.
      const labels = Array.from(
        root.querySelectorAll<HTMLElement>('[data-testid="gardening-routine-record-facts"] dt'),
      );
      expect(labels.map((l) => l.textContent?.trim())).toEqual([
        'Graph',
        'Default urgency',
        'Default scope',
        'Model · effort',
        'Kept by',
      ]);
      const heights = labels.map((l) => l.getBoundingClientRect().height);
      expect(
        new Set(heights.map((h) => Math.round(h))).size,
        `a record label wrapped at ${width}px — heights were ${heights.join(', ')}`,
      ).toBe(1);
    } finally {
      root.remove();
    }
  });
});

describe('gardening routine panel lifecycle controls shell sweep (web:shell-sweep)', () => {
  it.each([1280, 390, 320])(
    'renders the retired state badge and the Re-enable control with no overflow at %ipx',
    async (width) => {
      await loadDesignTokens();
      const fixture = await render({ ...VM, retired: true, renderedRetired: true }, true);
      const root = fixture.nativeElement as HTMLElement;
      document.body.appendChild(root);
      await fixture.whenStable();

      try {
        await page.viewport(width, 900);
        await new Promise((resolve) => requestAnimationFrame(resolve));

        const record = root.querySelector<HTMLElement>('[data-testid="gardening-routine-record"]')!;
        expect(
          record.scrollWidth,
          `record header overflows at ${width}px (${record.scrollWidth} > ${record.clientWidth})`,
        ).toBeLessThanOrEqual(record.clientWidth);

        const state = root.querySelector('[data-testid="gardening-routine-panel-state"]');
        expect(state?.textContent?.trim()).toBe('retired');
        const badge = state!.querySelector<HTMLElement>('.badge')!;
        expect(getComputedStyle(badge).color, `${width}px: retired state is not the lifecycle red`).toBe(tokenColor('--red'));
        expect(getComputedStyle(badge).textTransform).toBe('uppercase');
        expect(root.querySelector('[data-testid="gardening-routine-panel-enable"]')).not.toBeNull();
        expect(root.querySelector('[data-testid="gardening-routine-run"]')).toBeNull();
        expect(root.querySelector('[data-testid="gardening-routine-retired-notice"]')).not.toBeNull();
      } finally {
        root.remove();
      }
    },
  );

  it.each([1280, 390])('renders the enabled state as a cyan kit label at %ipx', async (width) => {
    await loadDesignTokens();
    const fixture = await render(VM, true);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(width, 900);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      const state = root.querySelector<HTMLElement>('[data-testid="gardening-routine-panel-state"]')!;
      expect(state.textContent?.trim()).toBe('enabled');
      expect(getComputedStyle(state.querySelector<HTMLElement>('.badge')!).color).toBe(tokenColor('--cyan'));
    } finally {
      root.remove();
    }
  });
});

describe('gardening routine detail header shell sweep (web:shell-sweep)', () => {
  it.each([1280, 390])('holds the name, state, Run…, Edit and Retire, all on screen, at %ipx', async (width) => {
    const fixture = await render(VM, true);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(width, 900);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      const record = root.querySelector<HTMLElement>('[data-testid="gardening-routine-record"]')!;
      const parts = [
        record.querySelector('h3'),
        record.querySelector('[data-testid="gardening-routine-panel-state"]'),
        record.querySelector('[data-testid="gardening-routine-run"]'),
        record.querySelector('[data-testid="gardening-routine-panel-edit"]'),
        record.querySelector('[data-testid="gardening-routine-panel-retire"]'),
      ];
      for (const part of parts) {
        expect(part, `a header part is missing at ${width}px`).not.toBeNull();
        expect(part!.getBoundingClientRect().right).toBeLessThanOrEqual(width);
      }
      if (width >= 1280) {
        const top = parts[0]!.getBoundingClientRect().top;
        for (const part of parts) expect(Math.abs(part!.getBoundingClientRect().top - top)).toBeLessThan(12);
      }
      expect(record.scrollWidth).toBeLessThanOrEqual(record.clientWidth);

      record.querySelector<HTMLButtonElement>('[data-testid="gardening-routine-panel-edit"]')!.click();
      // The container answers Edit with the field tree; this sweep plays the container.
      fixture.componentRef.setInput(
        'editForm',
        TestBed.runInInjectionContext(() => form(signal({ graph: 'garden-routine', urgency: '' }), routineEditSchema(() => true))),
      );
      await fixture.whenStable();
      const dialog = root.querySelector<HTMLElement>('[data-testid="gardening-routine-edit-dialog"]');
      expect(dialog, `the edit dialog did not open at ${width}px`).not.toBeNull();
      expect(dialog!.getBoundingClientRect().right).toBeLessThanOrEqual(width);
      expect(dialog!.scrollWidth, `the edit dialog overflows at ${width}px`).toBeLessThanOrEqual(dialog!.clientWidth);
      for (const id of ['gardening-routine-panel-graph-input', 'gardening-routine-urgency-select']) {
        const control = dialog!.querySelector<HTMLElement>(`[data-testid="${id}"]`)!;
        expect(control, `${id} is missing from the dialog`).not.toBeNull();
        expect(control.getBoundingClientRect().right).toBeLessThanOrEqual(dialog!.getBoundingClientRect().right + 1);
      }
      fixture.componentRef.setInput('editForm', null);
      await fixture.whenStable();

      const keptBy = root.querySelector<HTMLElement>('[data-testid="gardening-routine-fact-kept-by"]')!;
      expect(keptBy.querySelectorAll('li')).toHaveLength(2);
      expect(keptBy.getBoundingClientRect().right, `Kept by overflows at ${width}px`).toBeLessThanOrEqual(width);

      const recent = root.querySelector<HTMLElement>('[data-testid="gardening-routine-recent-runs"]')!;
      expect(recent.querySelectorAll('li')).toHaveLength(2);
      expect(recent.scrollWidth, `recent runs overflow at ${width}px`).toBeLessThanOrEqual(recent.clientWidth);
    } finally {
      root.remove();
    }
  });

  it.each([1280, 390])('renders the loading, nothing-selected and no-runs states on their own at %ipx', async (width) => {
    const fixture = await render(null, false, 'loading');
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(width, 900);
      await new Promise((resolve) => requestAnimationFrame(resolve));
      expect(root.querySelector('[data-testid="gardening-routine-panel-empty"]')).toBeNull();
      expect(root.querySelector('[data-testid="gardening-routine-record"]')).toBeNull();

      fixture.componentRef.setInput('state', 'empty');
      await fixture.whenStable();
      const empty = root.querySelector<HTMLElement>('[data-testid="gardening-routine-panel-empty"]')!;
      expect(empty.getBoundingClientRect().right).toBeLessThanOrEqual(width);

      fixture.componentRef.setInput('state', 'ready');
      fixture.componentRef.setInput('vm', { ...VM, recentRuns: null, recentRunsState: 'loading' });
      await fixture.whenStable();
      expect(root.querySelector('[data-testid="gardening-routine-recent-runs-loading"]')).not.toBeNull();
      expect(root.querySelector('[data-testid="gardening-routine-recent-runs-empty"]')).toBeNull();

      fixture.componentRef.setInput('vm', { ...VM, keptBy: [], keptByState: 'empty' });
      await fixture.whenStable();
      const unkept = root.querySelector<HTMLElement>('[data-testid="gardening-routine-kept-by-none"]')!;
      expect(unkept.textContent).toContain('No cadence keeps it — it runs when started.');
      expect(unkept.getBoundingClientRect().right).toBeLessThanOrEqual(width);

      fixture.componentRef.setInput('vm', { ...VM, recentRuns: [], recentRunsState: 'empty' });
      await fixture.whenStable();
      const none = root.querySelector<HTMLElement>('[data-testid="gardening-routine-recent-runs-empty"]')!;
      expect(none.textContent).toContain('No runs in the last 28 days.');
      expect(none.getBoundingClientRect().right).toBeLessThanOrEqual(width);
    } finally {
      root.remove();
    }
  });
});

describe('related scopes async layout', () => {
  it.each([1280, 390, 320])('renders each read state without overflow at %ipx', async (width) => {
    const fixture = await render();
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    try {
      await page.viewport(width, 900);
      for (const [state, scopes, text] of [
        ['loading', null, 'Loading related scopes'],
        ['error', null, 'Related scopes unavailable'],
        ['empty', [], 'No scope is related to this routine'],
        ['ready', VM.relatedScopes, 'blizzard'],
      ] as const) {
        fixture.componentRef.setInput('relatedScopesState', state);
        fixture.componentRef.setInput('vm', { ...VM, relatedScopes: scopes });
        await fixture.whenStable();
        await new Promise((resolve) => requestAnimationFrame(resolve));
        const section = root.querySelector<HTMLElement>('[data-testid="gardening-routine-scopes"]')!;
        expect(section.textContent).toContain(text);
        expect(section.scrollWidth).toBeLessThanOrEqual(section.clientWidth);
        expect(section.getBoundingClientRect().right).toBeLessThanOrEqual(width);
      }
    } finally {
      root.remove();
    }
  });
});


/** On All with several projects the routine panel leads with its project's labelled swatch, inside the header at each width; with
 * no marker it draws none. */
describe('gardening routine panel project marker shell sweep (web:shell-sweep)', () => {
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

describe('gardening routine panel stack shell sweep (web:shell-sweep)', () => {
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
      expect(gaps.length, 'the routine, activity and strategy panels did not all stack').toBe(2);
      expect(new Set(gaps).size, `panel gaps differ at ${width}px: ${gaps.join(', ')}`).toBe(1);
      expect(gaps[0]).toBeGreaterThan(0);
      expect(panelBodyScrolls(root), 'a panel body opened its own scrollport').toBe(false);
      expect(root.scrollWidth, `the panels overflow at ${width}px`).toBeLessThanOrEqual(root.clientWidth);
    } finally {
      root.remove();
      await page.viewport(1280, 800);
    }
  });
});

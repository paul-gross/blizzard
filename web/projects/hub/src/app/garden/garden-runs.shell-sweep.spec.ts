import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { form } from '@angular/forms/signals';
import { provideRouter } from '@angular/router';
import { commands, page } from 'vitest/browser';

import { gardenFindingFact } from './core/finding.builders';
import { FleetFindingPanel, type FindingPanelVm } from './findings/finding-panel';
import { FleetProposalPanel } from './proposals/proposal-panel';
import { FleetRoutineProposalCounts, type ProposalCountsRowVm } from './routines/routine-proposal-counts';
import { FleetRunDelta, type RunDeltaVm } from './runs/run-delta';
import { FleetScopePanel, type ScopePanelVm } from './scopes/scope-panel';
import { SCOPE_DESCRIPTION_RULES } from './scopes/scope.form';
import { FleetRunList, type RunListRowVm } from './runs/run-list';

/**
 * The design tokens are a global stylesheet (`core/design/tokens.css`'s own doc comment),
 * loaded via each app's build `styles` — never by a standalone component test
 * (`hover-tint.shell-sweep.spec.ts`'s own note). The escalated-row claim below is about
 * a resolved `var(--red)`-derived color, so it reads the sheet's real text
 * (`commands.readFile`) and injects it as a `<style>` element itself, the same way.
 */
async function loadDesignTokens(): Promise<void> {
  const css = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
  const styleEl = document.createElement('style');
  styleEl.textContent = css;
  document.head.appendChild(styleEl);
}

/**
 * The gardening runs tab's own half of `web:shell-sweep` — a real,
 * headless-Chromium proof of the two classes of layout/style claim
 * jsdom cannot make: {@link FleetRunList}'s escalated row's own body must carry a
 * genuinely different computed `background-color` from a normal row's (not merely a
 * different class name jsdom would accept without evaluating it against the
 * stylesheet), and
 * {@link FleetRunDelta}'s finding-set blocks — and, within each set, its own
 * added/observed/gone groups — must genuinely stack with distinct `top`s rather than
 * overlapping at a phone width. Gardening sits in the hub's mobile bottom tab bar, so
 * the narrow widths bind (`bzh:narrow-viewport-tier-rule`).
 *
 * Excluded from the default `ng test hub` run (`angular.json`'s `test.exclude`)
 * because it needs `--browsers=ChromiumHeadless`, not jsdom — run it via
 * `npm run shell-sweep` (`web/scripts/shell-sweep.js`).
 */
const ROWS: readonly RunListRowVm[] = [
  {
    chunkId: 'ch_1',
    routineName: 'nightly',
    scopeSlug: 'blizzard',
    mode: 'full',
    mintedAt: '2026-01-10T00:00:00Z',
    laneStatus: 'done',
    escalated: false,
    counts: { added: 1, observed: 11, gone: 0 },
  },
  {
    chunkId: 'ch_2',
    routineName: 'nightly',
    scopeSlug: 'web',
    mode: 'delta',
    mintedAt: '2026-01-11T00:00:00Z',
    laneStatus: 'needs_human',
    escalated: true,
    counts: null,
  },
];

const DELTA_VM: RunDeltaVm = {
  chunkId: 'ch_1',
  routineName: 'nightly',
  scopeSlug: 'blizzard',
  mintedAt: '2026-01-10T00:00:00Z',
  escalation: null,
  sets: [
    {
      findingSetId: 'fins_1',
      revisionsLabel: 'blizzard@abc123',
      measurement: '3 findings',
      added: [{ findingId: 'fnd_1', findingClass: 'style', locus: 'a.py:1', summary: 'unused import', introduced: null }],
      observed: [{ findingId: 'fnd_2', findingClass: 'perf', locus: 'b.py:7', summary: 'still reproducing' }],
      gone: [{ findingId: 'fnd_3', note: 'resolved' }],
    },
    {
      findingSetId: 'fins_2',
      revisionsLabel: 'web@fedcba',
      measurement: null,
      added: [{ findingId: 'fnd_4', findingClass: 'lint', locus: 'b.py:9', summary: 'unused variable', introduced: null }],
      observed: [],
      gone: [],
    },
  ],
};

describe('FleetRunList escalated row shell sweep (web:shell-sweep, blizzard#401 Phase 3)', () => {
  it('gives an escalated row’s body a genuinely different computed background than a normal row’s, on top of whichever background the shared kit row itself is painting', async () => {
    await loadDesignTokens();
    await TestBed.configureTestingModule({
      imports: [FleetRunList],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    const fixture = TestBed.createComponent(FleetRunList);
    fixture.componentRef.setInput('rows', ROWS);
    fixture.componentRef.setInput('state', 'ready');
    await fixture.whenStable();
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    try {
      await page.viewport(390, 800);
      await fixture.whenStable();

      // The escalation tint rides `.rl-body`, the projected content inside
      // `fleet-kit-select-row`'s own inner `.row` element — that element's own
      // background is where *selection* paints (`kit-select-row.css`'s own
      // `.selected`), so the two backgrounds are compared where each is actually
      // drawn rather than both read off the row's chrome.
      const normalBody = root.querySelector<HTMLElement>(
        '[data-testid="gardening-run-row-ch_1"] .rl-body',
      )!;
      const escalatedBody = root.querySelector<HTMLElement>(
        '[data-testid="gardening-run-row-ch_2"] .rl-body',
      )!;
      const normalBg = getComputedStyle(normalBody).backgroundColor;
      const escalatedBg = getComputedStyle(escalatedBody).backgroundColor;
      expect(escalatedBg, 'the escalated row’s body must not share the normal row’s computed background').not.toBe(
        normalBg,
      );

      // The left edge belongs to selection unconditionally — an escalated row that
      // is not selected must not claim it, unlike the row's own tint.
      const normalRow = root.querySelector<HTMLElement>(
        '[data-testid="gardening-run-row-ch_1"] > .row',
      )!;
      const escalatedRow = root.querySelector<HTMLElement>(
        '[data-testid="gardening-run-row-ch_2"] > .row',
      )!;
      expect(
        getComputedStyle(escalatedRow).borderLeftColor,
        'an unselected escalated row must not claim the selection edge',
      ).toBe(getComputedStyle(normalRow).borderLeftColor);
    } finally {
      root.remove();
    }
  });
});

describe('FleetRunDelta stacking shell sweep (web:shell-sweep, blizzard#401 Phase 3)', () => {
  it('stacks every finding set, and each set’s added/observed/gone groups, with no overlap at 390px', async () => {
    await TestBed.configureTestingModule({
      imports: [FleetRunDelta],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
    const fixture = TestBed.createComponent(FleetRunDelta);
    fixture.componentRef.setInput('vm', DELTA_VM);
    fixture.componentRef.setInput('state', 'ready');
    await fixture.whenStable();
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    try {
      await page.viewport(390, 900);
      await fixture.whenStable();

      const set1 = root.querySelector<HTMLElement>('[data-testid="gardening-run-delta-set-fins_1"]')!;
      const set2 = root.querySelector<HTMLElement>('[data-testid="gardening-run-delta-set-fins_2"]')!;
      expect(set2.getBoundingClientRect().top, 'the second finding set did not land below the first').toBeGreaterThanOrEqual(
        set1.getBoundingClientRect().bottom,
      );

      const added = set1.querySelector<HTMLElement>('[data-testid="rd-group-added"]')!;
      const observed = set1.querySelector<HTMLElement>('[data-testid="rd-group-observed"]')!;
      const gone = set1.querySelector<HTMLElement>('[data-testid="rd-group-gone"]')!;
      expect(observed.getBoundingClientRect().top, 'observed did not land below added').toBeGreaterThanOrEqual(
        added.getBoundingClientRect().bottom,
      );
      expect(gone.getBoundingClientRect().top, 'gone did not land below observed').toBeGreaterThanOrEqual(
        observed.getBoundingClientRect().bottom,
      );

      expect(root.scrollWidth, `delta overflows horizontally at 390px (${root.scrollWidth} > ${root.clientWidth})`).toBeLessThanOrEqual(
        root.clientWidth,
      );
    } finally {
      root.remove();
    }
  });
});


/**
 * The two presentational panels the five-way gardening split added, swept here
 * rather than in a file of their own. Both make layout claims their CSS states in
 * prose and jsdom cannot evaluate, so both owe a real render
 * (`bzh:visual-change-needs-a-render`), at the narrow widths gardening is reached
 * at from the hub's mobile bottom tab bar (`bzh:narrow-viewport-tier-rule`).
 *
 * They live in this file deliberately. A *second* `*.shell-sweep.spec.ts` in the
 * hub project leaves `ng test hub` hanging after its suite passes — every test
 * green, the process never exiting — which reads in CI as a job that runs until it
 * is killed rather than as a failure. Adding these cases to a sweep file the
 * project already has costs nothing and avoids that entirely.
 */
const PANEL_FINDING: FindingPanelVm = {
  findingId: 'fnd_01KXKVVF1J3D6H6VYZ3XYN3YJ9',
  findingClass: 'stale-docstring',
  locus: 'src/blizzard/hub/store/internal/a-rather-long-module-path/invoice_ledger_reconciliation.py:142',
  state: 'live',
  exit: null,
  observedCount: 4,
  introducedRev: '4ba7ef06d9f1c2b3a4e5f60718293a4b5c6d7e8f',
  introducedAt: '2026-01-01T00:00:00Z',
  firstObservedAt: '2026-01-02T00:00:00Z',
  lastSeenAt: '2026-01-10T00:00:00Z',
  summary: 'Module docstring narrates the change history rather than stating the contract.',
  note: null,
  facts: [gardenFindingFact({ recordedAt: '2026-01-02T00:00:00Z' })],
  workItem: null,
  source: 'routine',
  severity: null,
  raisedByChunkId: null,
};

const PANEL_SCOPE: ScopePanelVm = {
  slug: 'blizzard',
  description: 'the hub, runner, CLI and board — a long description that must wrap inside its own column',
  retired: false,
  renderedRetired: false,
  relatedRoutines: [
    { slug: 'nightly', name: 'nightly', isDefault: true },
    { slug: 'weekly', name: 'weekly', isDefault: false },
  ],
  swept: { at: null, notSwept: 'not in 28 days' },
};

describe('gardening panels shell sweep (web:shell-sweep)', () => {
  it('caps populated proposal and finding prose at 1200px while filling narrower space', async () => {
    await TestBed.configureTestingModule({
      imports: [FleetProposalPanel, FleetFindingPanel],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
    const proposal = TestBed.createComponent(FleetProposalPanel);
    const finding = TestBed.createComponent(FleetFindingPanel);
    const prose = Array.from(
      { length: 20 },
      (_, i) => `Paragraph ${i} describes the evidence and the intended change in representative detail.`,
    ).join('\n\n');
    proposal.componentRef.setInput('state', 'ready');
    proposal.componentRef.setInput('vm', {
      proposalId: 'gp_1',
      origin: { kind: 'operator', createdBy: 'operator', routineName: null },
      proposalClass: 'fix-the-source',
      title: 'Improve the documentation',
      body: `## Case\n\n${prose}`,
      closure: null,
      createdAt: '2026-01-01T00:00:00Z',
      hasFindings: false,
    });
    finding.componentRef.setInput('state', 'ready');
    finding.componentRef.setInput('vm', { ...PANEL_FINDING, note: prose });
    const proposalRoot = proposal.nativeElement as HTMLElement;
    const findingRoot = finding.nativeElement as HTMLElement;
    document.body.append(proposalRoot, findingRoot);
    await Promise.all([proposal.whenStable(), finding.whenStable()]);

    try {
      for (const width of [1800, 390, 320]) {
        await page.viewport(width, 800);
        await new Promise((resolve) => requestAnimationFrame(resolve));
        const body = proposalRoot.querySelector<HTMLElement>('.pp-body')!;
        const markdown = body.querySelector<HTMLElement>('fleet-kit-markdown')!;
        const note = findingRoot.querySelector<HTMLElement>('[data-testid="fp-note"]')!;
        // The prose block host carries the cap, so the available width is its container's.
        const noteParent = note.closest('fleet-kit-prose-block')!.parentElement!;
        expect(markdown.textContent).toContain('Paragraph 19');
        expect(note.textContent).toContain('Paragraph 19');
        const bodyStyle = getComputedStyle(body);
        const bodyAvailable = body.clientWidth - parseFloat(bodyStyle.paddingLeft) - parseFloat(bodyStyle.paddingRight);
        const noteParentStyle = getComputedStyle(noteParent);
        const noteAvailable = noteParent.clientWidth - parseFloat(noteParentStyle.paddingLeft) -
          parseFloat(noteParentStyle.paddingRight);
        if (width === 1800) {
          expect(bodyAvailable).toBeGreaterThan(1200);
          expect(noteAvailable).toBeGreaterThan(1200);
        }
        for (const [label, element, available] of [
          ['proposal Markdown', markdown, bodyAvailable],
          ['finding Note', note, noteAvailable],
        ] as const) {
          const measured = element.getBoundingClientRect().width;
          expect(measured, `${width}px: ${label} exceeds its cap`).toBeLessThanOrEqual(1200);
          expect(measured, `${width}px: ${label} does not fill available width up to its cap`).toBeCloseTo(
            Math.min(1200, available), 0,
          );
          expect(element.scrollWidth, `${width}px: ${label} overflows horizontally`).toBeLessThanOrEqual(element.clientWidth);
        }
        for (const root of [proposalRoot, findingRoot]) {
          expect(root.scrollWidth, `${width}px: panel overflows horizontally`).toBeLessThanOrEqual(root.clientWidth);
        }
      }
    } finally {
      proposalRoot.remove();
      findingRoot.remove();
      await page.viewport(1280, 800);
    }
  });

  it('wraps the finding panel triage buttons rather than overflowing, at 1280/390/320px', async () => {
    await TestBed.configureTestingModule({
      imports: [FleetFindingPanel],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
    const fixture = TestBed.createComponent(FleetFindingPanel);
    fixture.componentRef.setInput('vm', PANEL_FINDING);
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('canControl', true);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      for (const width of [1280, 390, 320]) {
        await page.viewport(width, 800);
        await new Promise((resolve) => requestAnimationFrame(resolve));
        await fixture.whenStable();

        const actions = root.querySelector<HTMLElement>('[data-testid="gardening-finding-panel-actions"]');
        expect(actions, `${width}px: no action row in the DOM`).not.toBeNull();
        // `.fp-actions` wraps rather than spilling into a horizontal scroll.
        expect(
          actions!.scrollWidth,
          `${width}px: the action row scrolls horizontally — it spilled instead of wrapping`,
        ).toBeLessThanOrEqual(actions!.clientWidth);
      }

      // The claim is that the row *wraps*: at the narrowest width the buttons must
      // occupy more than one row, which a row that merely fits would not.
      const tops = new Set(
        Array.from(
          root.querySelectorAll<HTMLElement>('[data-testid="gardening-finding-panel-actions"] button'),
        ).map((b) => Math.round(b.getBoundingClientRect().top)),
      );
      expect(tops.size, '320px: every triage button shares one row — the flex-wrap never engaged').toBeGreaterThan(1);
    } finally {
      root.remove();
      await page.viewport(1280, 800);
    }
  });

  it('keeps the scope panel description editor inside its column, at 1280/390/320px', async () => {
    await TestBed.configureTestingModule({
      imports: [FleetScopePanel],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
    const fixture = TestBed.createComponent(FleetScopePanel);
    fixture.componentRef.setInput('vm', PANEL_SCOPE);
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('canEdit', true);
    fixture.componentRef.setInput(
      'descriptionForm',
      TestBed.runInInjectionContext(() => form(signal({ description: PANEL_SCOPE.description ?? '' }), SCOPE_DESCRIPTION_RULES)),
    );
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    root.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-edit"]')!.click();
    fixture.componentRef.setInput('editing', true);
    await fixture.whenStable();

    try {
      for (const width of [1280, 390, 320]) {
        await page.viewport(width, 800);
        await new Promise((resolve) => requestAnimationFrame(resolve));
        await fixture.whenStable();

        // The inline form stays inside its column at every swept width.
        const edit = root.querySelector<HTMLElement>('.sp-edit');
        expect(edit, `${width}px: no .sp-edit form in the DOM`).not.toBeNull();
        expect(
          edit!.scrollWidth,
          `${width}px: the edit form overflows its column`,
        ).toBeLessThanOrEqual(edit!.clientWidth);
      }
    } finally {
      root.remove();
      await page.viewport(1280, 800);
    }
  });
});

const PROPOSAL_COUNTS_ROWS: readonly ProposalCountsRowVm[] = [
  {
    origin: 'routine-run',
    proposalClass: 'stale-docstring',
    created: 6,
    open: 2,
    passed: 1,
    acceptedWithItem: 3,
    acceptedWithoutItem: 0,
  },
  {
    origin: 'routine-run',
    proposalClass: 'dead-code',
    created: 3,
    open: 0,
    passed: 2,
    acceptedWithItem: 0,
    acceptedWithoutItem: 1,
  },
];

/**
 * The routine detail's garden-proposal counts table — reachable from
 * the hub's mobile bottom tab bar's Gardening tab, same as everything else in this
 * file (`bzh:narrow-viewport-tier-rule`). Its own real CSS layout claim jsdom cannot
 * make: the table stays inside its own column at a phone width rather than forcing a
 * horizontal scroll (`bzh:visual-change-needs-a-render`); and the empty state renders
 * distinctly through `fleet-kit-async-state` rather than a blank table.
 */
describe('FleetRoutineProposalCounts layout shell sweep (web:shell-sweep, blizzard#547)', () => {
  it('keeps the counts table inside its own column with no horizontal overflow at 390px', async () => {
    await TestBed.configureTestingModule({
      imports: [FleetRoutineProposalCounts],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    const fixture = TestBed.createComponent(FleetRoutineProposalCounts);
    fixture.componentRef.setInput('rows', PROPOSAL_COUNTS_ROWS);
    fixture.componentRef.setInput('state', 'ready');
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(390, 600);
      await fixture.whenStable();

      expect(
        root.scrollWidth,
        `proposal counts table overflows horizontally at 390px (${root.scrollWidth} > ${root.clientWidth})`,
      ).toBeLessThanOrEqual(root.clientWidth);
    } finally {
      root.remove();
    }
  });

  it('renders the empty state distinctly from a blank table when there are no rows', async () => {
    await TestBed.configureTestingModule({
      imports: [FleetRoutineProposalCounts],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    const fixture = TestBed.createComponent(FleetRoutineProposalCounts);
    fixture.componentRef.setInput('rows', []);
    fixture.componentRef.setInput('state', 'empty');
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(390, 600);
      await fixture.whenStable();

      const empty = root.querySelector('[data-testid="gardening-routine-proposal-counts-empty"]');
      expect(empty?.textContent).toContain('No garden proposals in this window.');
      expect(root.querySelector('[data-testid="gardening-routine-proposal-counts-table"]')).toBeNull();
    } finally {
      root.remove();
    }
  });
});

/** One project-marked and one unmarked row of {@link FleetRunList}, mounted bare: on All with several projects the marked
 * row carries its project's labelled swatch and its tint, the unmarked row neither, and neither overflows. */
describe('FleetRunList project marker shell sweep (web:shell-sweep)', () => {
  it.each([1280, 390, 320])('draws the project swatch and tint on a marked row only, with no overflow, at %ipx', async (width) => {
    await TestBed.configureTestingModule({
      imports: [FleetRunList],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
    const fixture = TestBed.createComponent(FleetRunList);
    fixture.componentRef.setInput('rows', [
        { ...ROWS[0], chunkId: 'ch_a', project: { color: '#336699', name: 'Platform engineering' } },
        { ...ROWS[0], chunkId: 'ch_b' },
      ]);
    fixture.componentRef.setInput('state', 'ready');
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    try {
      await page.viewport(width, 900);
      await fixture.whenStable();
      const marked = root.querySelector<HTMLElement>('[data-testid="gardening-run-row-ch_a"]')!;
      const plain = root.querySelector<HTMLElement>('[data-testid="gardening-run-row-ch_b"]')!;
      const swatch = marked.querySelector<HTMLElement>('fleet-kit-swatch [role="img"]')!;
      expect(swatch.getAttribute('aria-label')).toBe('Platform engineering');
      expect(swatch.getAttribute('title')).toBe('Platform engineering');
      expect(swatch.getBoundingClientRect().width).toBeGreaterThan(0);
      expect(plain.querySelector('fleet-kit-swatch')).toBeNull();
      expect(marked.classList.contains('tinted')).toBe(true);
      expect(plain.classList.contains('tinted')).toBe(false);
      expect(getComputedStyle(marked.querySelector('.row')!).backgroundColor).not.toBe(
        getComputedStyle(plain.querySelector('.row')!).backgroundColor,
      );
      for (const row of [marked, plain]) {
        expect(row.scrollWidth, `a row overflows at ${width}px`).toBeLessThanOrEqual(row.clientWidth);
      }
      expect(swatch.getBoundingClientRect().right).toBeLessThanOrEqual(marked.getBoundingClientRect().right);
      // The swatch sits inline in the routine name: level with its first glyph, ahead of it with a gap.
      const routine = marked.querySelector<HTMLElement>('.rl-routine')!;
      expect(routine.contains(swatch), 'the swatch is not inline in the routine name').toBe(true);
      const swatchBox = swatch.getBoundingClientRect();
      const glyph = firstGlyphBox(routine);
      expect(Math.abs((swatchBox.top + swatchBox.bottom) / 2 - (glyph.top + glyph.bottom) / 2), 'the swatch is not on the first line').toBeLessThan(glyph.height / 2);
      expect(glyph.left - swatchBox.right, 'no gap between swatch and routine').toBeGreaterThanOrEqual(4);
    } finally {
      root.remove();
      await page.viewport(1280, 800);
    }
  });
});

describe('FleetRunDelta project marker shell sweep (web:shell-sweep)', () => {
  it.each([1280, 390, 320])('leads the run header with the project swatch, named for the project, at %ipx', async (width) => {
    await TestBed.configureTestingModule({
      imports: [FleetRunDelta],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
    const fixture = TestBed.createComponent(FleetRunDelta);
    fixture.componentRef.setInput('vm', DELTA_VM);
    fixture.componentRef.setInput('state', 'ready');
    fixture.componentRef.setInput('projectMarker', { color: '#336699', name: 'Platform engineering' });
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    try {
      await page.viewport(width, 900);
      await fixture.whenStable();
      const header = root.querySelector<HTMLElement>('[data-testid="gardening-run-delta-meta"]')!;
      const swatch = header.querySelector<HTMLElement>('fleet-kit-swatch [role="img"]')!;
      expect(swatch.getAttribute('aria-label')).toBe('Platform engineering');
      expect(swatch.getBoundingClientRect().width).toBeGreaterThan(0);
      const ref = header.querySelector<HTMLElement>('[data-testid="gardening-run-delta-chunk-link"]')!;
      expect(ref.getBoundingClientRect().left - swatch.getBoundingClientRect().right, 'no gap between swatch and run ref').toBeGreaterThanOrEqual(4);
      expect(header.scrollWidth, `the run header overflows at ${width}px`).toBeLessThanOrEqual(header.clientWidth);

      fixture.componentRef.setInput('projectMarker', null);
      await fixture.whenStable();
      expect(root.querySelector('fleet-kit-swatch')).toBeNull();
    } finally {
      root.remove();
      await page.viewport(1280, 800);
    }
  });
});

/** The box of the first visible character in `el`'s own text, after any inline marker. */
function firstGlyphBox(el: HTMLElement): DOMRect {
  const text = [...el.childNodes].find((n) => n.nodeType === Node.TEXT_NODE && /\S/.test(n.textContent ?? ''))!;
  const at = text.textContent!.search(/\S/);
  const range = document.createRange();
  range.setStart(text, at);
  range.setEnd(text, at + 1);
  return range.getBoundingClientRect();
}

import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { commands, page } from 'vitest/browser';

import { FleetFindingList, type FindingListRowVm } from '../core/finding-list';

/**
 * The design tokens are a global stylesheet (`core/design/tokens.css`'s own doc comment),
 * loaded via each app's build `styles` — never by a standalone component test
 * (`hover-tint.shell-sweep.spec.ts`'s own note). The gone-row tint claim below is
 * about a resolved warning color, so it reads the sheet's real text
 * (`commands.readFile`) and injects it as a `<style>` element itself, the same way.
 */
async function loadDesignTokens(): Promise<void> {
  const css = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
  const styleEl = document.createElement('style');
  styleEl.textContent = css;
  document.head.appendChild(styleEl);
}

/**
 * The findings triage list's own half of `web:shell-sweep` — a real,
 * headless-Chromium proof of the three classes of claim jsdom cannot make: the
 * list itself must stay unclipped at the phone widths gardening is actually
 * reached at (`bzh:narrow-viewport-tier-rule`); a `gone`-flagged row must
 * carry a genuinely different computed style from a plain row — not merely a
 * different class name jsdom would accept without evaluating it against
 * `finding-list.css`; and the row's own summary headline must genuinely clamp to
 * three lines rather than merely carrying the `-webkit-line-clamp` declaration —
 * jsdom performs no layout, so it cannot tell a clamped headline from an
 * unclamped one.
 */
const ROWS: readonly FindingListRowVm[] = [
  {
    findingId: 'fin_1',
    findingClass: 'style',
    locus: 'a.py:1',
    summary: 'unused import',
    state: 'live',
    exit: null,
    lastSeenAt: '2026-01-05T00:00:00Z',
    routineName: null,
    scopeSlug: null,
    source: 'routine',
    severity: null,
    raisedByChunkId: null,
  },
  {
    findingId: 'fin_2',
    findingClass: 'lint',
    locus: 'b.py:9',
    summary: 'unused variable',
    state: 'gone',
    exit: null,
    lastSeenAt: '2026-01-06T00:00:00Z',
    routineName: null,
    scopeSlug: null,
    source: 'routine',
    severity: null,
    raisedByChunkId: null,
  },
  {
    findingId: 'fin_3',
    findingClass: 'style',
    locus: 'c.py:4',
    summary: 'missing docstring',
    state: 'live',
    exit: null,
    lastSeenAt: '2026-01-04T00:00:00Z',
    routineName: null,
    scopeSlug: null,
    source: 'routine',
    severity: null,
    raisedByChunkId: null,
  },
  {
    findingId: 'fin_4',
    findingClass: 'lint',
    locus: 'd.py:12',
    summary: 'unreachable code',
    state: 'resolved',
    exit: 'outflow',
    lastSeenAt: null,
    routineName: null,
    scopeSlug: null,
    source: 'routine',
    severity: null,
    raisedByChunkId: null,
  },
  {
    findingId: 'fin_5',
    findingClass: 'lint',
    locus: 'e.py:3',
    summary: 'delivered by a closed work item',
    state: 'delivered',
    exit: null,
    lastSeenAt: '2026-01-07T00:00:00Z',
    routineName: null,
    scopeSlug: null,
    source: 'routine',
    severity: null,
    raisedByChunkId: null,
  },
  {
    findingId: 'fin_6',
    findingClass: 'lint',
    locus: 'f.py:8',
    summary: 'stale helper',
    state: 'wont-fix',
    exit: 'withdrawn',
    lastSeenAt: null,
    routineName: null,
    scopeSlug: null,
    source: 'routine',
    severity: null,
    raisedByChunkId: null,
  },
];

async function mount(rows: readonly FindingListRowVm[] = ROWS) {
  TestBed.resetTestingModule();
  await TestBed.configureTestingModule({
    imports: [FleetFindingList],
    providers: [provideZonelessChangeDetection(), provideRouter([])],
  }).compileComponents();
  const fixture = TestBed.createComponent(FleetFindingList);
  fixture.componentRef.setInput('rows', rows);
  fixture.componentRef.setInput('state', 'ready');
  await fixture.whenStable();
  const root = fixture.nativeElement as HTMLElement;
  document.body.appendChild(root);
  return { fixture, root };
}

describe('FleetFindingList list-layout shell sweep (web:shell-sweep)', () => {
  it('keeps the list itself unclipped at 1400/390/320px', async () => {
    const { root } = await mount();
    try {
      for (const width of [1400, 390, 320]) {
        await page.viewport(width, 800);
        await new Promise((resolve) => requestAnimationFrame(resolve));

        expect(
          root.scrollWidth,
          `${width}px: the findings list overflows horizontally (${root.scrollWidth} > ${root.clientWidth})`,
        ).toBeLessThanOrEqual(root.clientWidth);
      }
    } finally {
      root.remove();
    }
  });
});

describe('FleetFindingList gone-row tint shell sweep (web:shell-sweep)', () => {
  it.each([1400, 390])('gives a gone-flagged row the warning tint at %ipx, leaving the selection edge alone', async (width) => {
    await loadDesignTokens();
    const { root } = await mount();
    try {
      await page.viewport(width, 800);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      // Separate the semantic warning role from the badge's palette tone.
      root.style.setProperty('--c-warn', 'rgb(11, 22, 33)');
      root.style.setProperty('--orange', 'rgb(200, 100, 50)');
      root.style.setProperty('--amber', 'rgb(100, 200, 50)');
      const reference = document.createElement('div');
      reference.style.background = 'color-mix(in srgb, var(--c-warn) 10%, transparent)';
      root.appendChild(reference);
      // The gone tint rides `.fl-body`, the projected content inside
      // `fleet-kit-select-row`'s own inner `.row` element — `run-list.ts`'s own
      // `.rl-body` shape, compared here where each background is actually drawn
      // rather than on the row's chrome (`kit-select-row.css`'s own `.selected`).
      const plainBody = root.querySelector<HTMLElement>(
        '[data-testid="gardening-finding-row-fin_1"] .fl-body',
      )!;
      const goneBody = root.querySelector<HTMLElement>(
        '[data-testid="gardening-finding-row-fin_2"] .fl-body',
      )!;
      const plainBg = getComputedStyle(plainBody).backgroundColor;
      const goneBg = getComputedStyle(goneBody).backgroundColor;
      expect(goneBg).toBe(getComputedStyle(reference).backgroundColor);
      expect(goneBg, `a gone-flagged row's background (${goneBg}) must not read as a plain row's (${plainBg})`).not.toBe(
        plainBg,
      );

      // The left edge belongs to selection unconditionally — an unselected
      // gone-flagged row must not claim it.
      const plainRow = root.querySelector<HTMLElement>(
        '[data-testid="gardening-finding-row-fin_1"] > .row',
      )!;
      const goneRow = root.querySelector<HTMLElement>(
        '[data-testid="gardening-finding-row-fin_2"] > .row',
      )!;
      expect(
        getComputedStyle(goneRow).borderLeftColor,
        'an unselected gone-flagged row must not claim the selection edge',
      ).toBe(getComputedStyle(plainRow).borderLeftColor);
    } finally {
      root.remove();
      await page.viewport(1280, 800);
    }
  });
});

describe('FleetFindingList delivered-state badge shell sweep (web:shell-sweep)', () => {
  it('gives a delivered row’s state badge a genuinely different computed background than a resolved row’s (blizzard#583)', async () => {
    await loadDesignTokens();
    const { root } = await mount();
    try {
      await page.viewport(1400, 800);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      // `delivered` reads `takeover`'s tone, distinct from
      // `resolved`'s `done` — jsdom would accept either CSS custom-property
      // reference without evaluating it, so this only passes if the browser
      // actually resolves the two to different colors. The testid rides
      // `fleet-kit-badge`'s own host element; the `background` it sets lives on
      // the projected `.badge` span inside (`kit-badge.html`'s own style binding).
      const resolvedBadge = root.querySelector<HTMLElement>('[data-testid="gardening-finding-state-fin_4"] .badge')!;
      const deliveredBadge = root.querySelector<HTMLElement>('[data-testid="gardening-finding-state-fin_5"] .badge')!;
      // `wont-fix` falls back to `idle`; comparing against it too catches a deleted
      // `delivered: 'takeover'` entry, which a resolved-only comparison would miss.
      const wontFixBadge = root.querySelector<HTMLElement>('[data-testid="gardening-finding-state-fin_6"] .badge')!;
      const resolvedBg = getComputedStyle(resolvedBadge).backgroundColor;
      const deliveredBg = getComputedStyle(deliveredBadge).backgroundColor;
      const idleBg = getComputedStyle(wontFixBadge).backgroundColor;
      expect(
        deliveredBg,
        `a delivered badge's background (${deliveredBg}) must not read as a resolved badge's (${resolvedBg})`,
      ).not.toBe(resolvedBg);
      expect(
        deliveredBg,
        `a delivered badge's background (${deliveredBg}) must not read as the idle fallback's (${idleBg})`,
      ).not.toBe(idleBg);
    } finally {
      root.remove();
    }
  });
});

describe('FleetFindingList summary headline clamp shell sweep (web:shell-sweep)', () => {
  it('genuinely clamps a long summary to three lines rather than letting it grow the row', async () => {
    const LONG_SUMMARY = Array.from(
      { length: 20 },
      (_, i) => `Sentence number ${i} of a long agent-written summary that runs on and on.`,
    ).join(' ');
    const { root } = await mount([
      {
        findingId: 'fin_short',
        findingClass: 'style',
        locus: 'a.py:1',
        summary: 'one short line',
        state: 'live',
        exit: null,
        lastSeenAt: '2026-01-05T00:00:00Z',
        routineName: null,
        scopeSlug: null,
        source: 'routine',
        severity: null,
        raisedByChunkId: null,
      },
      {
        findingId: 'fin_long',
        findingClass: 'style',
        locus: 'a.py:1',
        summary: LONG_SUMMARY,
        state: 'live',
        exit: null,
        lastSeenAt: '2026-01-05T00:00:00Z',
        routineName: null,
        scopeSlug: null,
        source: 'routine',
        severity: null,
        raisedByChunkId: null,
      },
    ]);
    try {
      await page.viewport(1400, 800);
      await new Promise((resolve) => requestAnimationFrame(resolve));

      // A genuine one-line reference measured in the same rendered tree — not
      // `getComputedStyle().lineHeight`, which Chromium reports as the literal
      // keyword `normal` (unparseable) when no `line-height` is set.
      const oneLine = root.querySelector<HTMLElement>('[data-testid="gardening-finding-row-fin_short"] .fl-summary')!;
      const headline = root.querySelector<HTMLElement>('[data-testid="gardening-finding-row-fin_long"] .fl-summary')!;
      const oneLineHeight = oneLine.getBoundingClientRect().height;
      const clampedHeight = headline.getBoundingClientRect().height;

      // A genuinely clamped headline renders at (at most, allowing for rounding)
      // three lines tall regardless of how much text it carries — the twenty
      // sentences above run to well beyond three lines unclamped, so a
      // `-webkit-line-clamp: 3` declaration that jsdom would accept without
      // evaluating is not enough; this only passes if the browser actually clips
      // the box.
      expect(
        clampedHeight,
        `the clamped headline's rendered height (${clampedHeight}px) exceeds three lines (${oneLineHeight * 3}px) — the summary is not actually clamping`,
      ).toBeLessThanOrEqual(oneLineHeight * 3 + 1);
    } finally {
      root.remove();
    }
  });
});

/** One project-marked and one unmarked row of {@link FleetFindingList}, mounted bare: on All with several projects the marked
 * row carries its project's labelled swatch and its tint, the unmarked row neither, and neither overflows. */
describe('FleetFindingList project marker shell sweep (web:shell-sweep)', () => {
  it.each([1280, 390, 320])('draws the project swatch and tint on a marked row only, with no overflow, at %ipx', async (width) => {
    await TestBed.configureTestingModule({
      imports: [FleetFindingList],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
    const fixture = TestBed.createComponent(FleetFindingList);
    fixture.componentRef.setInput('rows', [
        { findingId: 'fnd_a', findingClass: 'stale-docstring', locus: 'src/a.py:1', summary: 'docstring narrates a removed parameter', state: 'live', exit: null, lastSeenAt: '2026-01-10T00:00:00Z', routineName: 'nightly', scopeSlug: 'blizzard', source: 'routine', severity: null, raisedByChunkId: null, project: { color: '#336699', name: 'Platform engineering' } },
        { findingId: 'fnd_b', findingClass: 'unused-import', locus: 'src/b.ts:9', summary: 'import no longer referenced', state: 'live', exit: null, lastSeenAt: null, routineName: 'weekly', scopeSlug: 'web', source: 'routine', severity: null, raisedByChunkId: null },
      ] satisfies readonly FindingListRowVm[]);
    fixture.componentRef.setInput('state', 'ready');
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    try {
      await page.viewport(width, 900);
      await fixture.whenStable();
      const marked = root.querySelector<HTMLElement>('[data-testid="gardening-finding-row-fnd_a"]')!;
      const plain = root.querySelector<HTMLElement>('[data-testid="gardening-finding-row-fnd_b"]')!;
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
      // The swatch sits inline in the summary: level with its first glyph, ahead of it with a gap.
      const summary = marked.querySelector<HTMLElement>('.fl-summary')!;
      expect(summary.contains(swatch), 'the swatch is not inline in the summary').toBe(true);
      const swatchBox = swatch.getBoundingClientRect();
      const glyph = firstGlyphBox(summary);
      expect(Math.abs((swatchBox.top + swatchBox.bottom) / 2 - (glyph.top + glyph.bottom) / 2), 'the swatch is not on the first line').toBeLessThan(glyph.height / 2);
      expect(glyph.left - swatchBox.right, 'no gap between swatch and summary').toBeGreaterThanOrEqual(4);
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

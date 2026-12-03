import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter, Router, RouterOutlet, type Routes } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import {
  gardenFindingDetailView,
  gardenFindingView,
  gardenRoutineView,
  gardenScopeView,
  OPERATOR_ME_RESPONSE,
  projectView,
  settle,
  stubHubClient,
} from 'fleet/testing';
import { page } from 'vitest/browser';

import { GardeningFindingDetail } from './gardening-finding-detail';
import { GardeningFindingsPage } from './gardening-findings-page';

/**
 * The findings tab's own filter row: widened to every
 * routine and every scope, the four dropdowns (routine, scope, class, state) each
 * carry a leading "All" option, and a row from a widened bucket carries its
 * own routine/scope alongside the class and ref (`finding-list.css`'s `.fl-routine`/
 * `.fl-scope`). A real, headless-Chromium proof
 * (`blizzard-context:/verification/blizzard.md`'s `web:shell-sweep` method) that
 * neither genuinely overflows at the phone widths gardening is reached at
 * (`bzh:narrow-viewport-tier-rule`) — jsdom lays out the grid/flex chains involved
 * without ever checking whether a long routine/scope pair actually overflows them.
 * Also proves a long, unbroken class name still shrinks-and-ellipsizes on
 * `.fl-class`'s own line, alongside `.fl-ref`, rather than wrapping the ref onto a
 * second line once `.fl-routine`/`.fl-scope` render too — jsdom would
 * happily lay out `flex-wrap: wrap` without ever exercising the hypothetical-size
 * wrap decision the bug lived in.
 *
 * A second sweep alongside it covers a review-sourced finding
 * (`fnd_3` below) — no routine at all, its own `severity` and raising chunk
 * (`raised_by_chunk_id`) rendered in the routine/scope pair's own wrapping slot
 * (`finding-list.css`'s `.fl-source`/`.fl-severity`/`.fl-raised-by`) — the same
 * genuine-overflow proof jsdom cannot make for that row either.
 *
 * Excluded from the default `ng test hub` run (`angular.json`'s `test.exclude`) —
 * run it via `npm run shell-sweep` (`web/scripts/shell-sweep.js`).
 */
const ROUTINES = [
  gardenRoutineView({
    routine_id: 'rtn_1',
    name: 'nightly',
    slug: 'nightly',
    default_scope_slug: 'blizzard',
    default_model: ['claude-sonnet-5'],
    default_effort: 'medium',
  }),
  gardenRoutineView({
    routine_id: 'rtn_2',
    name: 'weekly',
    slug: 'weekly',
    default_scope_slug: 'web',
    default_model: ['claude-sonnet-5'],
    default_effort: 'medium',
  }),
];

const SCOPES = [
  gardenScopeView({ slug: 'blizzard', description: 'the hub, runner, CLI and board' }),
  gardenScopeView({ slug: 'web', description: 'the Angular workspace' }),
];

/** Two findings from two distinct routines and two distinct scopes, so the
 * disambiguation markup has something genuine to render. `fnd_1`'s
 * `class` is deliberately a long, unbroken 40+ character run — proves `.fl-class`
 * shrinks-and-ellipsizes on its own line rather than pushing `.fl-ref` onto a
 * second line once `.fl-routine`/`.fl-scope` also render. */
const FINDINGS = [
  gardenFindingView({
    finding_id: 'fnd_1',
    routine_name: 'nightly',
    scope_slug: 'blizzard',
    class: 'stale-docstring-with-a-genuinely-long-unbroken-class-name',
    locus: 'src/a.py:1',
    summary: 'docstring narrates a removed parameter',
    state: 'live',
    live: true,
    observed_count: 1,
    last_seen_at: '2026-01-10T00:00:00Z',
  }),
  gardenFindingView({
    finding_id: 'fnd_2',
    routine_name: 'weekly',
    scope_slug: 'web',
    class: 'unused-import',
    locus: 'src/b.ts:9',
    summary: 'import no longer referenced',
    state: 'live',
    live: true,
    observed_count: 1,
    last_seen_at: '2026-01-10T00:00:00Z',
  }),
  /** A review-sourced finding — `routine_name` is `null` (a review
   * finding carries no routine at all, never merely an unnamed one), and it carries
   * its own `severity` and `raised_by_chunk_id` in place of the routine/scope
   * disambiguation the two rows above render. Proves the row shows that gracefully
   * rather than blank or broken at the narrow widths gardening is reached at. */
  gardenFindingView({
    finding_id: 'fnd_3',
    routine_name: null,
    scope_slug: 'blizzard',
    class: 'missing-error-handling',
    locus: 'src/c.py:20',
    summary: 'no error handling for a network failure the review flagged',
    state: 'live',
    live: true,
    observed_count: 1,
    last_seen_at: '2026-01-11T00:00:00Z',
    source: 'review',
    severity: 'blocking',
    raised_by_chunk_id: 'ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9',
  }),
];

/** `gardening-page-grids.shell-sweep.spec.ts`'s own shell stand-in, reproduced here
 * so the height chain `.gf-layout` resolves against is the real one. */
@Component({
  selector: 'app-test-gardening-findings-filters-host',
  imports: [RouterOutlet],
  template: '<div class="shell-body"><router-outlet /></div>',
  styles: `
    :host {
      display: flex;
      flex-direction: column;
      flex: 1;
      min-height: 0;
    }
    .shell-body {
      flex: 1;
      min-height: 0;
      display: flex;
      flex-direction: column;
      padding: 8px;
    }
  `,
})
class TestGardeningFindingsFiltersHost {}

const routes: Routes = [
  {
    path: 'gardening/findings',
    component: GardeningFindingsPage,
    children: [
      { path: '', component: GardeningFindingDetail },
      { path: ':findingId', component: GardeningFindingDetail },
    ],
  },
];

/** Fifty-plus distinct classes — the open vocabulary the Class dropdown exists for. */
const MANY_CLASSES = Array.from({ length: 55 }, (_, i) => ({
  ...FINDINGS[1],
  finding_id: `fnd_many_${i}`,
  class: `a-fairly-long-finding-class-name-number-${i}`,
}));

async function render(
  findings: readonly ReturnType<typeof gardenFindingView>[] = FINDINGS,
  stubbed: Parameters<typeof stubHubClient>[0] = {},
) {
  const stub = stubHubClient({
    'GET /api/me': () => OPERATOR_ME_RESPONSE,
    'GET /api/scopes': () => SCOPES,
    'GET /api/routines': () => ROUTINES,
    'GET /api/findings': () => ({ findings: [...findings], next_cursor: 'older' }),
    'GET /api/findings/classes': () => [...new Set(findings.map((f) => f.class))].sort(),
    'GET /api/garden-proposals': () => ({ proposals: [], next_cursor: null }),
    ...stubbed,
  });
  await TestBed.configureTestingModule({
    imports: [TestGardeningFindingsFiltersHost],
    providers: [
      provideZonelessChangeDetection(),
      provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
      provideRouter(routes),
    ],
  }).compileComponents();
  const fixture = TestBed.createComponent(TestGardeningFindingsFiltersHost);
  await TestBed.inject(Router).navigateByUrl('/gardening/findings');
  await settle(fixture, 12);
  return { fixture, stub };
}

describe('gardening findings filter row and row disambiguation shell sweep (web:shell-sweep, blizzard#486)', () => {
  it.each([1280, 390])('renders the Older control within the list at %ipx', async (width) => {
    const { fixture, stub } = await render();
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    try {
      await page.viewport(width, 800);
      await settle(fixture);
      const older = root.querySelector<HTMLElement>('[data-testid="gardening-findings-older"]')!;
      expect(older).not.toBeNull();
      expect(older.getBoundingClientRect().right).toBeLessThanOrEqual(width);
    } finally {
      root.remove();
      stub.restore();
      await page.viewport(1280, 800);
    }
  });

  it.each([390, 320])('renders all four filter dropdowns and a disambiguated row with no horizontal overflow at %ipx', async (width) => {
    const { fixture, stub } = await render();
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();

    try {
      await page.viewport(width, 800);
      await new Promise((resolve) => requestAnimationFrame(resolve));
      await settle(fixture);

      const filters = root.querySelector<HTMLElement>('.gf-filters')!;
      expect(filters).not.toBeNull();
      expect(
        filters.scrollWidth,
        `${width}px: .gf-filters overflows horizontally (${filters.scrollWidth} > ${filters.clientWidth})`,
      ).toBeLessThanOrEqual(filters.clientWidth);

      for (const testid of [
        'gardening-findings-routine-filter',
        'gardening-findings-scope-filter',
        'gardening-findings-class-filter',
        'gardening-findings-state-filter',
      ]) {
        expect(root.querySelector(`[data-testid="${testid}"]`), `${width}px: missing ${testid}`).not.toBeNull();
      }
      expect(root.querySelector('.gf-filter-label'), `${width}px: a filter label column is back`).toBeNull();

      const row = root.querySelector<HTMLElement>('[data-testid="gardening-finding-row-fnd_1"]')!;
      expect(row).not.toBeNull();
      expect(row.querySelector('.fl-routine')?.textContent?.trim()).toBe('nightly');
      expect(row.querySelector('.fl-scope')?.textContent?.trim()).toBe('blizzard');
      expect(
        row.scrollWidth,
        `${width}px: the disambiguated row overflows horizontally (${row.scrollWidth} > ${row.clientWidth})`,
      ).toBeLessThanOrEqual(row.clientWidth);

      // The long, unbroken class name must shrink-and-ellipsize on
      // `.fl-class`'s own line rather than wrap `.fl-ref` onto a second line — proven
      // by the two sharing the same `top`, not merely by the row's own overall
      // scrollWidth, which the wrap bug above didn't move.
      const cls = row.querySelector<HTMLElement>('.fl-class')!;
      const ref = row.querySelector<HTMLElement>('.fl-ref')!;
      const topDelta = Math.abs(ref.getBoundingClientRect().top - cls.getBoundingClientRect().top);
      expect(
        topDelta,
        `${width}px: .fl-class and .fl-ref no longer share the same line (top delta ${topDelta}px)`,
      ).toBeLessThan(6);
    } finally {
      root.remove();
      stub.restore();
      await page.viewport(1280, 800);
    }
  });

  it.each([390, 320])(
    'lays the filters out compactly, starts the list on the first screen, and bounds a 50+ class popup at %ipx',
    async (width) => {
      const { fixture, stub } = await render([...FINDINGS, ...MANY_CLASSES]);
      const root = fixture.nativeElement as HTMLElement;
      document.body.appendChild(root);
      await fixture.whenStable();

      try {
        await page.viewport(width, 800);
        await new Promise((resolve) => requestAnimationFrame(resolve));
        await settle(fixture);

        const filters = root.querySelector<HTMLElement>('.gf-filters')!;
        expect(filters.scrollWidth, `${width}px: .gf-filters overflows horizontally`).toBeLessThanOrEqual(
          filters.clientWidth,
        );
        const first = root.querySelector<HTMLElement>('[data-testid^="gardening-finding-row-"]')!;
        expect(first.getBoundingClientRect().top, `${width}px: the list starts below the first screen`).toBeLessThan(800);

        const classTrigger = root.querySelector<HTMLElement>('[data-testid="gardening-findings-class-filter"]')!;
        classTrigger.click();
        await fixture.whenStable();
        await new Promise((resolve) => requestAnimationFrame(resolve));

        const popup = document.body.querySelector<HTMLElement>('[role="listbox"]:not([aria-label="Findings"])')!;
        expect(popup).not.toBeNull();
        const box = popup.getBoundingClientRect();
        expect(box.left, `${width}px: the popup runs off the left edge`).toBeGreaterThanOrEqual(0);
        expect(box.right, `${width}px: the popup runs off the right edge`).toBeLessThanOrEqual(width);
        expect(popup.scrollHeight, `${width}px: the popup does not scroll vertically`).toBeGreaterThan(popup.clientHeight);
      } finally {
        document.body.querySelector<HTMLElement>('[role="listbox"]:not([aria-label="Findings"])')?.remove();
        root.remove();
        stub.restore();
        await page.viewport(1280, 800);
      }
    },
  );

  it.each([390, 320])(
    'renders a review-sourced row (no routine, severity and raising chunk shown) with no horizontal overflow at %ipx',
    async (width) => {
      const { fixture, stub } = await render();
      const root = fixture.nativeElement as HTMLElement;
      document.body.appendChild(root);
      await fixture.whenStable();

      try {
        await page.viewport(width, 800);
        await new Promise((resolve) => requestAnimationFrame(resolve));

        const row = root.querySelector<HTMLElement>('[data-testid="gardening-finding-row-fnd_3"]')!;
        expect(row).not.toBeNull();

        // No routine — a review-sourced finding carries none, and the row must show
        // that gracefully rather than a blank or broken chip.
        expect(row.querySelector('.fl-routine')).toBeNull();
        expect(row.querySelector('.fl-scope')?.textContent?.trim()).toBe('blizzard');

        // Source, severity, and the raising chunk render in the routine's own slot.
        expect(row.querySelector('.fl-source')?.textContent?.trim()).toBe('review');
        expect(row.querySelector('.fl-severity')?.textContent?.trim()).toBe('blocking');
        const raisedBy = row.querySelector<HTMLAnchorElement>('.fl-raised-by');
        expect(raisedBy?.textContent?.trim()).toBe('C-3YJ9');
        expect(raisedBy?.getAttribute('title')).toBe('ch_01KXKVVF1J3D6H6VYZ3XYN3YJ9');

        expect(
          row.scrollWidth,
          `${width}px: the review-sourced row overflows horizontally (${row.scrollWidth} > ${row.clientWidth})`,
        ).toBeLessThanOrEqual(row.clientWidth);
      } finally {
        root.remove();
        stub.restore();
        await page.viewport(1280, 800);
      }
    },
  );
});

/** Two projects each holding a `nightly` routine and a `docs` scope — same names, different records — and one finding
 * from each, so on All the filters and rows have project markers to draw. */
const PROJECTS = [
  projectView({ project_id: 'proj_a', slug: 'alpha', name: 'Alpha', color: 'amber' }),
  projectView({ project_id: 'proj_b', slug: 'beta', name: 'Beta', color: '#336699' }),
];
const owned = (id: 'proj_a' | 'proj_b') => ({
  project_id: id,
  project_slug: id === 'proj_a' ? 'alpha' : 'beta',
  project_name: id === 'proj_a' ? 'Alpha' : 'Beta',
});
const MARKED_ROUTINES = [
  gardenRoutineView({ routine_id: 'rtn_a', name: 'nightly', slug: 'nightly', ...owned('proj_a') }),
  gardenRoutineView({ routine_id: 'rtn_b', name: 'nightly', slug: 'nightly', ...owned('proj_b') }),
];
const MARKED_SCOPES = [
  gardenScopeView({ slug: 'docs', ...owned('proj_a') }),
  gardenScopeView({ slug: 'web', ...owned('proj_a') }),
  gardenScopeView({ slug: 'docs', ...owned('proj_b') }),
];
const MARKED_FINDINGS = [
  gardenFindingView({ finding_id: 'fnd_a', routine_name: 'nightly', scope_slug: 'docs', ...owned('proj_a') }),
  gardenFindingView({ finding_id: 'fnd_b', routine_name: 'nightly', scope_slug: 'docs', ...owned('proj_b') }),
];

describe('gardening findings project markers shell sweep (web:shell-sweep)', () => {
  it.each([1280, 390])(
    'marks each routine and scope option and the chosen trigger with its project, and narrows the other filter, at %ipx',
    async (width) => {
      const { fixture, stub } = await render(MARKED_FINDINGS, {
        'GET /api/projects': () => ({ projects: PROJECTS }),
        'GET /api/routines': () => MARKED_ROUTINES,
        'GET /api/scopes': () => MARKED_SCOPES,
        'GET /api/findings/{finding_id}': () => gardenFindingDetailView({ ...MARKED_FINDINGS[0] }),
      });
      const root = fixture.nativeElement as HTMLElement;
      document.body.appendChild(root);
      const swatchNames = (scope: ParentNode): (string | null)[] =>
        [...scope.querySelectorAll('fleet-kit-swatch [role="img"]')].map((img) => img.getAttribute('aria-label'));
      const optionNames = (): (string | null)[] =>
        [...document.body.querySelectorAll('.popup [role="option"]')].map((option) => option.textContent?.trim() ?? null);
      /** Retries `check` until the view it reads has caught up with the last gesture. */
      const eventually = (check: () => void) =>
        expect.poll(() => { fixture.detectChanges(); try { check(); return true; } catch (error) { return String(error); } }, { timeout: 5000 }).toBe(true);
      const trigger = (id: string) => root.querySelector<HTMLButtonElement>(`[data-testid="gardening-findings-${id}-filter"]`)!;

      try {
        await page.viewport(width, 800);
        await settle(fixture);

        // Each row names its project, and is tinted.
        for (const [id, project] of [['fnd_a', 'Alpha'], ['fnd_b', 'Beta']]) {
          const row = root.querySelector<HTMLElement>(`[data-testid="gardening-finding-row-${id}"]`)!;
          expect(swatchNames(row)).toEqual([project]);
          expect(row.classList.contains('tinted')).toBe(true);
        }

        // Every routine option shows its project's swatch.
        trigger('routine').click();
        await eventually(() => expect(optionNames()).toEqual(['All routines', 'nightly', 'nightly']));
        expect(swatchNames(document.body.querySelector('.popup')!)).toEqual(['Alpha', 'Beta']);
        document.body.querySelectorAll<HTMLElement>('.popup [role="option"]')[2].click();

        // The trigger of the chosen one shows its swatch, and is named for the project too.
        await eventually(() => expect(swatchNames(trigger('routine'))).toEqual(['Beta']));
        expect(trigger('routine').getAttribute('aria-label')).toContain('(Beta)');
        expect(trigger('routine').getBoundingClientRect().right).toBeLessThanOrEqual(width);

        // The scope filter now lists only that project's scopes.
        trigger('scope').click();
        await eventually(() => expect(optionNames()).toEqual(['All scopes', 'docs']));
        expect(swatchNames(document.body.querySelector('.popup')!)).toEqual(['Beta']);

        const filters = root.querySelector<HTMLElement>('.gf-filters')!;
        expect(filters.scrollWidth, `${width}px: .gf-filters overflows`).toBeLessThanOrEqual(filters.clientWidth);
      } finally {
        root.remove();
        stub.restore();
        await page.viewport(1280, 800);
      }
    },
  );

  it('draws no marker anywhere on a tenant with one project', async () => {
    const { fixture, stub } = await render(MARKED_FINDINGS.slice(0, 1), {
      'GET /api/projects': () => ({ projects: PROJECTS.slice(0, 1) }),
      'GET /api/routines': () => MARKED_ROUTINES.slice(0, 1),
      'GET /api/scopes': () => MARKED_SCOPES.slice(0, 2),
    });
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    const optionNames = (): (string | null)[] =>
      [...document.body.querySelectorAll('.popup [role="option"]')].map((option) => option.textContent?.trim() ?? null);
    const eventually = (check: () => void) =>
      expect.poll(() => { fixture.detectChanges(); try { check(); return true; } catch (error) { return String(error); } }, { timeout: 5000 }).toBe(true);
    const trigger = (id: string) => root.querySelector<HTMLButtonElement>(`[data-testid="gardening-findings-${id}-filter"]`)!;
    try {
      await settle(fixture);
      // The row and the filters have rendered, so the absence below is of a marker, not of the view.
      expect(root.querySelector('[data-testid="gardening-finding-row-fnd_a"]')).not.toBeNull();
      expect(root.querySelector('fleet-kit-swatch')).toBeNull();
      expect(root.querySelector('.tinted')).toBeNull();

      // Neither filter's options, nor the chosen routine's trigger, carry a swatch.
      trigger('routine').click();
      await eventually(() => expect(optionNames()).toEqual(['All routines', 'nightly']));
      expect(document.body.querySelector('.popup fleet-kit-swatch')).toBeNull();
      document.body.querySelectorAll<HTMLElement>('.popup [role="option"]')[1].click();
      await eventually(() => expect(trigger('routine').textContent).toContain('nightly'));
      expect(trigger('routine').querySelector('fleet-kit-swatch')).toBeNull();
      expect(trigger('routine').getAttribute('aria-label') ?? '').not.toContain('(Alpha)');
      trigger('scope').click();
      await eventually(() => expect(optionNames()).toEqual(['All scopes', 'docs', 'web']));
      expect(document.body.querySelector('.popup fleet-kit-swatch')).toBeNull();
    } finally {
      root.remove();
      stub.restore();
    }
  });
});

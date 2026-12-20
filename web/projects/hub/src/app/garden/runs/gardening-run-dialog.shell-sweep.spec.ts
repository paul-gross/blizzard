import { provideZonelessChangeDetection, signal } from '@angular/core';
import { form } from '@angular/forms/signals';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { commands, page, userEvent } from 'vitest/browser';

import { gardenRoutineBaseline } from '../core/run.builders';
import { gardenScope } from '../core/scope.builders';
import { EMPTY_RUN_DRAFT, type RunDraft } from '../core/run.domain';
import { runRules } from './run.form';
import { GardeningRunDialogView } from './gardening-run-dialog-view';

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
 * The gardening run dialog's own half of `web:shell-sweep` — the
 * three fields' real layout at the widths the dialog is reachable at (a phone-width
 * routines page and the desktop board), which `KitDialog`'s own sweep
 * (`kit-dialog.shell-sweep.spec.ts`) does not cover: the scope field's radio rows
 * genuinely stack, the mode field's delta baseline block genuinely stacks its
 * finding-set-id line above its per-repo landed-since lines, and the form's
 * Cancel/Run buttons genuinely sit side by side with neither overflowing the panel —
 * real CSS layout claims jsdom (this repo's default unit-test environment, whose
 * `getBoundingClientRect` never lays anything out) cannot make.
 *
 * Mounts `GardeningRunDialogView` directly with plain inputs — no query double,
 * matching how the container actually feeds it (`bzh:frontend-container-
 * presentational`) — and drives the scope field and mode radios through real pointer
 * events to reach the delta-baseline state.
 *
 * Excluded from the default `ng test hub` run the same way every other
 * `*.shell-sweep.spec.ts` is — run it via `npm run shell-sweep`
 * (`web/scripts/shell-sweep.js`).
 */
const SCOPES = [
  gardenScope({ slug: 'web', description: 'the frontend' }),
  gardenScope({ slug: 'blizzard', description: 'the hub itself' }),
];

const BASELINES = [
  gardenRoutineBaseline({
    scopeSlug: 'web',
    findingSetId: 'fins_02SWEEP0000000000000000000',
    recordedAt: '2026-02-01T00:00:00Z',
    repos: [
      { repo: 'blizzard', revision: 'abc123d', landedSince: 3 },
      { repo: 'blizzard-context', revision: 'def456a', landedSince: 1 },
    ],
  }),
];

/** The field tree the container hands the view, over `draft`. */
function runForm(draft: Partial<RunDraft> = {}) {
  return TestBed.runInInjectionContext(() =>
    form(signal<RunDraft>({ ...EMPTY_RUN_DRAFT, scope: 'web', ...draft }), runRules(() => new Set(['web']), () => new Set())),
  );
}

async function mount(width: number) {
  TestBed.resetTestingModule();
  await TestBed.configureTestingModule({
    imports: [GardeningRunDialogView],
    providers: [provideZonelessChangeDetection(), provideRouter([])],
  }).compileComponents();
  const fixture = TestBed.createComponent(GardeningRunDialogView);
  fixture.componentRef.setInput('routineName', 'gardening');
  fixture.componentRef.setInput('scopes', SCOPES);
  fixture.componentRef.setInput('sweptSlugs', new Set(['web']));
  fixture.componentRef.setInput('form', runForm());
  fixture.componentRef.setInput('baseline', BASELINES[0]);
  fixture.componentRef.setInput('state', 'ready');
  await fixture.whenStable();
  const root = fixture.nativeElement as HTMLElement;
  document.body.appendChild(root);
  await page.viewport(width, 800);
  await fixture.whenStable();
  return { fixture, root };
}

describe('GardeningRunDialogView shell sweep (web:shell-sweep)', () => {
  for (const width of [390, 1024]) {
    it(`stacks the scope field's options and the action row's buttons sit side by side at ${width}px`, async () => {
      const { root } = await mount(width);
      try {
        const options = root.querySelectorAll<HTMLElement>('[data-testid^="run-scope-option-"]');
        expect(options.length, 'fixture defect: expected two scope options').toBe(2);
        for (let i = 1; i < options.length; i += 1) {
          const prev = options[i - 1].getBoundingClientRect();
          const cur = options[i].getBoundingClientRect();
          expect(cur.top, `scope option ${i} did not land below option ${i - 1}`).toBeGreaterThanOrEqual(prev.bottom);
        }

        expect(root.querySelector('[data-testid="run-urgency"]')).not.toBeNull();
        const cancel = root.querySelector<HTMLElement>('[data-testid="run-dialog-cancel"]')!;
        const submit = root.querySelector<HTMLElement>('[data-testid="run-dialog-save"]')!;
        const cancelRect = cancel.getBoundingClientRect();
        const submitRect = submit.getBoundingClientRect();
        expect(
          Math.abs(cancelRect.top - submitRect.top),
          'Run and Cancel must sit on the same row, not stacked',
        ).toBeLessThan(2);
        expect(submitRect.left, 'Run must follow Cancel without overlapping it').toBeGreaterThanOrEqual(cancelRect.right);

        const panel = root.querySelector<HTMLElement>('[data-testid="gardening-run-dialog"]')!;
        const panelRect = panel.getBoundingClientRect();
        expect(submitRect.right, 'Run must not overflow the dialog panel').toBeLessThanOrEqual(panelRect.right + 1);
      } finally {
        root.remove();
      }
    });
  }

  it('stacks the delta baseline block’s finding-set-id line above its per-repo landed-since lines', async () => {
    const { root, fixture } = await mount(1024);
    try {
      await userEvent.click(root.querySelector('[data-testid="run-mode-delta"]')!);
      await fixture.whenStable();

      const baseline = root.querySelector<HTMLElement>('[data-testid="run-mode-baseline"]')!;
      const idLine = baseline.querySelector('p')!;
      const repoLines = baseline.querySelectorAll('li');
      expect(repoLines.length, 'fixture defect: expected two per-repo landed-since lines').toBe(2);

      const idRect = idLine.getBoundingClientRect();
      const firstRepoRect = repoLines[0].getBoundingClientRect();
      const secondRepoRect = repoLines[1].getBoundingClientRect();
      expect(firstRepoRect.top, 'the first repo line did not land below the finding-set-id line').toBeGreaterThanOrEqual(
        idRect.bottom,
      );
      expect(secondRepoRect.top, 'the second repo line did not land below the first').toBeGreaterThanOrEqual(
        firstRepoRect.bottom,
      );
    } finally {
      root.remove();
    }
  });

  for (const width of [390, 1024]) {
    it(`renders the baseline date as metadata while retaining body and revision roles at ${width}px`, async () => {
      await loadDesignTokens();
      const { root, fixture } = await mount(width);
      try {
        root.style.setProperty('--c-ref', 'rgb(23, 117, 211)');
        await userEvent.click(root.querySelector('[data-testid="run-mode-delta"]')!);
        await fixture.whenStable();
        const baseline = root.querySelector<HTMLElement>('[data-testid="run-mode-baseline"]')!;
        const meta = tokenColor('--c-meta');
        const body = tokenColor('--c-body');
        const probe = document.createElement('span');
        probe.style.color = 'var(--c-ref)';
        root.appendChild(probe);
        const ref = getComputedStyle(probe).color;
        probe.remove();
        expect(meta).not.toBe(body);
        expect(ref).not.toBe(meta);
        expect(ref).not.toBe(body);
        expect(getComputedStyle(baseline.querySelector<HTMLElement>('fleet-when')!).color).toBe(meta);
        expect(getComputedStyle(baseline.querySelector<HTMLElement>('p')!).color).toBe(body);
        expect(getComputedStyle(baseline.querySelector<HTMLElement>('[fleetKitRef]')!).color).toBe(ref);
      } finally {
        root.remove();
      }
    });

    it(`renders the previously-swept marker as a cyan kit label inside its option at ${width}px`, async () => {
      await loadDesignTokens();
      const { root } = await mount(width);
      try {
        const host = root.querySelector<HTMLElement>('[data-testid="run-scope-swept-badge"]')!;
        expect(host.tagName.toLowerCase()).toBe('fleet-kit-badge');
        const badge = host.querySelector<HTMLElement>('.badge')!;
        expect(badge.textContent?.trim()).toBe('previously swept');
        expect(getComputedStyle(badge).color).toBe(tokenColor('--cyan'));
        expect(getComputedStyle(badge).textTransform).toBe('uppercase');
        const option = host.closest<HTMLElement>('label')!;
        expect(option.textContent).toContain('web');
        expect(badge.getBoundingClientRect().right).toBeLessThanOrEqual(option.getBoundingClientRect().right + 1);
      } finally {
        root.remove();
      }
    });
  }
});

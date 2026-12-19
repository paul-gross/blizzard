import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { form } from '@angular/forms/signals';
import { provideRouter } from '@angular/router';
import { commands, page } from 'vitest/browser';

import { FleetScopePanel, type ScopePanelVm } from './scope-panel';
import { SCOPE_DESCRIPTION_RULES } from './scope.form';

/**
 * The gardening scope panel's layout (the tooled half of
 * `blizzard-context:/verification/blizzard.md`'s `web:shell-sweep` method) — a real, headless-Chromium proof that the
 * header reads the slug · its state with Edit and Retire on one row at a desktop width and keeps them all on screen at
 * a phone width; that the Description and Last swept facts and the "Tended by" links stay inside the panel with no
 * horizontal overflow; that the description's edit dialog, its text area and Save stay on screen; and that the loading, nothing-selected and no-tending-routine
 * states each render on their own at both widths.
 *
 * Excluded from the default `ng test hub` run (`angular.json`'s `test.exclude`) because it needs
 * `--browsers=ChromiumHeadless`, not jsdom — run it via `npm run shell-sweep` (`web/scripts/shell-sweep.js`).
 */
const VM: ScopePanelVm = {
  slug: 'blizzard',
  description: 'the blizzard monorepo — a long description that must wrap inside its own column rather than widen it',
  retired: false,
  renderedRetired: false,
  relatedRoutines: [
    { slug: 'nightly', name: 'nightly', isDefault: true },
    { slug: 'a-very-long-routine-name-that-should-wrap-rather-than-overflow-its-list', name: 'a-very-long-routine-name-that-should-wrap-rather-than-overflow-its-list', isDefault: false },
  ],
  swept: { at: '2026-03-05T00:00:00Z', notSwept: 'not in 28 days' },
};

/** Every root a sweep mounted, removed once it ends. */
const mounted: HTMLElement[] = [];

async function render(inputs: { vm: ScopePanelVm | null; state: 'loading' | 'empty' | 'ready' }) {
  await TestBed.configureTestingModule({
    imports: [FleetScopePanel],
    providers: [provideZonelessChangeDetection(), provideRouter([])],
  }).compileComponents();
  const fixture = TestBed.createComponent(FleetScopePanel);
  fixture.componentRef.setInput('state', inputs.state);
  fixture.componentRef.setInput('vm', inputs.vm);
  fixture.componentRef.setInput('hasProject', true);
  fixture.componentRef.setInput('relatedRoutinesState', inputs.vm?.relatedRoutines?.length ? 'ready' : 'empty');
  fixture.componentRef.setInput('sameSlugIn', ['Winter']);
  fixture.componentRef.setInput('canEdit', true);
  fixture.componentRef.setInput('canEditDescription', true);
  fixture.componentRef.setInput(
    'descriptionForm',
    TestBed.runInInjectionContext(() => form(signal({ description: inputs.vm?.description ?? '' }), SCOPE_DESCRIPTION_RULES)),
  );
  const root = fixture.nativeElement as HTMLElement;
  document.body.appendChild(root);
  mounted.push(root);
  await fixture.whenStable();
  return { fixture, root };
}

async function sweep(width: number, body: () => Promise<void>) {
  const pageErrors: string[] = [];
  const onError = (e: ErrorEvent) => pageErrors.push(e.message);
  const onRejection = (e: PromiseRejectionEvent) => pageErrors.push(String(e.reason));
  window.addEventListener('error', onError);
  window.addEventListener('unhandledrejection', onRejection);
  try {
    await page.viewport(width, 900);
    await body();
  } finally {
    mounted.splice(0).forEach((root) => root.remove());
    window.removeEventListener('error', onError);
    window.removeEventListener('unhandledrejection', onRejection);
  }
  expect(pageErrors, `page errors fired during the sweep: ${pageErrors.join('; ')}`).toEqual([]);
}

const frame = () => new Promise((resolve) => requestAnimationFrame(resolve));

function onScreen(el: Element | null, width: number, what: string) {
  expect(el, what).not.toBeNull();
  const rect = el!.getBoundingClientRect();
  expect(rect.width, `${what} has no width`).toBeGreaterThan(0);
  expect(rect.right, `${what} leaves the viewport at ${width}px`).toBeLessThanOrEqual(width);
}

describe('gardening scope panel layout shell sweep (web:shell-sweep)', () => {
  it.each([1280, 390, 320])('renders the sweep date as metadata and description as body at %ipx', async (width) => {
    const style = document.createElement('style');
    style.textContent = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
    document.head.appendChild(style);
    try {
      await sweep(width, async () => {
        const { root } = await render({ vm: VM, state: 'ready' });
        const probe = document.createElement('span');
        root.appendChild(probe);
        probe.style.color = 'var(--c-meta)';
        const meta = getComputedStyle(probe).color;
        probe.style.color = 'var(--c-body)';
        const body = getComputedStyle(probe).color;
        expect(meta).not.toBe(body);
        expect(getComputedStyle(root.querySelector<HTMLElement>('.sp-date')!).color).toBe(meta);
        expect(getComputedStyle(root.querySelector<HTMLElement>('.sp-description')!).color).toBe(body);
      });
    } finally {
      style.remove();
    }
  });
  it.each([1280, 390, 320])('lays out header, facts and tending routines with no horizontal overflow at %ipx', async (width) => {
    await sweep(width, async () => {
      const { fixture, root } = await render({ vm: VM, state: 'ready' });
      await frame();

      const panel = root.querySelector<HTMLElement>('[data-testid="gardening-scope-panel"]')!;
      const head = panel.querySelector<HTMLElement>('[data-testid="gardening-scope-panel-head"]')!;
      const slug = head.querySelector('h3')!;
      const state = head.querySelector('[data-testid="gardening-scope-panel-state"]')!;
      const edit = head.querySelector('[data-testid="gardening-scope-panel-edit"]');
      const retire = head.querySelector('[data-testid="gardening-scope-panel-retire"]');
      for (const [el, what] of [[slug, 'slug'], [state, 'state'], [edit, 'Edit'], [retire, 'Retire']] as const) {
        onScreen(el, width, what);
      }
      if (width >= 1280) {
        const top = slug.getBoundingClientRect().top;
        for (const el of [state, edit!, retire!]) {
          expect(Math.abs(el.getBoundingClientRect().top - top), 'the header is one row at a desktop width').toBeLessThan(12);
        }
        expect(edit!.getBoundingClientRect().left).toBeGreaterThan(state.getBoundingClientRect().right);
      }

      expect(root.querySelector('[data-testid="gardening-scope-panel-description"]')?.textContent).toContain('monorepo');
      expect(root.querySelector('[data-testid="gardening-scope-panel-last-swept"] fleet-when')).not.toBeNull();
      expect(root.querySelector('[data-testid="gardening-scope-panel-routines"] h4')?.textContent).toContain('Tended by');
      onScreen(root.querySelector('[data-testid="gardening-scope-panel-routine-nightly"]'), width, 'tending routine link');
      expect(root.querySelector('[data-testid="gardening-scope-panel-same-slug"]')).not.toBeNull();
      expect(panel.scrollWidth, `panel overflows at ${width}px`).toBeLessThanOrEqual(panel.clientWidth);

      expect(head.querySelector('.line')?.textContent?.replace(/\u2060/g, ''), 'a middle dot joins the slug and its state').toBe(
        `${VM.slug}· enabled`,
      );

      (edit as HTMLButtonElement).click();
      fixture.componentRef.setInput('editing', true);
      await fixture.whenStable();
      await frame();
      const dialog = root.querySelector<HTMLElement>('[data-testid="gardening-scope-edit-dialog"]')!;
      onScreen(dialog, width, 'edit dialog');
      expect(dialog.getBoundingClientRect().left, `edit dialog leaves the viewport at ${width}px`).toBeGreaterThanOrEqual(0);
      onScreen(dialog.querySelector('textarea'), width, 'description text area');
      onScreen(dialog.querySelector('[data-testid="gardening-scope-panel-description-save"]'), width, 'Save');
      expect(dialog.scrollWidth, `edit dialog overflows at ${width}px`).toBeLessThanOrEqual(dialog.clientWidth);
    });
  });

  it.each([1280, 390])('renders the loading and nothing-selected states on their own at %ipx', async (width) => {
    await sweep(width, async () => {
      const { fixture, root } = await render({ vm: null, state: 'loading' });
      await frame();
      expect(root.querySelector('[data-testid="gardening-scope-panel"]')).toBeNull();
      expect(root.querySelector('[data-testid="gardening-scope-panel-empty"]')).toBeNull();
      expect(root.querySelector('fleet-kit-async-state')?.textContent?.trim()).not.toBe('');

      fixture.componentRef.setInput('state', 'empty');
      await fixture.whenStable();
      await frame();
      onScreen(root.querySelector('[data-testid="gardening-scope-panel-empty"]'), width, 'nothing-selected state');
    });
  });

  it.each([1280, 390])('says no routine tends the scope, and that the window holds no sweep, at %ipx', async (width) => {
    await sweep(width, async () => {
      const { root } = await render({
        vm: { ...VM, relatedRoutines: [], swept: { at: null, notSwept: 'not in 28 days' } },
        state: 'ready',
      });
      await frame();
      onScreen(root.querySelector('[data-testid="gardening-scope-panel-routines-none"]'), width, 'no tending routine');
      expect(root.querySelector('[data-testid="gardening-scope-panel-last-swept"]')?.textContent).toContain(
        'not in 28 days',
      );
    });
  });
});

describe('related routines async layout', () => {
  it.each([1280, 390, 320])('renders each read state without overflow at %ipx', async (width) => {
    await sweep(width, async () => {
      const { fixture, root } = await render({ vm: VM, state: 'ready' });
      for (const [state, routines, text] of [
        ['loading', null, 'Loading related routines'],
        ['error', null, 'Related routines unavailable'],
        ['empty', [], 'No routine tends this scope'],
        ['ready', VM.relatedRoutines, 'nightly'],
      ] as const) {
        fixture.componentRef.setInput('relatedRoutinesState', state);
        fixture.componentRef.setInput('vm', { ...VM, relatedRoutines: routines });
        await fixture.whenStable();
        await frame();
        const section = root.querySelector<HTMLElement>('[data-testid="gardening-scope-panel-routines"]')!;
        expect(section.textContent).toContain(text);
        expect(section.scrollWidth).toBeLessThanOrEqual(section.clientWidth);
        onScreen(section, width, `${state} related routines`);
      }
    });
  });
});

describe('gardening scope panel project marker shell sweep (web:shell-sweep)', () => {
  it.each([1280, 390, 320])('leads the header with the project swatch at %ipx', async (width) => {
    await sweep(width, async () => {
      const { fixture, root } = await render({ vm: VM, state: 'ready' });
      fixture.componentRef.setInput('projectMarker', { color: '#336699', name: 'Platform engineering' });
      await fixture.whenStable();
      await frame();

      const head = root.querySelector<HTMLElement>('[data-testid="gardening-scope-panel-head"]')!;
      const swatch = head.querySelector<HTMLElement>('[data-testid="gardening-project-swatch"] [role="img"]')!;
      onScreen(swatch, width, 'project swatch');
      expect(swatch.getBoundingClientRect().right, 'the swatch leads the slug').toBeLessThanOrEqual(
        head.querySelector('h3')!.getBoundingClientRect().left,
      );
      expect(swatch.getAttribute('aria-label')).toBe('Platform engineering');
      expect(swatch.getAttribute('title')).toBe('Platform engineering');
      expect(head.scrollWidth, `the header overflows at ${width}px`).toBeLessThanOrEqual(head.clientWidth);

      fixture.componentRef.setInput('projectMarker', null);
      await fixture.whenStable();
      expect(root.querySelector('fleet-kit-swatch')).toBeNull();
    });
  });
});

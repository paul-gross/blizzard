import { provideZonelessChangeDetection, type Signal, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { ActivatedRoute, convertToParamMap, type ParamMap } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import {
  gardenRoutineView,
  gardenScopeView,
  OPERATOR_ME_RESPONSE,
  type RequestClientStub,
  settle,
  stubError,
  stubHubClient,
} from 'fleet/testing';
import { BehaviorSubject } from 'rxjs';
import { vi } from 'vitest';

import { GardeningScopeDetail } from './gardening-scope-detail';
import { HUB_PROJECT_FILTER } from '../../core/project-filter';

/** A read-only identity — every permission `OPERATOR_ME_RESPONSE` carries except
 * `routine:edit` — the default for tests unconcerned with the scope panel's gated
 * description-editor/retire/enable controls. */
const VIEWER_ME_RESPONSE: typeof OPERATOR_ME_RESPONSE = {
  ...OPERATOR_ME_RESPONSE,
  permissions: OPERATOR_ME_RESPONSE.permissions.filter((p) => p !== 'routine:edit'),
};

const SCOPE = gardenScopeView({
  slug: 'blizzard',
  description: 'the blizzard monorepo',
  project_id: 'proj_acme',
  project_slug: 'acme',
  project_name: 'Acme',
});

/** The hub routes a render serves, any of them overridable. */
type HubRoutes = Parameters<typeof stubHubClient>[0];

const ROUTINE = gardenRoutineView({
  routine_id: 'rtn_1',
  name: 'nightly',
  slug: 'nightly',
  graph_name: 'garden-routine',
  default_scope_slug: 'blizzard',
  default_model: ['claude-sonnet-5'],
  default_effort: 'medium',
  created_at: '2026-01-01T00:00:00Z',
});

/**
 * Exercises the `/gardening/scopes` detail child — the selected scope's
 * description, lifecycle, and related-routines readout. The list
 * beside it and the selection's own route wiring are `gardening-scopes-page.spec.ts`'s;
 * everything routine-shaped is `gardening-routines-page.spec.ts`'s. This pane still
 * reads the routines list (`relatedRoutines` resolves each related id to a name and
 * its default-ness off it), so every fixture below still stubs `/api/routines`.
 */
describe('GardeningScopeDetail', () => {
  let stub: RequestClientStub;
  let paramMap$: BehaviorSubject<ParamMap>;

  afterEach(() => stub?.restore());

  async function render(
    opts: {
      scopes?: ReturnType<typeof gardenScopeView>[];
      routines?: ReturnType<typeof gardenRoutineView>[];
      me?: typeof OPERATOR_ME_RESPONSE;
      routeOverride?: HubRoutes;
      params?: Record<string, string>;
      project?: Signal<string | null>;
    } = {},
  ) {
    const scopes = opts.scopes ?? [SCOPE];
    const routines = opts.routines ?? [ROUTINE];
    const me = opts.me ?? VIEWER_ME_RESPONSE;
    stub = stubHubClient({
      'GET /api/projects/{project}/scopes': () => scopes,
      'GET /api/projects/{project}/routines': () => routines,
      'GET /api/projects/{project}/scopes/{slug}/routines': (_request, { slug }) =>
        slug === 'blizzard' ? [ROUTINE.routine_id] : [],
      'GET /api/projects/{project}/runs': () => [],
      'GET /api/me': () => me,
      'PATCH /api/projects/{project}/scopes/{slug}': (_request, { slug }) => scopes.find((s) => s.slug === slug) ?? SCOPE,
      'POST /api/projects/{project}/scopes/{slug}/retire': () => ({ ...SCOPE, retired: true }),
      'POST /api/projects/{project}/scopes/{slug}/enable': () => SCOPE,
      ...opts.routeOverride,
    });
    paramMap$ = new BehaviorSubject(convertToParamMap(opts.params ?? {}));
    await TestBed.configureTestingModule({
      imports: [GardeningScopeDetail],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        { provide: ActivatedRoute, useValue: { paramMap: paramMap$ } },
        { provide: HUB_PROJECT_FILTER, useValue: opts.project ?? signal('acme').asReadonly() },
      ],
    }).compileComponents();
    const fixture = TestBed.createComponent(GardeningScopeDetail);
    await settle(fixture, 12);
    return fixture;
  }

  it('shows its own empty state on the bare child route, selecting nothing', async () => {
    const fixture = await render();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="gardening-scope-panel-empty"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="gardening-scope-panel"]')).toBeNull();
  });

  it('a scopeSlug param naming an unknown scope resolves to the empty state, not a stale panel', async () => {
    const fixture = await render({ params: { scopeSlug: 'ghost' } });
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="gardening-scope-panel-empty"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="gardening-scope-panel"]')).toBeNull();
  });

  it('shows the selected scope description as plain text, without an editor, for a read-only identity', async () => {
    const fixture = await render({ params: { scopeSlug: 'blizzard' } });
    const el = fixture.nativeElement as HTMLElement;

    const panel = el.querySelector('[data-testid="gardening-scope-panel"]');
    expect(panel?.textContent).toContain('blizzard');
    expect(panel?.textContent).toContain('the blizzard monorepo');
    expect(el.querySelector('[data-testid="gardening-scope-panel-description-input"]')).toBeNull();
    expect(el.querySelector('[data-testid="gardening-scope-panel-retire"]')).toBeNull();
  });

  it('lists the routines related to the selected scope, marking the one that defaults here', async () => {
    const fixture = await render({ params: { scopeSlug: 'blizzard' } });
    const el = fixture.nativeElement as HTMLElement;

    const section = el.querySelector('[data-testid="gardening-scope-panel-routines"]');
    expect(section?.textContent).toContain('nightly');
    expect(section?.querySelector('[data-testid="gardening-scope-panel-routine-default"]')).toBeTruthy();
  });

  it('says so when no routine is related to the selected scope', async () => {
    const fixture = await render({
      params: { scopeSlug: 'blizzard' },
      routeOverride: { 'GET /api/projects/{project}/scopes/{slug}/routines': () => [] },
    });
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="gardening-scope-panel-routines"]')?.textContent).toContain(
      'No routine tends this scope.',
    );
  });

  it('shows loading while the routines list is pending', async () => {
    const fixture = await render({
      params: { scopeSlug: 'blizzard' },
      routeOverride: { 'GET /api/projects/{project}/routines': () => new Promise<never>(() => undefined) },
    });
    const section = (fixture.nativeElement as HTMLElement).querySelector('[data-testid="gardening-scope-panel-routines"]');
    expect(section?.textContent).toContain('Loading related routines');
    expect(section?.textContent).not.toContain('No routine tends this scope.');
  });

  it.each([
    'GET /api/projects/{project}/scopes/{slug}/routines',
    'GET /api/projects/{project}/routines',
  ] as const)('shows an error when %s fails', async (route) => {
    const fixture = await render({
      params: { scopeSlug: 'blizzard' },
      routeOverride: { [route]: () => stubError(500, { detail: 'unavailable' }) },
    });
    const section = (fixture.nativeElement as HTMLElement).querySelector('[data-testid="gardening-scope-panel-routines"]');
    expect(section?.textContent).toContain('Related routines unavailable.');
    expect(section?.textContent).not.toContain('No routine tends this scope.');
  });

  it('shows the description editor and lifecycle control for an identity with routine:edit', async () => {
    const fixture = await render({ me: OPERATOR_ME_RESPONSE, params: { scopeSlug: 'blizzard' } });
    const el = fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-edit"]')!.click();
    await fixture.whenStable();
    expect(el.querySelector('[data-testid="gardening-scope-panel-description-input"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="gardening-scope-panel-retire"]')).toBeTruthy();
  });

  it('shows the scope controls with routine:edit alone', async () => {
    const fixture = await render({ me: { ...OPERATOR_ME_RESPONSE, permissions: ['fleet:view', 'routine:edit'] }, params: { scopeSlug: 'blizzard' } });
    expect((fixture.nativeElement as HTMLElement).querySelector('[data-testid="gardening-scope-panel-retire"]')).toBeTruthy();
  });

  it('withholds the scope controls with graph:edit but without routine:edit', async () => {
    const fixture = await render({ me: { ...OPERATOR_ME_RESPONSE, permissions: ['fleet:view', 'graph:edit'] }, params: { scopeSlug: 'blizzard' } });
    expect((fixture.nativeElement as HTMLElement).querySelector('[data-testid="gardening-scope-panel-retire"]')).toBeNull();
  });

  it('submits an edited description through PATCH /api/projects/{project}/scopes/{slug}', async () => {
    const fixture = await render({ me: OPERATOR_ME_RESPONSE, params: { scopeSlug: 'blizzard' } });
    const el = fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-edit"]')!.click();
    await fixture.whenStable();
    const input = el.querySelector<HTMLInputElement>('[data-testid="gardening-scope-panel-description-input"]')!;
    input.value = 'updated description';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-description-save"]')?.click();
    await settle(fixture);

    const calls = stub.forRoute('/api/projects/acme/scopes/blizzard', 'PATCH');
    expect(calls).toHaveLength(1);
    expect(calls[0].body).toEqual({ description: 'updated description' });
  });

  it("writes inside the scope's own project, never the lensed one", async () => {
    const WINTER = { ...SCOPE, project_id: 'proj_winter', project_slug: 'winter', project_name: 'Winter' };
    const fixture = await render({
      me: OPERATOR_ME_RESPONSE,
      params: { scopeSlug: 'blizzard' },
      scopes: [WINTER],
      routeOverride: {
        'PATCH /api/projects/{project}/scopes/{slug}': () => WINTER,
        'POST /api/projects/{project}/scopes/{slug}/retire': () => ({ ...WINTER, retired: true }),
      },
    });
    const el = fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-edit"]')!.click();
    await fixture.whenStable();
    el.querySelector<HTMLInputElement>('[data-testid="gardening-scope-panel-description-input"]')!.value = 'updated';
    el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-description-save"]')!.click();
    await settle(fixture);

    expect(stub.forRoute('/api/projects/winter/scopes/blizzard', 'PATCH')).toHaveLength(1);
    expect(stub.forRoute('/api/projects/acme/scopes/blizzard', 'PATCH')).toHaveLength(0);
    expect(stub.forRoute('/api/projects/winter/scopes/blizzard/routines', 'GET')).toHaveLength(1);
  });

  it('calls out the other projects holding the selected scope’s slug', async () => {
    const fixture = await render({
      params: { scopeSlug: 'blizzard' },
      routeOverride: {
        'GET /api/scopes': () => [
          SCOPE,
          { ...SCOPE, project_id: 'proj_winter', project_slug: 'winter', project_name: 'Winter' },
        ],
      },
    });
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="gardening-scope-panel-same-slug"]')?.textContent).toContain('Winter');
  });

  it('retires a scope through POST /api/projects/{project}/scopes/{slug}/retire once confirmed', async () => {
    const fixture = await render({ me: OPERATOR_ME_RESPONSE, params: { scopeSlug: 'blizzard' } });
    const el = fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-retire"]')?.click();
    await fixture.whenStable();
    el.querySelector<HTMLButtonElement>('[data-testid="confirm-dialog-confirm"]')?.click();
    await settle(fixture);

    expect(stub.forRoute('/api/projects/acme/scopes/blizzard/retire', 'POST')).toHaveLength(1);
  });

  it.each([
    { verb: 'retire', retired: false },
    { verb: 'enable', retired: true },
  ])('sends $verb against the revision captured when the confirmation opened, not the one read at confirm', async ({ verb, retired }) => {
    let revision = 1;
    const fixture = await render({
      me: OPERATOR_ME_RESPONSE,
      params: { scopeSlug: 'blizzard' },
      routeOverride: { 'GET /api/projects/{project}/scopes': () => [{ ...SCOPE, retired, revision }] },
    });
    const el = fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLButtonElement>(`[data-testid="gardening-scope-panel-${verb}"]`)!.click();
    await fixture.whenStable();
    revision = 2;
    await TestBed.inject(QueryClient).invalidateQueries({ queryKey: ['hub', 'scopes'] });
    await settle(fixture);
    el.querySelector<HTMLButtonElement>('[data-testid="confirm-dialog-confirm"]')!.click();
    await settle(fixture);

    expect(stub.forRoute(`/api/projects/acme/scopes/blizzard/${verb}`, 'POST')[0].headers['if-match']).toBe('1');
  });

  it('sends nothing when another project’s same-slug scope is selected under an open confirmation', async () => {
    const project = signal('acme');
    const fixture = await render({
      me: OPERATOR_ME_RESPONSE,
      params: { scopeSlug: 'blizzard' },
      project,
      routeOverride: {
        'GET /api/projects/{project}/scopes': (_request, { project: slug }) => [{ ...SCOPE, project_id: `proj_${slug}`, project_slug: slug }],
      },
    });
    const el = fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-retire"]')!.click();
    await fixture.whenStable();
    project.set('winter');
    await settle(fixture);
    el.querySelector<HTMLButtonElement>('[data-testid="confirm-dialog-confirm"]')!.click();
    await settle(fixture);

    expect(stub.forRoute('/api/projects/winter/scopes/blizzard/retire', 'POST')).toHaveLength(0);
    expect(stub.forRoute('/api/projects/acme/scopes/blizzard/retire', 'POST')).toHaveLength(0);
  });

  describe('pending scoped to the selected scope', () => {
    const OTHER_SCOPE = { ...SCOPE, slug: 'other', description: 'another scope' };

    async function renderTwo() {
      const fixture = await render({
        me: OPERATOR_ME_RESPONSE,
        scopes: [SCOPE, OTHER_SCOPE],
        params: { scopeSlug: 'blizzard' },
      });
      vi.spyOn(TestBed.inject(QueryClient), 'invalidateQueries').mockReturnValue(new Promise<void>(() => undefined));
      return fixture;
    }

    async function tick(fixture: Awaited<ReturnType<typeof render>>): Promise<void> {
      for (let i = 0; i < 4; i += 1) {
        await new Promise((resolve) => setTimeout(resolve, 0));
        fixture.detectChanges();
      }
    }

    async function select(fixture: Awaited<ReturnType<typeof render>>, slug: string): Promise<void> {
      paramMap$.next(convertToParamMap({ scopeSlug: slug }));
      await tick(fixture);
    }

    it('leaves another scope’s Retire enabled while one scope’s Retire is pending, and re-disables on re-select', async () => {
      const fixture = await renderTwo();
      const el = fixture.nativeElement as HTMLElement;
      const retire = () => el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-retire"]');

      retire()?.click();
      await fixture.whenStable();
      el.querySelector<HTMLButtonElement>('[data-testid="confirm-dialog-confirm"]')?.click();
      await tick(fixture);
      expect(retire()?.disabled).toBe(true);

      await select(fixture, 'other');
      expect(retire()?.disabled).toBe(false);

      await select(fixture, 'blizzard');
      expect(retire()?.disabled).toBe(true);
    });

    it('leaves a same-slug scope of another project its own editor while one project’s edit is pending', async () => {
      const project = signal('acme');
      const fixture = await render({
        me: OPERATOR_ME_RESPONSE,
        params: { scopeSlug: 'blizzard' },
        project,
        routeOverride: {
          'GET /api/projects/{project}/scopes': (_request, { project: slug }) => [{ ...SCOPE, project_id: `proj_${slug}`, project_slug: slug }],
        },
      });
      vi.spyOn(TestBed.inject(QueryClient), 'invalidateQueries').mockReturnValue(new Promise<void>(() => undefined));
      const el = fixture.nativeElement as HTMLElement;
      const button = (testid: string) => el.querySelector<HTMLButtonElement>(`[data-testid="gardening-scope-panel-${testid}"]`);

      button('edit')!.click();
      await fixture.whenStable();
      button('description-save')!.click();
      await tick(fixture);
      expect(button('description-cancel')?.disabled).toBe(true);

      project.set('other');
      await tick(fixture);
      await tick(fixture);
      button('edit')!.click();
      await tick(fixture);

      expect(button('description-cancel')?.disabled).toBe(false);
    });

    it('leaves another scope’s description Save enabled while one scope’s edit is pending, and re-disables on re-select', async () => {
      const fixture = await renderTwo();
      const el = fixture.nativeElement as HTMLElement;
      const submit = () =>
        el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-description-save"]');

      el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-edit"]')!.click();
      await fixture.whenStable();
      el.querySelector<HTMLInputElement>('[data-testid="gardening-scope-panel-description-input"]')!.value = 'changed';
      submit()?.click();
      await tick(fixture);
      expect(submit()?.disabled).toBe(true);

      const openEditor = async () => {
        el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-edit"]')!.click();
        await tick(fixture);
      };
      await select(fixture, 'other');
      await openEditor();
      expect(submit()?.disabled).toBe(false);
      const cancel = () => el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-description-cancel"]');
      expect(cancel()?.disabled).toBe(false);

      await select(fixture, 'blizzard');
      await openEditor();
      expect(submit()?.disabled).toBe(true);
    });

    it('leaves the edit opened on the next scope open when the previous scope\'s save lands late', async () => {
      let release!: () => void;
      const held = new Promise<void>((resolve) => (release = resolve));
      const fixture = await render({
        me: OPERATOR_ME_RESPONSE,
        scopes: [SCOPE, OTHER_SCOPE],
        params: { scopeSlug: 'blizzard' },
        routeOverride: {
          'PATCH /api/projects/{project}/scopes/{slug}': async () => {
            await held;
            return SCOPE;
          },
        },
      });
      const el = fixture.nativeElement as HTMLElement;
      const button = (testid: string) => el.querySelector<HTMLButtonElement>(`[data-testid="gardening-scope-panel-${testid}"]`);

      button('edit')!.click();
      await fixture.whenStable();
      button('description-save')!.click();
      await tick(fixture);
      await select(fixture, 'other');
      button('edit')!.click();
      await tick(fixture);

      release();
      await settle(fixture);
      expect(el.querySelector('[data-testid="gardening-scope-panel-description-input"]')).not.toBeNull();
    });

    /** Two scopes whose `blizzard` PATCH is held until released, then accepted or refused. */
    async function renderHeld(answer: 'accepted' | 'refused') {
      let release!: () => void;
      const held = new Promise<void>((resolve) => (release = resolve));
      const fixture = await render({
        me: OPERATOR_ME_RESPONSE,
        scopes: [SCOPE, OTHER_SCOPE],
        params: { scopeSlug: 'blizzard' },
        routeOverride: {
          'PATCH /api/projects/{project}/scopes/{slug}': async (_request, { slug }) => {
            if (slug !== 'blizzard') return OTHER_SCOPE;
            await held;
            return answer === 'accepted' ? SCOPE : stubError(404, { detail: 'unknown scope blizzard' });
          },
        },
      });
      const el = fixture.nativeElement as HTMLElement;
      const part = <T extends HTMLElement = HTMLButtonElement>(testid: string) =>
        el.querySelector<T>(`[data-testid="gardening-scope-panel-${testid}"]`);
      const edit = async () => {
        part('edit')!.click();
        await tick(fixture);
      };
      const save = async (text: string) => {
        const input = part<HTMLTextAreaElement>('description-input')!;
        input.value = text;
        input.dispatchEvent(new Event('input', { bubbles: true }));
        part('description-save')!.click();
        await tick(fixture);
      };
      return { fixture, release, part, edit, save };
    }

    it('saves another scope’s description while one scope’s save is in flight', async () => {
      const { fixture, release, edit, save } = await renderHeld('accepted');
      await edit();
      await save('first');

      await select(fixture, 'other');
      await edit();
      await save('second');

      const calls = stub.forRoute('/api/projects/acme/scopes/other', 'PATCH');
      expect(calls).toHaveLength(1);
      expect(calls[0].body).toEqual({ description: 'second' });
      release();
      await settle(fixture);
    });

    it('reopens a saving scope on the save in flight, and shows its refusal', async () => {
      const { fixture, release, part, edit, save } = await renderHeld('refused');
      await edit();
      await save('being saved');

      await select(fixture, 'other');
      expect(part('description-input')).toBeNull();
      await select(fixture, 'blizzard');
      await edit();

      expect(part<HTMLTextAreaElement>('description-input')!.value).toBe('being saved');
      expect(part('description-cancel')!.disabled).toBe(true);

      release();
      await settle(fixture);

      expect(part('description-line')?.textContent).toContain('unknown scope blizzard');
      expect(part<HTMLTextAreaElement>('description-input')!.value).toBe('being saved');
    });
  });

  it('renders the retired override while Retire is pending, reverting to the real state on rejection', async () => {
    const fixture = await render({
      me: OPERATOR_ME_RESPONSE,
      params: { scopeSlug: 'blizzard' },
      routeOverride: { 'POST /api/projects/{project}/scopes/{slug}/retire': () => stubError(404, { detail: 'unknown scope blizzard' }) },
    });
    const el = fixture.nativeElement as HTMLElement;
    const queryClient = TestBed.inject(QueryClient);
    let resolveInvalidate!: () => void;
    vi.spyOn(queryClient, 'invalidateQueries').mockReturnValue(
      new Promise<void>((resolve) => (resolveInvalidate = resolve)),
    );

    el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-retire"]')?.click();
    await fixture.whenStable();
    el.querySelector<HTMLButtonElement>('[data-testid="confirm-dialog-confirm"]')?.click();
    // Held open by the `invalidateQueries` spy above — a bare macrotask tick + a
    // manual `detectChanges()` stands in for `settle()`, `chunk-detail.spec.ts`'s
    // own idiom for the same reason (`settle()`'s `whenStable()` would hang on it).
    await new Promise((resolve) => setTimeout(resolve, 0));
    fixture.detectChanges();

    expect(el.querySelector('[data-testid="gardening-scope-panel-state"]')?.textContent?.trim()).toBe('retired');
    // The control choice stays keyed off the real, unoverridden `retired` — the
    // scope is still enabled until the mutation settles, so Retire (not Re-enable)
    // is what the next click must fire, never the badge's predicted value.
    expect(el.querySelector('[data-testid="gardening-scope-panel-retire"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="gardening-scope-panel-enable"]')).toBeNull();

    resolveInvalidate();
    await settle(fixture);

    expect(el.querySelector('[data-testid="gardening-scope-panel-state"]')?.textContent?.trim()).toBe('enabled');
    expect(el.querySelector('[data-testid="gardening-scope-panel-error"]')?.textContent).toContain(
      'unknown scope blizzard',
    );
  });

  it('renders the enabled override while Enable is pending, reverting to the real state on rejection', async () => {
    const fixture = await render({
      scopes: [{ ...SCOPE, retired: true }],
      me: OPERATOR_ME_RESPONSE,
      params: { scopeSlug: 'blizzard' },
      routeOverride: { 'POST /api/projects/{project}/scopes/{slug}/enable': () => stubError(404, { detail: 'unknown scope blizzard' }) },
    });
    const el = fixture.nativeElement as HTMLElement;
    const queryClient = TestBed.inject(QueryClient);
    let resolveInvalidate!: () => void;
    vi.spyOn(queryClient, 'invalidateQueries').mockReturnValue(
      new Promise<void>((resolve) => (resolveInvalidate = resolve)),
    );

    el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-enable"]')?.click();
    await fixture.whenStable();
    el.querySelector<HTMLButtonElement>('[data-testid="confirm-dialog-confirm"]')?.click();
    await new Promise((resolve) => setTimeout(resolve, 0));
    fixture.detectChanges();

    expect(el.querySelector('[data-testid="gardening-scope-panel-state"]')?.textContent?.trim()).toBe('enabled');
    // The control choice stays keyed off the real, unoverridden `retired` — the
    // scope is still retired until the mutation settles, so Re-enable (not Retire)
    // is what the next click must fire, never the badge's predicted value.
    expect(el.querySelector('[data-testid="gardening-scope-panel-enable"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="gardening-scope-panel-retire"]')).toBeNull();

    resolveInvalidate();
    await settle(fixture);

    expect(el.querySelector('[data-testid="gardening-scope-panel-state"]')?.textContent?.trim()).toBe('retired');
    expect(el.querySelector('[data-testid="gardening-scope-panel-error"]')?.textContent).toContain(
      'unknown scope blizzard',
    );
  });

  describe('description edit baseline', () => {
    /** A served `blizzard` scope whose revision and description the test moves, then re-reads. */
    async function renderMoving(patch: NonNullable<HubRoutes['PATCH /api/projects/{project}/scopes/{slug}']> = () => SCOPE) {
      const served = { revision: 1 as number | null, description: SCOPE.description };
      const fixture = await render({
        me: OPERATOR_ME_RESPONSE,
        params: { scopeSlug: 'blizzard' },
        routeOverride: {
          'GET /api/projects/{project}/scopes': () => [{ ...SCOPE, ...served }],
          'PATCH /api/projects/{project}/scopes/{slug}': patch,
        },
      });
      const el = fixture.nativeElement as HTMLElement;
      const part = <T extends HTMLElement = HTMLButtonElement>(testid: string) =>
        el.querySelector<T>(`[data-testid="gardening-scope-panel-${testid}"]`);
      const click = async (testid: string) => {
        part(testid)!.click();
        await settle(fixture);
      };
      const type = async (text: string) => {
        const input = part<HTMLTextAreaElement>('description-input')!;
        input.value = text;
        input.dispatchEvent(new Event('input', { bubbles: true }));
        await settle(fixture);
      };
      const moveUnderneath = async () => {
        served.revision = 2;
        served.description = 'someone else’s words';
        await TestBed.inject(QueryClient).invalidateQueries({ queryKey: ['hub', 'scopes'] });
        await settle(fixture);
      };
      const sent = () => stub.forRoute('/api/projects/acme/scopes/blizzard', 'PATCH');
      return { fixture, served, part, click, type, moveUnderneath, sent };
    }

    it('saves against the revision read when the dialog opened, not one a refetch brought', async () => {
      const { part, click, type, moveUnderneath, sent } = await renderMoving();
      await click('edit');
      await type('mine');
      await moveUnderneath();

      expect(part<HTMLTextAreaElement>('description-input')!.value).toBe('mine');
      await click('description-save');

      expect(sent()[0].headers['if-match']).toBe('1');
    });

    it('keeps the dialog, the typed text and the baseline on a conflict, then reads afresh on reopen', async () => {
      const { part, click, type, moveUnderneath, sent } = await renderMoving(() =>
        stubError(409, { detail: 'the scope changed since revision 1' }),
      );
      await click('edit');
      await type('mine');
      await moveUnderneath();
      await click('description-save');

      expect(part('description-line')?.textContent).toContain('changed since revision 1');
      expect(part<HTMLTextAreaElement>('description-input')!.value).toBe('mine');
      await click('description-save');
      expect(sent().map((call) => call.headers['if-match'])).toEqual(['1', '1']);

      await click('description-cancel');
      await click('edit');
      expect(part<HTMLTextAreaElement>('description-input')!.value).toBe('someone else’s words');
      await click('description-save');
      expect(sent()[2].headers['if-match']).toBe('2');
    });

    it('reopens a save in flight on the baseline it was opened with, not a newer read', async () => {
      let release!: () => void;
      const held = new Promise<void>((resolve) => (release = resolve));
      const { fixture, served, part, sent } = await renderMoving(async () => {
        await held;
        return stubError(409, { detail: 'the scope changed since revision 1' });
      });
      /** The held save keeps the app unstable, so the in-flight steps tick by hand rather than `settle`. */
      const tick = async () => {
        for (let i = 0; i < 4; i += 1) {
          await new Promise((resolve) => setTimeout(resolve, 0));
          fixture.detectChanges();
        }
      };
      const click = async (testid: string) => {
        part(testid)!.click();
        await tick();
      };
      const reselect = async (scopeSlug: string | null) => {
        paramMap$.next(convertToParamMap(scopeSlug === null ? {} : { scopeSlug }));
        await tick();
      };

      await click('edit');
      await click('description-save');
      served.revision = 2;
      void TestBed.inject(QueryClient).invalidateQueries({ queryKey: ['hub', 'scopes'] });
      await tick();
      await reselect(null);
      await reselect('blizzard');
      await click('edit');
      release();
      await settle(fixture);
      await click('description-save');
      await settle(fixture);

      expect(sent().map((call) => call.headers['if-match'])).toEqual(['1', '1']);
    });

    it('offers no Edit, and still Retire, for a scope with no revision', async () => {
      const { part, served } = await renderMoving();
      served.revision = null;
      await TestBed.inject(QueryClient).invalidateQueries({ queryKey: ['hub', 'scopes'] });
      await vi.waitFor(() => expect(part('edit')).toBeNull());

      expect(part('retire')).not.toBeNull();
    });
  });

  it('keeps the editor open with a failed edit on the form line, never on the lifecycle action line', async () => {
    const fixture = await render({
      me: OPERATOR_ME_RESPONSE,
      params: { scopeSlug: 'blizzard' },
      routeOverride: { 'PATCH /api/projects/{project}/scopes/{slug}': () => stubError(404, { detail: 'unknown scope blizzard' }) },
    });
    const el = fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-edit"]')!.click();
    await fixture.whenStable();
    const input = el.querySelector<HTMLInputElement>('[data-testid="gardening-scope-panel-description-input"]')!;
    input.value = 'updated description';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-description-save"]')?.click();
    await settle(fixture);

    expect(el.querySelector('[data-testid="gardening-scope-panel-description-line"]')?.textContent).toContain('unknown scope blizzard');
    expect(el.querySelector('[data-testid="gardening-scope-panel-error"]')?.textContent?.trim() ?? '').toBe('');
    expect(el.querySelector('[role="dialog"] [data-testid="gardening-scope-panel-description-input"]')).toBeTruthy();
  });

  it('shows a refusal of the description at the field and keeps the draft', async () => {
    const fixture = await render({
      me: OPERATOR_ME_RESPONSE,
      params: { scopeSlug: 'blizzard' },
      routeOverride: {
        'PATCH /api/projects/{project}/scopes/{slug}': () =>
          stubError(422, { detail: [{ loc: ['body', 'description'], msg: 'too long', type: 'value_error' }] }),
      },
    });
    const el = fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-edit"]')!.click();
    await fixture.whenStable();
    const input = el.querySelector<HTMLInputElement>('[data-testid="gardening-scope-panel-description-input"]')!;
    input.value = 'updated description';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-description-save"]')?.click();
    await settle(fixture);

    expect(el.querySelector('fleet-kit-dialog fleet-kit-field')?.textContent).toContain('too long');
    expect(el.querySelector<HTMLInputElement>('[data-testid="gardening-scope-panel-description-input"]')!.value).toBe('updated description');
  });

  it('refuses a blank description locally, sending nothing and keeping the editor open', async () => {
    const fixture = await render({ me: OPERATOR_ME_RESPONSE, params: { scopeSlug: 'blizzard' } });
    const el = fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-edit"]')!.click();
    await fixture.whenStable();
    const input = el.querySelector<HTMLInputElement>('[data-testid="gardening-scope-panel-description-input"]')!;
    input.value = '   ';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-description-save"]')?.click();
    await settle(fixture);

    expect(stub.forRoute('/api/projects/acme/scopes/blizzard', 'PATCH')).toHaveLength(0);
    expect(el.querySelector('fleet-kit-dialog fleet-kit-field')?.textContent).toContain('Enter a description');
    expect(el.querySelector('[data-testid="gardening-scope-panel-description-input"]')).toBeTruthy();
  });

  it('closes the dialog once the edit is saved', async () => {
    const fixture = await render({ me: OPERATOR_ME_RESPONSE, params: { scopeSlug: 'blizzard' } });
    const el = fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-edit"]')!.click();
    await fixture.whenStable();
    el.querySelector<HTMLButtonElement>('[data-testid="gardening-scope-panel-description-save"]')?.click();
    await settle(fixture);

    expect(el.querySelector('[role="dialog"]')).toBeNull();
  });
});

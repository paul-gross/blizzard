import { ChangeDetectionStrategy, Component, EnvironmentInjector, provideZonelessChangeDetection, runInInjectionContext } from '@angular/core';
import { type ComponentFixture, TestBed } from '@angular/core/testing';
import { provideRouter, Router, RouterOutlet, type Routes } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { ViewportService } from 'fleet/viewport';
import { injectAcceptGardenProposalMutation, injectPassGardenProposalMutation } from './garden-proposal.mutations';
import {
  gardenEvidenceFindingView,
  gardenProposalAcceptResponse,
  gardenProposalClosureView,
  gardenProposalsPageView,
  gardenProposalView,
  gardenRoutineView,
  OPERATOR_ME_RESPONSE,
  type RequestClientStub,
  settle,
  stubError,
  stubHubClient,
} from 'fleet/testing';
import { vi } from 'vitest';

import { GardeningProposalDetail } from './gardening-proposal-detail';
import { GardeningProposalsPage } from './gardening-proposals-page';

/** A read-only identity — every permission `OPERATOR_ME_RESPONSE` carries except
 * `chunk:control` — the default for tests unconcerned with the Pass/Accept gate. */
const VIEWER_ME_RESPONSE: typeof OPERATOR_ME_RESPONSE = {
  ...OPERATOR_ME_RESPONSE,
  permissions: OPERATOR_ME_RESPONSE.permissions.filter((p) => p !== 'chunk:control'),
};

const WAITING_A = gardenProposalView({
  proposal_id: 'gp_1',
  class: 'fix-the-source',
  title: 'Author a docstring standard',
  body: 'Seventeen modules narrate their own change history.',
  created_at: '2026-01-01T00:00:00Z',
  findings: ['fin_1', 'fin_2'],
});

const WAITING_B = gardenProposalView({
  proposal_id: 'gp_2',
  class: 'remediate',
  title: 'Delete the dead helper',
  body: 'Nothing calls it.',
  created_at: '2026-01-02T00:00:00Z',
  findings: ['fin_3'],
});

const PASSED = gardenProposalView({
  proposal_id: 'gp_3',
  class: 'fix-the-source',
  title: 'Rewrite the whole module',
  body: 'Too large for this pass.',
  created_at: '2026-01-03T00:00:00Z',
  findings: ['fin_4'],
  closure: gardenProposalClosureView({ closed_at: '2026-01-04T00:00:00Z' }),
});

const ARCHITECTURE_WAITING = gardenProposalView({
  proposal_id: 'gp_4',
  routine_name: 'architecture',
  class: 'remediate',
  title: 'Extract the shared seam',
  body: 'Two modules duplicate the same adapter.',
  created_at: '2026-01-05T00:00:00Z',
  findings: ['fin_5'],
});

/** Stands in for `GardeningProposalDetail`, whose own behavior is
 * `gardening-proposal-detail.spec.ts`'s. */
@Component({
  selector: 'app-test-proposal-detail',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: '<span data-testid="proposal-detail-stub"></span>',
})
class TestProposalDetail {}

@Component({
  selector: 'app-test-proposals-host',
  imports: [RouterOutlet],
  template: '<router-outlet />',
})
class TestProposalsHost {}

/** The select's popup renders into a CDK overlay on `document.body`, not the fixture. */
const inOverlay = (testid: string) => document.body.querySelector<HTMLElement>(`[data-testid="${testid}"]`);

async function openFilter(fixture: ComponentFixture<unknown>, el: HTMLElement, triggerTestid: string) {
  el.querySelector<HTMLElement>(`[data-testid="${triggerTestid}"]`)!.click();
  await settle(fixture);
}

async function pickOption(fixture: ComponentFixture<unknown>, el: HTMLElement, triggerTestid: string, optionTestid: string) {
  await openFilter(fixture, el, triggerTestid);
  inOverlay(optionTestid)!.click();
  await settle(fixture);
}

/** The real route table's own shape for this tab (`app.routes.ts`), driven by the
 * real router — the filters under test live in the URL, and the docket drives its
 * own selection through real navigations, so a stubbed `Router` could prove
 * neither. */
const routes: Routes = [
  {
    path: 'gardening/proposals',
    component: GardeningProposalsPage,
    children: [
      { path: '', component: TestProposalDetail },
      { path: ':proposalId', component: TestProposalDetail },
    ],
  },
];

/**
 * Exercises the `/gardening/proposals` docket — the list, its waiting/class
 * filters, and the selection it keeps in agreement with them. The detail pane
 * beside it is `gardening-proposal-detail.spec.ts`'s.
 */
describe('GardeningProposalsPage', () => {
  let stub: RequestClientStub;

  afterEach(() => stub?.restore());

  async function render(
    proposals: ReturnType<typeof gardenProposalView>[] = [WAITING_A, WAITING_B, PASSED],
    me: typeof OPERATOR_ME_RESPONSE = VIEWER_ME_RESPONSE,
    url = '/gardening/proposals',
    mobile = false,
    extraRoutes: Parameters<typeof stubHubClient>[0] = {},
    routeTable: Routes = routes,
  ) {
    stub = stubHubClient({
      'GET /api/garden-proposals': () => gardenProposalsPageView({ proposals }),
      'GET /api/me': () => me,
      'GET /api/routines': () => [],
      'GET /api/findings/{finding_id}': (_request, { finding_id }) => gardenEvidenceFindingView({ finding_id }),
      'POST /api/garden-proposals/{proposal_id}/pass': (_request, { proposal_id }) =>
        gardenProposalView({ proposal_id, closure: gardenProposalClosureView() }),
      'POST /api/garden-proposals/{proposal_id}/accept': (_request, { proposal_id }) =>
        gardenProposalAcceptResponse({ proposal_id }),
      ...extraRoutes,
    });
    await TestBed.configureTestingModule({
      imports: [TestProposalsHost],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        provideRouter(routeTable),
      ],
    }).compileComponents();
    TestBed.inject(ViewportService).setOverride(mobile ? 'mobile' : 'desktop');
    const fixture = TestBed.createComponent(TestProposalsHost);
    const router = TestBed.inject(Router);
    await router.navigateByUrl(url);
    await settle(fixture, 8);
    return { fixture, router, el: fixture.nativeElement as HTMLElement };
  }

  it('lists every waiting proposal by default, and routes the bare path to the first row', async () => {
    const { router, el } = await render();

    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_1"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_2"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_3"]')).toBeNull();
    expect(router.url).toBe('/gardening/proposals/gp_1');
    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_1"]')?.classList).toContain('selected');
  });

  it('rests on the list, drills into a proposal, and returns in mobile mode', async () => {
    const { fixture, router, el } = await render(
      [WAITING_A, WAITING_B, PASSED],
      VIEWER_ME_RESPONSE,
      '/gardening/proposals?show=all',
      true,
    );

    const page = el.querySelector('app-gardening-proposals-page')!;
    expect(router.url).toBe('/gardening/proposals?show=all');
    expect(page.classList).toContain('mobile');
    expect(page.classList).not.toContain('detail-open');

    el.querySelector<HTMLElement>('[data-testid="gardening-proposal-row-gp_1"]')!.click();
    await settle(fixture);

    expect(router.url).toBe('/gardening/proposals/gp_1?show=all');
    expect(page.classList).toContain('detail-open');
    el.querySelector<HTMLButtonElement>('[data-testid="gardening-proposals-back"]')!.click();
    await settle(fixture);

    expect(router.url).toBe('/gardening/proposals?show=all');
    expect(page.classList).not.toContain('detail-open');
  });

  it('leaves the bare route alone on an empty docket, rather than redirecting nowhere', async () => {
    const { router, el } = await render([]);

    expect(router.url).toBe('/gardening/proposals');
    expect(el.querySelector('[data-testid="gardening-proposals-empty"]')).toBeTruthy();
  });

  it('keeps the proposal the route already names rather than snapping to the first row', async () => {
    const { router, el } = await render(
      [WAITING_A, WAITING_B, PASSED],
      VIEWER_ME_RESPONSE,
      '/gardening/proposals/gp_2',
    );

    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_2"]')?.classList).toContain('selected');
    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_1"]')?.classList).not.toContain('selected');
    // The deep link survives the window where the list read is still pending and
    // the filtered set therefore reads empty — nothing bounces it away before its
    // own data arrives.
    expect(router.url).toBe('/gardening/proposals/gp_2');
  });

  it('navigates to gardening/proposals/:proposalId when a row is picked', async () => {
    const { fixture, router, el } = await render();

    el.querySelector<HTMLElement>('[data-testid="gardening-proposal-row-gp_2"]')!.click();
    await settle(fixture);

    expect(router.url).toBe('/gardening/proposals/gp_2');
  });

  it('keeps both filters through a row pick, rather than resetting them', async () => {
    const { fixture, router, el } = await render(
      [WAITING_A, WAITING_B, PASSED],
      VIEWER_ME_RESPONSE,
      '/gardening/proposals?show=all&class=fix-the-source',
    );
    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_3"]')).toBeTruthy();

    el.querySelector<HTMLElement>('[data-testid="gardening-proposal-row-gp_3"]')!.click();
    await settle(fixture);

    expect(router.url).toBe('/gardening/proposals/gp_3?show=all&class=fix-the-source');
    expect(el.querySelector('[data-testid="gardening-proposal-filter-all"]')?.closest('[role=option]')?.getAttribute('aria-selected')).toBe(
      'true',
    );
    await openFilter(fixture, el, 'gardening-proposal-class-filter');
    expect(inOverlay('gardening-proposal-class-item-fix-the-source')?.getAttribute('aria-selected')).toBe('true');
  });

  it('moves a routed proposal a filter change excludes onto the first row still in the set', async () => {
    const { fixture, router, el } = await render(
      [WAITING_A, WAITING_B, PASSED],
      VIEWER_ME_RESPONSE,
      '/gardening/proposals/gp_1',
    );
    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_1"]')?.classList).toContain('selected');

    // gp_1 is 'fix-the-source' — this class pick excludes it from the filtered set.
    await pickOption(fixture, el, 'gardening-proposal-class-filter', 'gardening-proposal-class-item-remediate');
    await settle(fixture);

    expect(router.url).toBe('/gardening/proposals/gp_2?class=remediate');
    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_1"]')).toBeNull();
    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_2"]')?.classList).toContain('selected');
  });

  it('shows a passed proposal once the waiting filter is switched to all, and it stays reachable', async () => {
    const { fixture, router, el } = await render();

    el.querySelector<HTMLElement>('[data-testid="gardening-proposal-filter-all"]')!.click();
    await settle(fixture);

    expect(router.url).toContain('show=all');
    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_3"]')).toBeTruthy();
  });

  it('derives the class options from the fetched data, never a hardcoded list', async () => {
    const { fixture, el } = await render();

    await openFilter(fixture, el, 'gardening-proposal-class-filter');
    expect(inOverlay('gardening-proposal-class-all')).toBeTruthy();
    expect(inOverlay('gardening-proposal-class-item-fix-the-source')).toBeTruthy();
    expect(inOverlay('gardening-proposal-class-item-remediate')).toBeTruthy();
    expect(inOverlay('gardening-proposal-class-item-mechanize')).toBeNull();
  });

  it('filters the list down to one class', async () => {
    const { fixture, el } = await render();

    await pickOption(fixture, el, 'gardening-proposal-class-filter', 'gardening-proposal-class-item-remediate');
    await settle(fixture);

    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_1"]')).toBeNull();
    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_2"]')).toBeTruthy();
  });

  it("renders and filters by a deployment class literally named 'all' without colliding with the All-classes option", async () => {
    const { fixture, el } = await render([{ ...WAITING_A, class: 'all' }, WAITING_B]);

    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_1"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_2"]')).toBeTruthy();

    await pickOption(fixture, el, 'gardening-proposal-class-filter', 'gardening-proposal-class-item-all');
    await settle(fixture);

    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_1"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_2"]')).toBeNull();
  });

  it('renders the empty state only once the read resolves', async () => {
    const { el } = await render([]);

    expect(el.querySelector('[data-testid="gardening-proposals-empty"]')).toBeTruthy();
  });

  it('derives the routine options from the fetched data, defaulting to all routines', async () => {
    const { fixture, el } = await render([WAITING_A, ARCHITECTURE_WAITING]);

    await openFilter(fixture, el, 'gardening-proposal-routine-filter');
    expect(inOverlay('gardening-proposal-routine-all')?.getAttribute('aria-selected')).toBe('true');
    expect(inOverlay('gardening-proposal-routine-item-comments')).toBeTruthy();
    expect(inOverlay('gardening-proposal-routine-item-architecture')).toBeTruthy();
    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_1"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_4"]')).toBeTruthy();
  });

  it('narrows the list down to one routine, riding the query string', async () => {
    const { router, fixture, el } = await render([WAITING_A, ARCHITECTURE_WAITING]);

    await pickOption(fixture, el, 'gardening-proposal-routine-filter', 'gardening-proposal-routine-item-architecture');
    await settle(fixture);

    expect(router.url).toContain('routine=architecture');
    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_1"]')).toBeNull();
    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_4"]')).toBeTruthy();
  });

  it('moves a routed proposal a routine change excludes onto the first row still in the set', async () => {
    const { fixture, router, el } = await render(
      [WAITING_A, ARCHITECTURE_WAITING],
      VIEWER_ME_RESPONSE,
      '/gardening/proposals/gp_1',
    );
    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_1"]')?.classList).toContain('selected');

    await pickOption(fixture, el, 'gardening-proposal-routine-filter', 'gardening-proposal-routine-item-architecture');
    await settle(fixture);

    expect(router.url).toBe('/gardening/proposals/gp_4?routine=architecture');
    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_1"]')).toBeNull();
    expect(el.querySelector('[data-testid="gardening-proposal-row-gp_4"]')?.classList).toContain('selected');
  });

  describe("on All, with two projects' same-slug routines", () => {
    const BLIZZARD_NIGHTLY = gardenProposalView({
      proposal_id: 'gp_b',
      routine_name: 'nightly',
      project_id: 'p_b',
      project_slug: 'blizzard',
      title: 'Blizzard nightly proposal',
      created_at: '2026-01-06T00:00:00Z',
    });
    const WINTER_NIGHTLY = gardenProposalView({
      proposal_id: 'gp_w',
      routine_name: 'nightly',
      project_id: 'p_w',
      project_slug: 'winter',
      title: 'Winter nightly proposal',
      created_at: '2026-01-07T00:00:00Z',
    });
    const TWO_ROUTINES: Parameters<typeof stubHubClient>[0] = {
      'GET /api/routines': () => [
        gardenRoutineView({ routine_id: 'rt_b', slug: 'nightly', name: 'Nightly (blizzard)', project_id: 'p_b', project_slug: 'blizzard' }),
        gardenRoutineView({ routine_id: 'rt_w', slug: 'nightly', name: 'Nightly (winter)', project_id: 'p_w', project_slug: 'winter' }),
      ],
    };

    it("offers one routine option per project, each labelled by its own project's routine", async () => {
      const { fixture, el } = await render([BLIZZARD_NIGHTLY, WINTER_NIGHTLY], VIEWER_ME_RESPONSE, '/gardening/proposals', false, TWO_ROUTINES);

      await openFilter(fixture, el, 'gardening-proposal-routine-filter');
      const labels = Array.from(document.body.querySelectorAll('[data-testid$="/nightly"]')).map((n) => n.textContent?.trim());
      expect(labels).toHaveLength(2);
      expect(labels.some((l) => l?.includes('Nightly (blizzard)'))).toBe(true);
      expect(labels.some((l) => l?.includes('Nightly (winter)'))).toBe(true);
    });

    it("narrows a project-qualified routine to that project's proposals alone", async () => {
      const { el } = await render(
        [BLIZZARD_NIGHTLY, WINTER_NIGHTLY],
        VIEWER_ME_RESPONSE,
        '/gardening/proposals?routine=winter/nightly',
        false,
        TWO_ROUTINES,
      );

      expect(el.querySelector('[data-testid="gardening-proposal-row-gp_w"]')).toBeTruthy();
      expect(el.querySelector('[data-testid="gardening-proposal-row-gp_b"]')).toBeNull();
      expect(el.querySelector('[data-testid="gardening-proposal-routine-filter"]')?.textContent).toContain('Nightly (winter)');
    });
  });

  describe('a closing dialog open over the routed proposal', () => {
    const withDetail: Routes = [
      {
        path: 'gardening/proposals',
        component: GardeningProposalsPage,
        children: [
          { path: '', component: GardeningProposalDetail },
          { path: ':proposalId', component: GardeningProposalDetail },
        ],
      },
    ];

    // The routed proposal is the only waiting row, so losing it moves to the bare route, whose detail is another
    // component instance: an unheld selection takes the dialog and its draft with it.
    for (const { verb, trigger, textbox } of [
      { verb: 'accept', trigger: 'gardening-proposal-accept', textbox: 'proposal-accept-body-input' },
      { verb: 'pass', trigger: 'gardening-proposal-pass', textbox: 'proposal-pass-reason-input' },
    ]) {
      it(`keeps the ${verb} dialog and its typed text through a raced closure, moving on only once it closes`, async () => {
        let closedElsewhere = false;
        const closed = gardenProposalView({ ...WAITING_A, closure: gardenProposalClosureView() });
        const { fixture, router, el } = await render(
          undefined,
          OPERATOR_ME_RESPONSE,
          '/gardening/proposals/gp_1',
          false,
          {
            'GET /api/garden-proposals': () =>
              gardenProposalsPageView({ proposals: [closedElsewhere ? closed : WAITING_A] }),
            [`POST /api/garden-proposals/{proposal_id}/${verb}`]: () => {
              closedElsewhere = true;
              return stubError(409, { detail: 'garden proposal gp_1 already carries a closure' });
            },
          },
          withDetail,
        );
        el.querySelector<HTMLElement>(`[data-testid="${trigger}"]`)!.click();
        await settle(fixture);
        const input = inOverlay(textbox) as HTMLTextAreaElement;
        input.value = 'typed by the operator';
        input.dispatchEvent(new Event('input'));
        await settle(fixture);

        inOverlay('kit-form-save')!.click();
        await settle(fixture, 8);

        expect(el.querySelector('[data-testid="gardening-proposal-row-gp_1"]')).toBeNull();
        expect(router.url).toBe('/gardening/proposals/gp_1');
        expect(inOverlay('kit-form-line')?.textContent).toContain('already carries a closure');
        expect((inOverlay(textbox) as HTMLTextAreaElement).value).toBe('typed by the operator');

        inOverlay('kit-form-cancel')!.click();
        await settle(fixture, 8);

        expect(router.url).toBe('/gardening/proposals');
      });
    }
  });

  describe('a proposal with a pending Pass/Accept drops from the waiting docket (Part B)', () => {
    /** Fires the mutation from the root injector rather than through
     * `GardeningProposalsPage`, exercising the docket's `mutationKey`-scoped read (`board-page.spec.ts`'s own
     * `fireDeleteFrom` shape). */
    function firePassFrom(proposalId: string): { resolve: () => void } {
      const injector = TestBed.inject(EnvironmentInjector);
      const mutation = runInInjectionContext(injector, () => injectPassGardenProposalMutation());
      const queryClient = TestBed.inject(QueryClient);
      let resolveInvalidate!: () => void;
      vi.spyOn(queryClient, 'invalidateQueries').mockReturnValue(
        new Promise<void>((resolve) => (resolveInvalidate = resolve)),
      );
      mutation.mutate({ proposalId, reason: 'not worth it yet' });
      return { resolve: resolveInvalidate };
    }

    it('drops the row from the default waiting docket while Pass is pending, and restores it once it settles', async () => {
      const { fixture, el } = await render();
      expect(el.querySelector('[data-testid="gardening-proposal-row-gp_1"]')).toBeTruthy();

      const { resolve } = firePassFrom('gp_1');
      await new Promise((r) => setTimeout(r, 0));
      fixture.detectChanges();

      expect(el.querySelector('[data-testid="gardening-proposal-row-gp_1"]')).toBeNull();

      resolve();
      await settle(fixture);
      expect(el.querySelector('[data-testid="gardening-proposal-row-gp_1"]')).toBeTruthy();
    });

    it('restores the row when the pass is rejected', async () => {
      const { fixture, el } = await render(
        [WAITING_A, WAITING_B, PASSED],
        VIEWER_ME_RESPONSE,
        '/gardening/proposals',
        false,
        {
          'POST /api/garden-proposals/{proposal_id}/pass': () =>
            stubError(409, { detail: 'garden proposal gp_1 already carries a closure' }),
        },
      );
      expect(el.querySelector('[data-testid="gardening-proposal-row-gp_1"]')).toBeTruthy();

      const injector = TestBed.inject(EnvironmentInjector);
      const mutation = runInInjectionContext(injector, () => injectPassGardenProposalMutation());
      mutation.mutate({ proposalId: 'gp_1', reason: 'not worth it yet' });
      await settle(fixture);

      expect(el.querySelector('[data-testid="gardening-proposal-row-gp_1"]')).toBeTruthy();
    });

    it('drops the row while Accept is pending too — both closing verbs are total over "waiting"', async () => {
      const { fixture, el } = await render();
      expect(el.querySelector('[data-testid="gardening-proposal-row-gp_2"]')).toBeTruthy();

      const injector = TestBed.inject(EnvironmentInjector);
      const mutation = runInInjectionContext(injector, () => injectAcceptGardenProposalMutation());
      const queryClient = TestBed.inject(QueryClient);
      let resolveInvalidate!: () => void;
      vi.spyOn(queryClient, 'invalidateQueries').mockReturnValue(
        new Promise<void>((resolve) => (resolveInvalidate = resolve)),
      );
      mutation.mutate({ proposalId: 'gp_2', mintWorkItem: true });
      await new Promise((r) => setTimeout(r, 0));
      fixture.detectChanges();

      expect(el.querySelector('[data-testid="gardening-proposal-row-gp_2"]')).toBeNull();

      resolveInvalidate();
      await settle(fixture);
      expect(el.querySelector('[data-testid="gardening-proposal-row-gp_2"]')).toBeTruthy();
    });

    it("does not drop the row under 'All', where a closed proposal is meant to stay reachable", async () => {
      const { fixture, el } = await render(
        [WAITING_A, WAITING_B, PASSED],
        VIEWER_ME_RESPONSE,
        '/gardening/proposals?show=all',
      );
      expect(el.querySelector('[data-testid="gardening-proposal-row-gp_1"]')).toBeTruthy();

      firePassFrom('gp_1');
      await new Promise((r) => setTimeout(r, 0));
      fixture.detectChanges();

      expect(el.querySelector('[data-testid="gardening-proposal-row-gp_1"]')).toBeTruthy();
    });
  });
});

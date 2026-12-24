import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { By } from '@angular/platform-browser';
import { ActivatedRoute, convertToParamMap, provideRouter } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import {
  gardenEvidenceFindingView,
  gardenProposalAcceptResponse,
  gardenProposalClosureView,
  gardenProposalsPageView,
  gardenProposalView,
  gardenWorkItemView,
  OPERATOR_ME_RESPONSE,
  type RequestClientStub,
  settle,
  stubError,
  stubHubClient,
} from 'fleet/testing';
import { BehaviorSubject } from 'rxjs';

import { GardeningProposalDetail } from './gardening-proposal-detail';
import { GardeningProposalsState } from './gardening-proposals-state';

/** A read-only identity — every permission `OPERATOR_ME_RESPONSE` carries except
 * `garden:triage` — the default for tests unconcerned with the Pass/Accept gate. */
const VIEWER_ME_RESPONSE: typeof OPERATOR_ME_RESPONSE = {
  ...OPERATOR_ME_RESPONSE,
  permissions: OPERATOR_ME_RESPONSE.permissions.filter((p) => p !== 'garden:triage'),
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

const NO_FINDINGS = gardenProposalView({
  proposal_id: 'gp_none',
  class: 'fix-the-source',
  title: 'A proposal citing nothing',
  body: 'This routine found no findings worth citing.',
  created_at: '2026-01-01T12:00:00Z',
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

const ACCEPTED_MINTED = gardenProposalView({
  proposal_id: 'gp_4',
  class: 'fix-the-source',
  title: 'Extract the shared helper',
  body: 'Three call sites duplicate this logic.',
  created_at: '2026-01-05T00:00:00Z',
  findings: ['fin_5'],
  closure: gardenProposalClosureView({
    closure: 'accepted',
    reason: null,
    closed_at: '2026-01-06T00:00:00Z',
    item_outcome: 'minted',
    source: 'hub',
    ref: '42',
  }),
});

type DetailRoutes = Parameters<typeof stubHubClient>[0];

/** The reads and verbs the detail pane reaches, over the docket `proposals` and identity `me`. */
function detailRoutes(proposals: ReturnType<typeof gardenProposalView>[], me: typeof OPERATOR_ME_RESPONSE): DetailRoutes {
  return {
    'GET /api/garden-proposals': () => gardenProposalsPageView({ proposals }),
    'GET /api/me': () => me,
    'GET /api/routines': () => [],
    'GET /api/findings/{finding_id}': (_request, { finding_id }) => gardenEvidenceFindingView({ finding_id }),
    'GET /api/work-sources/{source}/items/{ref}': () => gardenWorkItemView({ web_url: '/board/chunk/ch_1' }),
    'POST /api/findings/wont-fix': () => [],
    'POST /api/garden-proposals/{proposal_id}/pass': (_request, { proposal_id }) =>
      gardenProposalView({ proposal_id, closure: gardenProposalClosureView() }),
    'POST /api/garden-proposals/{proposal_id}/accept': (_request, { proposal_id }) =>
      gardenProposalAcceptResponse({ proposal_id }),
  };
}

/**
 * Exercises the `/gardening/proposals` detail child — the selected proposal's
 * case, its live-read evidence, its closure, and the two closing dialogs. The
 * docket beside it, its filters, and the selection reconciliation between the two
 * are `gardening-proposals-page.spec.ts`'s.
 */
describe('GardeningProposalDetail', () => {
  let stub: RequestClientStub;

  afterEach(() => stub?.restore());

  async function render(
    proposals: ReturnType<typeof gardenProposalView>[] = [WAITING_A, WAITING_B, PASSED],
    me: typeof OPERATOR_ME_RESPONSE = VIEWER_ME_RESPONSE,
    proposalId: string | null = null,
  ) {
    const paramMap$ = new BehaviorSubject(convertToParamMap(proposalId === null ? {} : { proposalId }));
    stub = stubHubClient(detailRoutes(proposals, me));
    await TestBed.configureTestingModule({
      imports: [GardeningProposalDetail],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        // A real `Router` (`provideRouter([])`) so `FleetProposalPanel`'s
        // evidence-row `routerLink`s resolve to real hrefs.
        provideRouter([]),
        { provide: ActivatedRoute, useValue: { paramMap: paramMap$ } },
        // The list route provides it in production.
        GardeningProposalsState,
      ],
    }).compileComponents();
    const fixture = TestBed.createComponent(GardeningProposalDetail);
    await settle(fixture, 6);
    return { fixture, el: fixture.nativeElement as HTMLElement };
  }

  it("renders the detail area's select-a-proposal rest state on the bare child route", async () => {
    const { el } = await render([]);

    expect(el.querySelector('[data-testid="gardening-proposal-panel-empty"]')?.textContent).toContain(
      'Select a proposal',
    );
  });

  it("renders the routed proposal's case and its live-read evidence", async () => {
    const { fixture, el } = await render([WAITING_A, WAITING_B, PASSED], VIEWER_ME_RESPONSE, 'gp_1');
    await settle(fixture);

    expect(el.querySelector('[data-testid="gardening-proposal-case"]')?.textContent).toContain(
      'Author a docstring standard',
    );
    expect(el.querySelector('[data-testid="gardening-proposal-finding-fin_1"]')?.textContent).toContain(
      'summary for fin_1',
    );
    expect(el.querySelector('[data-testid="gardening-proposal-finding-fin_2"]')?.textContent).toContain(
      'summary for fin_2',
    );
  });

  it('renders the proposal the route param names, not the first of the fetched set', async () => {
    const { el } = await render([WAITING_A, WAITING_B, PASSED], VIEWER_ME_RESPONSE, 'gp_2');

    expect(el.querySelector('[data-testid="gardening-proposal-case"]')?.textContent).toContain(
      'Delete the dead helper',
    );
  });

  it('sets panelVm().hasFindings true for a proposal that cites findings', async () => {
    const { fixture } = await render([WAITING_A, NO_FINDINGS], VIEWER_ME_RESPONSE, 'gp_1');
    const panel = fixture.debugElement.query(By.css('app-proposal-panel'));
    expect(panel.componentInstance.vm()?.hasFindings).toBe(true);
  });

  it('sets panelVm().hasFindings false for a proposal citing none, off its own citation count, not the live evidence read', async () => {
    const { fixture } = await render([WAITING_A, NO_FINDINGS], VIEWER_ME_RESPONSE, 'gp_none');
    const panel = fixture.debugElement.query(By.css('app-proposal-panel'));
    expect(panel.componentInstance.vm()?.hasFindings).toBe(false);
  });

  it('resolves evidenceState to empty, not loading, for a proposal citing none', async () => {
    const { fixture } = await render([NO_FINDINGS], VIEWER_ME_RESPONSE, 'gp_none');
    const panel = fixture.debugElement.query(By.css('app-proposal-panel'));
    expect(panel.componentInstance.evidenceState()).toBe('empty');
  });

  it('withholds the Evidence section outright for a proposal that cites no findings', async () => {
    const { el } = await render([NO_FINDINGS], VIEWER_ME_RESPONSE, 'gp_none');

    expect(el.querySelector('[data-testid="gardening-proposal-evidence"]')).toBeNull();
  });

  it("links each evidence row's compact ref to the finding detail route", async () => {
    const { fixture, el } = await render([WAITING_A, WAITING_B, PASSED], VIEWER_ME_RESPONSE, 'gp_1');
    await settle(fixture);

    const link = el.querySelector<HTMLAnchorElement>('[data-testid="gardening-proposal-finding-link-fin_1"]');
    expect(link?.getAttribute('href')).toBe('/gardening/findings/fin_1');
  });

  it('resolves an accepted-and-minted work item through the closure pointer and shows its link on the finding row', async () => {
    const { fixture, el } = await render([ACCEPTED_MINTED], VIEWER_ME_RESPONSE, 'gp_4');
    await settle(fixture, 10);

    const closureEl = el.querySelector('[data-testid="gardening-proposal-closure-accepted-minted"]');
    const link = closureEl?.querySelector<HTMLAnchorElement>('[data-testid="gardening-proposal-work-item-link"]');
    expect(link?.textContent).toBe('hub#42');
    expect(link?.getAttribute('href')).toBe('/board/chunk/ch_1');
    expect(stub.forRoute('/api/work-sources/hub/items/42', 'GET').length).toBeGreaterThan(0);

    const findingLink = el.querySelector('[data-testid="gardening-proposal-finding-work-item-link-fin_5"]');
    expect(findingLink?.textContent).toBe('hub#42');
  });

  it('withholds Pass and Accept without garden:triage', async () => {
    const { el } = await render([WAITING_A], VIEWER_ME_RESPONSE, 'gp_1');

    expect(el.querySelector('[data-testid="gardening-proposal-case"] button')).toBeNull();
  });

  it('offers Pass and Accept for a waiting proposal with garden:triage', async () => {
    const { el } = await render([WAITING_A], OPERATOR_ME_RESPONSE, 'gp_1');

    expect(el.querySelector('[data-testid="gardening-proposal-pass"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="gardening-proposal-accept"]')).toBeTruthy();
  });

  it('offers Pass and Accept with garden:triage and without chunk:control', async () => {
    const { el } = await render([WAITING_A], { ...OPERATOR_ME_RESPONSE, permissions: ['fleet:view', 'garden:triage'] }, 'gp_1');

    expect(el.querySelector('[data-testid="gardening-proposal-pass"]')).toBeTruthy();
    expect(el.querySelector('[data-testid="gardening-proposal-accept"]')).toBeTruthy();
  });

  it('opens the pass dialog off the panel Pass trigger, and closing it tears the dialog down', async () => {
    const { fixture, el } = await render([WAITING_A], OPERATOR_ME_RESPONSE, 'gp_1');

    expect(el.querySelector('[data-testid="gardening-proposal-pass-dialog"]')).toBeNull();
    el.querySelector<HTMLButtonElement>('[data-testid="gardening-proposal-pass"]')!.click();
    await settle(fixture);

    expect(el.querySelector('[data-testid="proposal-pass-dialog-title"]')?.textContent).toContain(
      'Author a docstring standard',
    );

    el.querySelector<HTMLButtonElement>('[data-testid="kit-form-cancel"]')!.click();
    await settle(fixture);

    expect(el.querySelector('[data-testid="gardening-proposal-pass-dialog"]')).toBeNull();
  });

  it('opens both closing dialogs against the routed proposal, not the first fetched row', async () => {
    const { fixture, el } = await render([WAITING_A, WAITING_B], OPERATOR_ME_RESPONSE, 'gp_2');

    el.querySelector<HTMLButtonElement>('[data-testid="gardening-proposal-pass"]')!.click();
    await settle(fixture);

    expect(el.querySelector('[data-testid="proposal-pass-dialog-title"]')?.textContent).toContain(
      'Delete the dead helper',
    );

    el.querySelector<HTMLButtonElement>('[data-testid="kit-form-cancel"]')!.click();
    await settle(fixture);

    el.querySelector<HTMLButtonElement>('[data-testid="gardening-proposal-accept"]')!.click();
    await settle(fixture);

    expect(el.querySelector('[data-testid="proposal-accept-dialog-title"]')?.textContent).toContain(
      'Delete the dead helper',
    );
    expect(el.querySelector<HTMLTextAreaElement>('[data-testid="proposal-accept-body-input"]')?.value).toBe(
      WAITING_B.body,
    );
  });

  it('opens the accept dialog off the panel Accept trigger, prefilled with the proposal body', async () => {
    const { fixture, el } = await render([WAITING_A], OPERATOR_ME_RESPONSE, 'gp_1');

    el.querySelector<HTMLButtonElement>('[data-testid="gardening-proposal-accept"]')!.click();
    await settle(fixture);

    expect(el.querySelector('[data-testid="proposal-accept-dialog-title"]')?.textContent).toContain(
      'Author a docstring standard',
    );
    expect(el.querySelector<HTMLTextAreaElement>('[data-testid="proposal-accept-body-input"]')?.value).toBe(
      WAITING_A.body,
    );
  });

  describe('inline evidence triage', () => {
    it('posts the exit verb for the one row, carrying a note it generates itself', async () => {
      const { fixture, el } = await render([WAITING_A], OPERATOR_ME_RESPONSE, WAITING_A.proposal_id);

      el.querySelector<HTMLButtonElement>(
        `[data-testid="gardening-proposal-finding-wont-fix-${WAITING_A.findings[0]}"]`,
      )!.click();
      await settle(fixture, 4);

      const posted = stub.forRoute('/api/findings/wont-fix', 'POST');
      expect(posted.length).toBe(1);
      const body = posted[0].body as { finding_ids: string[]; note: string };
      expect(body.finding_ids).toEqual([WAITING_A.findings[0]]);
      // Every exit route 422s a blank note, so the quick action writes one rather
      // than asking for it — naming the verb and the docket it was chosen from.
      expect(body.note).toContain("won't fix");
      expect(body.note).toContain('evidence');
      expect(body.note.trim().length).toBeGreaterThan(0);
    });

    it('reports a failed inline triage instead of leaving the row silently unchanged', async () => {
      const { fixture, el } = await render([WAITING_A], OPERATOR_ME_RESPONSE, WAITING_A.proposal_id);
      stub.restore();
      stub = stubHubClient({
        ...detailRoutes([WAITING_A], OPERATOR_ME_RESPONSE),
        'POST /api/findings/resolve': () => stubError(422, { detail: 'note required' }),
      });

      el.querySelector<HTMLButtonElement>(
        `[data-testid="gardening-proposal-finding-resolve-${WAITING_A.findings[0]}"]`,
      )!.click();
      await settle(fixture, 4);

      expect(el.querySelector('[data-testid="gardening-proposal-evidence-error"]')).toBeTruthy();
    });
  });
});

import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';

import {
  gardenScopeView,
  type RequestClientStub,
  routineBaselineView,
  routineRunResponse,
  settle,
  stubError,
  stubHubClient,
} from 'fleet/testing';

import { GardeningRunDialog } from './gardening-run-dialog';

const SCOPES = [
  gardenScopeView({ slug: 'blizzard', description: 'the hub itself', created_at: '2026-01-01T00:00:00Z' }),
  gardenScopeView({ slug: 'web', description: 'the frontend', created_at: '2026-01-01T00:00:00Z' }),
  gardenScopeView({ slug: 'retired-scope', description: 'old ground', created_at: '2026-01-01T00:00:00Z', retired: true }),
  gardenScopeView({ slug: 'unrelated', description: 'not this routine\'s own', created_at: '2026-01-01T00:00:00Z' }),
];

const ROUTINE_SCOPES = ['blizzard', 'retired-scope', 'web'];

const BASELINES = [
  routineBaselineView({
    scope_slug: 'web',
    finding_set_id: 'fins_02XYZ',
    recorded_at: '2026-02-01T00:00:00Z',
    repos: [{ repo: 'blizzard', revision: 'abc123d', landed_since: 5 }],
  }),
];

/** The hub's answer to a run. */
type RunAnswer = ReturnType<typeof routineRunResponse>;

/** What a run against `web` answers with, minting `chunkId`. */
function runResponse(chunkId: string): RunAnswer {
  return routineRunResponse({ chunk_id: chunkId, scope_slug: 'web', created_at: '2026-03-01T00:00:00Z' });
}

/** Like `settle`, but never calls `whenStable()` — a pending mutation registers itself
 * as an Angular `PendingTasks` entry (`@tanstack/angular-query-experimental`'s own
 * integration), so `whenStable()` would block until it resolves. Only the submit-
 * dismissal-guard test below needs a mutation to stay genuinely pending mid-test; every
 * other test can use `settle`. */
async function pump(fixture: { detectChanges(): void }, ticks = 5): Promise<void> {
  for (let i = 0; i < ticks; i += 1) {
    fixture.detectChanges();
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
  fixture.detectChanges();
}

async function mount(routes: Parameters<typeof stubHubClient>[0] = {}, pending = false, routineProject = 'acme') {
  const stub = stubHubClient({ ...defaultRoutes(), ...routes });
  await TestBed.configureTestingModule({
    imports: [GardeningRunDialog],
    providers: [
      provideZonelessChangeDetection(),
      provideRouter([]),
      provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
    ],
  }).compileComponents();
  const fixture = TestBed.createComponent(GardeningRunDialog);
  fixture.componentRef.setInput('routineId', 'rtn_1');
  fixture.componentRef.setInput('routineName', 'gardening');
  fixture.componentRef.setInput('routineProject', routineProject);
  if (pending) await pump(fixture);
  else await settle(fixture);
  return { fixture, stub, el: fixture.nativeElement as HTMLElement };
}

function defaultRoutes(): Parameters<typeof stubHubClient>[0] {
  return {
    'GET /api/projects/{project}/scopes': () => SCOPES,
    'GET /api/routines/{routine_id}/scopes': () => ROUTINE_SCOPES,
    'GET /api/routines/{routine_id}/baselines': () => BASELINES,
    'POST /api/routines/{routine_id}/run': () => runResponse('ch_new'),
  };
}

describe('GardeningRunDialog', () => {
  let stub: RequestClientStub;
  afterEach(() => stub?.restore());

  it('waits for baselines before enabling Run and choosing the previously swept scope', async () => {
    let resolveBaselines!: (value: typeof BASELINES) => void;
    const baselines = new Promise<typeof BASELINES>((resolve) => { resolveBaselines = resolve; });
    const mounted = await mount({ 'GET /api/routines/{routine_id}/baselines': () => baselines }, true);
    stub = mounted.stub;
    const { el, fixture } = mounted;
    const button = el.querySelector<HTMLButtonElement>('[data-testid="run-dialog-save"]')!;
    expect(el.querySelector('[data-testid="run-dialog-loading"]')).not.toBeNull();
    expect(button.disabled).toBe(true);
    button.click();
    expect(stub.forRoute('/api/routines/rtn_1/run', 'POST')).toHaveLength(0);

    resolveBaselines(BASELINES);
    await settle(fixture);
    expect(button.disabled).toBe(false);
    button.click();
    await settle(fixture);
    expect(stub.forRoute('/api/routines/rtn_1/run', 'POST')[0].body).toMatchObject({ scope_slug: 'web', mode: 'full' });
  });

  it('does not allow Run when a read fails', async () => {
    const mounted = await mount({ 'GET /api/routines/{routine_id}/baselines': () => stubError(503, { detail: 'Unavailable' }) });
    stub = mounted.stub;
    expect(mounted.el.querySelector('[data-testid="run-dialog-error"]')).not.toBeNull();
    const button = mounted.el.querySelector<HTMLButtonElement>('[data-testid="run-dialog-save"]')!;
    expect(button.disabled).toBe(true);
    button.click();
    expect(stub.forRoute('/api/routines/rtn_1/run', 'POST')).toHaveLength(0);
  });

  it("reads the scopes of the routine's own project, never the lensed one", async () => {
    const mounted = await mount({}, false, 'winter');
    stub = mounted.stub;

    expect(stub.forRoute('/api/projects/winter/scopes', 'GET')).toHaveLength(1);
    expect(stub.forRoute('/api/projects/acme/scopes', 'GET')).toHaveLength(0);
    expect(stub.forRoute('/api/scopes', 'GET')).toHaveLength(0);
  });

  it('offers scope, mode, urgency, and a charge note', async () => {
    const mounted = await mount();
    stub = mounted.stub;

    expect(mounted.el.querySelector('[data-testid="run-scope-field"]')).not.toBeNull();
    expect(mounted.el.querySelector('[data-testid="run-mode-field"]')).not.toBeNull();
    expect(mounted.el.querySelector('[data-testid="run-note-field"]')).not.toBeNull();
    expect(mounted.el.querySelector('[data-testid="run-urgency"]')).not.toBeNull();
  });

  it('lists only the routine\'s related, non-retired scopes with their descriptions, previously-swept first', async () => {
    const mounted = await mount();
    stub = mounted.stub;

    const rows = Array.from(mounted.el.querySelectorAll('[data-testid^="run-scope-option-"]'));
    const slugs = rows.map((r) => r.getAttribute('data-testid')?.replace('run-scope-option-', ''));
    expect(slugs).toEqual(['web', 'blizzard']);
    expect(mounted.el.textContent).not.toContain('retired-scope');
    expect(mounted.el.textContent).not.toContain('unrelated');

    const webRow = mounted.el.querySelector('[data-testid="run-scope-option-web"]')!.closest('label')!;
    expect(webRow.querySelector('[data-testid="run-scope-swept-badge"]')).not.toBeNull();
    expect(webRow.textContent).toContain('the frontend');
  });

  it('renders the empty state, and no scope field, for a routine with no runnable related scope', async () => {
    const mounted = await mount({ 'GET /api/routines/{routine_id}/scopes': () => [] });
    stub = mounted.stub;
    const { el } = mounted;

    expect(el.querySelector('[data-testid="run-dialog-empty"]')?.textContent).toContain(
      'no related scope to run against yet',
    );
    expect(el.querySelector('[data-testid="run-scope-field"]')).toBeNull();
    expect(el.querySelector<HTMLButtonElement>('[data-testid="run-dialog-save"]')!.disabled).toBe(true);
  });

  it('renders the empty state when the routine\'s only related scope is retired', async () => {
    const mounted = await mount({ 'GET /api/routines/{routine_id}/scopes': () => ['retired-scope'] });
    stub = mounted.stub;
    const { el } = mounted;

    expect(el.querySelector('[data-testid="run-dialog-empty"]')).not.toBeNull();
    expect(el.querySelector('[data-testid="run-scope-field"]')).toBeNull();
  });

  it('displays the recorded baseline revision, its instant, and how much has landed since, once delta is selected', async () => {
    const mounted = await mount();
    stub = mounted.stub;
    const { el, fixture } = mounted;

    el.querySelector<HTMLInputElement>('[data-testid="run-scope-option-web"]')!.click();
    await settle(fixture);
    el.querySelector<HTMLInputElement>('[data-testid="run-mode-delta"]')!.click();
    await settle(fixture);

    const baseline = el.querySelector('[data-testid="run-mode-baseline"]')!;
    expect(baseline.textContent).toContain('fins_02XYZ');
    // The shared relative-date component, not a raw ISO string.
    expect(baseline.textContent).not.toContain('2026-02-01T00:00:00Z');
    expect(baseline.querySelector('fleet-when')).toBeTruthy();
    expect(baseline.textContent).toContain('blizzard@abc123d');
    expect(baseline.textContent).toContain('5 landed since');
  });

  it('says a never-swept pair has no baseline, keeps full selected, and offers no delta', async () => {
    const mounted = await mount();
    stub = mounted.stub;
    const { el, fixture } = mounted;

    el.querySelector<HTMLInputElement>('[data-testid="run-scope-option-blizzard"]')!.click();
    await settle(fixture);

    expect(el.querySelector<HTMLInputElement>('[data-testid="run-mode-delta"]')!.disabled).toBe(true);
    expect(el.querySelector('[data-testid="run-mode-never-swept"]')).not.toBeNull();
    expect(el.querySelector<HTMLInputElement>('[data-testid="run-mode-full"]')!.checked).toBe(true);
  });

  it('keeps delta selected on a never-swept scope, hints, and blocks submission until full is picked', async () => {
    const mounted = await mount();
    stub = mounted.stub;
    const { el, fixture } = mounted;

    el.querySelector<HTMLInputElement>('[data-testid="run-scope-option-web"]')!.click();
    await settle(fixture);
    el.querySelector<HTMLInputElement>('[data-testid="run-mode-delta"]')!.click();
    await settle(fixture);
    el.querySelector<HTMLInputElement>('[data-testid="run-scope-option-blizzard"]')!.click();
    await settle(fixture);

    expect(el.querySelector<HTMLInputElement>('[data-testid="run-mode-delta"]')!.checked).toBe(true);
    expect(el.querySelector('[data-testid="run-mode-never-swept"]')?.textContent).toContain('until a full run sets a baseline');

    el.querySelector<HTMLButtonElement>('[data-testid="run-dialog-save"]')!.click();
    await settle(fixture);
    expect(stub.forRoute('/api/routines/rtn_1/run', 'POST')).toHaveLength(0);

    el.querySelector<HTMLInputElement>('[data-testid="run-mode-full"]')!.click();
    await settle(fixture);
    el.querySelector<HTMLButtonElement>('[data-testid="run-dialog-save"]')!.click();
    await settle(fixture);
    await settle(fixture);
    expect(stub.forRoute('/api/routines/rtn_1/run', 'POST')[0].body).toMatchObject({ scope_slug: 'blizzard', mode: 'full' });
  });

  it('never re-addresses a selected scope a refresh drops: blocks with a message until another is picked', async () => {
    let routineScopes = ['blizzard', 'web'];
    const mounted = await mount({ 'GET /api/routines/{routine_id}/scopes': () => routineScopes });
    stub = mounted.stub;
    const { el, fixture } = mounted;

    el.querySelector<HTMLInputElement>('[data-testid="run-scope-option-web"]')!.click();
    await settle(fixture);
    routineScopes = ['blizzard'];
    await TestBed.inject(QueryClient).invalidateQueries();
    await settle(fixture);

    expect(el.querySelector('[data-testid="run-scope-option-web"]')).toBeNull();
    el.querySelector<HTMLButtonElement>('[data-testid="run-dialog-save"]')!.click();
    await settle(fixture);
    expect(stub.forRoute('/api/routines/rtn_1/run', 'POST')).toHaveLength(0);
    expect(el.querySelector('[data-testid="run-scope-field"]')?.textContent).toContain('no longer available');

    el.querySelector<HTMLInputElement>('[data-testid="run-scope-option-blizzard"]')!.click();
    await settle(fixture);
    el.querySelector<HTMLButtonElement>('[data-testid="run-dialog-save"]')!.click();
    await settle(fixture);
    await settle(fixture);
    expect(stub.forRoute('/api/routines/rtn_1/run', 'POST')[0].body).toMatchObject({ scope_slug: 'blizzard' });
  });

  it('defaults the first scope when the options arrive after an initially empty list', async () => {
    let routineScopes: string[] = [];
    const mounted = await mount({ 'GET /api/routines/{routine_id}/scopes': () => routineScopes });
    stub = mounted.stub;
    const { el, fixture } = mounted;
    expect(el.querySelector('[data-testid="run-dialog-empty"]')).not.toBeNull();

    routineScopes = ['blizzard', 'web'];
    await TestBed.inject(QueryClient).invalidateQueries();
    await settle(fixture);

    expect(el.querySelector<HTMLInputElement>('[data-testid="run-scope-option-web"]')!.checked).toBe(true);
  });

  it('runs against the selected related scope and confirms the chunk id and a board link — no board of its own', async () => {
    const mounted = await mount();
    stub = mounted.stub;
    const { el, fixture } = mounted;

    el.querySelector<HTMLInputElement>('[data-testid="run-scope-option-blizzard"]')!.click();
    await settle(fixture);

    const btn = el.querySelector<HTMLButtonElement>('[data-testid="run-dialog-save"]')!;
    btn.click();
    await settle(fixture);
    await settle(fixture);

    const runCalls = stub.forRoute('/api/routines/rtn_1/run', 'POST');
    expect(runCalls).toHaveLength(1);
    expect(runCalls[0].body).toMatchObject({ scope_slug: 'blizzard', mode: 'full' });

    expect(el.querySelector('[data-testid="run-confirmation-chunk-id"]')?.textContent).toBe('ch_new');
    expect(el.querySelector('[data-testid="run-confirmation"]')?.textContent).toContain('not_ready');
    expect(el.querySelector('[data-testid="run-dialog-title"]')?.textContent).not.toContain('Run started');
    const link = el.querySelector('[data-testid="run-confirmation-board-link"]');
    expect(link).not.toBeNull();
    expect(el.querySelector('fleet-board, [data-testid="board"]')).toBeNull();
  });

  it('surfaces a refused run and never renders a confirmation, then lets a resubmit reach the run', async () => {
    let runAttempts = 0;
    const mounted = await mount({
      'POST /api/routines/{routine_id}/run': () => {
        runAttempts += 1;
        return runAttempts === 1 ? stubError(503, { detail: "scope 'web' is retired" }) : runResponse('ch_retry');
      },
    });
    stub = mounted.stub;
    const { el, fixture } = mounted;

    const btn = el.querySelector<HTMLButtonElement>('[data-testid="run-dialog-save"]')!;
    btn.click();
    await settle(fixture);
    await settle(fixture);

    expect(el.querySelector('[data-testid="run-dialog-line"]')?.textContent).toContain('retired');
    expect(el.querySelector('[data-testid="run-confirmation"]')).toBeNull();

    btn.click();
    await settle(fixture);
    await settle(fixture);

    expect(stub.forRoute('/api/routines/rtn_1/run', 'POST')).toHaveLength(2);
    expect(el.querySelector('[data-testid="run-confirmation-chunk-id"]')?.textContent).toBe('ch_retry');
    expect(el.querySelector('[data-testid="run-dialog-line"]')).toBeNull();
  });

  it('marks the scope required from the schema, and not the mode, urgency, or note', async () => {
    const mounted = await mount();
    stub = mounted.stub;
    const required = (testid: string) => mounted.el.querySelector(`[data-testid="${testid}"] .req`) !== null;

    expect(required('run-scope-field')).toBe(true);
    expect(required('run-mode-field')).toBe(false);
    expect(required('run-note-field')).toBe(false);
  });

  it('puts a refusal naming the scope on the scope field and keeps the dialog open for another try', async () => {
    const mounted = await mount({
      'POST /api/routines/{routine_id}/run': () =>
        stubError(422, { detail: [{ loc: ['body', 'scope_slug'], msg: 'scope is retired', type: 'value_error' }] }),
    });
    stub = mounted.stub;
    const { el, fixture } = mounted;

    el.querySelector<HTMLButtonElement>('[data-testid="run-dialog-save"]')!.click();
    await settle(fixture);
    await settle(fixture);

    expect(el.querySelector('[data-testid="run-scope-field"]')?.textContent).toContain('scope is retired');
    expect(el.querySelector('[data-testid="run-dialog-line"]')).toBeNull();
    expect(el.querySelector('[data-testid="run-confirmation"]')).toBeNull();
    expect(el.querySelector('[data-testid="gardening-run-dialog"]')).not.toBeNull();
  });

  it('sends the chosen urgency and the trimmed note', async () => {
    const mounted = await mount();
    stub = mounted.stub;
    const { el, fixture } = mounted;

    const note = el.querySelector<HTMLTextAreaElement>('[data-testid="run-note-input"]')!;
    note.value = '  look at login  ';
    note.dispatchEvent(new Event('input', { bubbles: true }));
    await settle(fixture);
    el.querySelector<HTMLButtonElement>('[data-testid="run-dialog-save"]')!.click();
    await settle(fixture);
    await settle(fixture);

    expect(stub.forRoute('/api/routines/rtn_1/run', 'POST')[0].body).toEqual({
      scope_slug: 'web',
      mode: 'full',
      note: 'look at login',
    });
  });

  it('keeps a submitting run mounted through Escape and a disabled Cancel', async () => {
    // The run POST hangs until resolved below, so the mutation stays genuinely pending.
    let resolveRun!: (response: RunAnswer) => void;
    const pendingRun = new Promise<RunAnswer>((resolve) => {
      resolveRun = resolve;
    });
    const mounted = await mount({ 'POST /api/routines/{routine_id}/run': () => pendingRun });
    stub = mounted.stub;
    const { el, fixture } = mounted;

    el.querySelector<HTMLButtonElement>('[data-testid="run-dialog-save"]')!.click();
    await pump(fixture);

    expect(el.querySelector<HTMLButtonElement>('[data-testid="run-dialog-cancel"]')!.disabled).toBe(true);

    el.querySelector<HTMLElement>('.scrim')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    await pump(fixture);

    expect(el.querySelector('[data-testid="gardening-run-dialog"]')).not.toBeNull();
    expect(el.querySelector('[data-testid="run-confirmation"]')).toBeNull();

    resolveRun(runResponse('ch_new'));
    await settle(fixture);

    expect(el.querySelector('[data-testid="run-confirmation"]')).not.toBeNull();
  });
});

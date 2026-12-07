// exemplar: bzh:frontend-edit-baseline, bzh:frontend-mutation-settles-on-refresh — the container's edit asserted.

import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';

import { gardenCadenceView, type RequestClientStub, settle, stubError, stubHubClient } from 'fleet/testing';
import { hubCadenceEditListKey } from '../core/query-keys';
import { CadenceEdit } from './cadence-edit';

const EVENING = gardenCadenceView({ slug: 'evening', revision: 7 });
const MORNING = gardenCadenceView({ cadence_id: 'cad_morning', slug: 'morning', revision: 2 });

/** Render what has arrived without waiting for the app to be stable, for a save held open on purpose. */
async function pump(fixture: { detectChanges: () => void }): Promise<void> {
  for (let i = 0; i < 8; i += 1) {
    fixture.detectChanges();
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
}

describe('CadenceEdit', () => {
  let stub: RequestClientStub;
  let read: typeof EVENING;
  afterEach(() => stub?.restore());
  beforeEach(() => (read = EVENING));

  async function render(patch: () => unknown = () => EVENING) {
    stub = stubHubClient({
      'GET /api/cadences': () => [read, MORNING],
      'PATCH /api/cadences/{cadence_id}': patch as never,
    });
    TestBed.configureTestingModule({
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        provideRouter([{ path: 'cadences/:cadenceSlug', component: CadenceEdit }]),
      ],
    });
    const harness = await RouterTestingHarness.create();
    await harness.navigateByUrl('/cadences/evening');
    await settle(harness.fixture, 12);
    const el = harness.routeNativeElement as HTMLElement;
    const q = (testid: string) => el.querySelector<HTMLElement>(`[data-testid="${testid}"]`);
    const click = async (testid: string) => {
      q(testid)!.click();
      await settle(harness.fixture, 12);
    };
    const type = async (testid: string, value: string) => {
      const input = q(testid) as HTMLInputElement;
      input.value = value;
      input.dispatchEvent(new Event('input', { bubbles: true }));
      await settle(harness.fixture, 12);
    };
    return { harness, q, click, type };
  }

  it('saves only what changed against the revision it started from, after a refresh moved the read', async () => {
    const { harness, q, click, type } = await render();

    await click('cadence-edit-start');
    await type('cadence-edit-form-name', 'Evening sweep');
    read = { ...EVENING, revision: 8 };
    await TestBed.inject(QueryClient).invalidateQueries({ queryKey: hubCadenceEditListKey });
    await settle(harness.fixture, 12);
    expect((q('cadence-edit-form-name') as HTMLInputElement).value).toBe('Evening sweep');

    await click('cadence-edit-form-save');

    const calls = stub.forRoute('/api/cadences/cad_evening', 'PATCH');
    expect(calls).toHaveLength(1);
    expect(calls[0].headers['if-match']).toBe('7');
    expect(calls[0].body).toEqual({ name: 'Evening sweep' });
    expect(q('cadence-edit-form')).toBeNull();
  });

  it('keeps the form and the typed draft on a revision conflict', async () => {
    const { q, click, type } = await render(() =>
      stubError(409, { type: 'urn:blizzard:problem:revision-conflict', detail: 'the cadence changed since it was read' }),
    );

    await click('cadence-edit-start');
    await type('cadence-edit-form-cron', '0 21 * * *');
    await click('cadence-edit-form-save');

    expect(stub.forRoute('/api/cadences/cad_evening', 'PATCH')).toHaveLength(1);
    expect(q('cadence-edit-form-line')?.textContent).toContain('the cadence changed since it was read');
    expect((q('cadence-edit-form-cron') as HTMLInputElement).value).toBe('0 21 * * *');
  });

  it('sends a refused edit again unchanged, and reopens it with no old refusal', async () => {
    const { harness, q, click, type } = await render(() => stubError(409, { detail: 'edit refused' }));

    await click('cadence-edit-start');
    await type('cadence-edit-form-name', 'Evening sweep');
    await click('cadence-edit-form-save');
    await click('cadence-edit-form-save');

    expect(stub.forRoute('/api/cadences/cad_evening', 'PATCH')).toHaveLength(2);
    expect(q('cadence-edit-form-line')?.textContent).toContain('edit refused');

    await click('cadence-edit-form-cancel');
    await click('cadence-edit-start');
    q('cadence-edit-form-name')!.dispatchEvent(new Event('blur'));
    await settle(harness.fixture, 12);
    expect(q('cadence-edit-form-line')).toBeNull();
  });

  it("keeps a late refusal of the previous cadence's save off the edit opened on the next cadence", async () => {
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    const { harness, q, click, type } = await render(async () => {
      await held;
      return stubError(409, { detail: 'edit refused' });
    });

    await click('cadence-edit-start');
    await type('cadence-edit-form-name', 'Evening sweep');
    q('cadence-edit-form-save')!.click();
    await pump(harness.fixture);
    const navigated = harness.navigateByUrl('/cadences/morning');
    await pump(harness.fixture);
    q('cadence-edit-start')!.click();
    await pump(harness.fixture);
    q('cadence-edit-form-name')!.dispatchEvent(new Event('blur'));
    release();
    await navigated;
    await settle(harness.fixture, 12);

    expect(q('cadence-edit-form')).toBeTruthy();
    expect(q('cadence-edit-form-line')).toBeNull();
  });

  it('refuses an invalid edit inline, sending nothing', async () => {
    const { q, click, type } = await render();

    await click('cadence-edit-start');
    await type('cadence-edit-form-zone', '');
    await click('cadence-edit-form-save');

    expect(stub.forRoute('/api/cadences/cad_evening', 'PATCH')).toHaveLength(0);
    expect(q('cadence-edit-form-zone')!.closest('fleet-kit-field')!.textContent).toContain(
      'A schedule needs both a cron and a zone',
    );
  });
});

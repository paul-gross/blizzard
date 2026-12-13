import { Component, provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter, Router, RouterOutlet } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { ViewportService } from 'fleet/viewport';
import { forgeDetail, OPERATOR_ME_RESPONSE, type RequestClientStub, settle, stubError, stubHubClient } from 'fleet/testing';

import { HUB_PROJECT_FILTER } from '../../core/project-filter';
import { ForgeDetailPage } from './forge-detail';

@Component({ selector: 'app-test-forge-detail-host', imports: [RouterOutlet], template: '<router-outlet />' })
class TestForgeDetailHost {}

const refuse = (status: number, body: object): never => stubError(status, body) as never;

/** Render what has arrived without waiting for the app to be stable, for a save held open on purpose. */
async function pump(fixture: { detectChanges: () => void }): Promise<void> {
  for (let i = 0; i < 8; i += 1) {
    fixture.detectChanges();
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
}

describe('ForgeDetailPage', () => {
  let stub: RequestClientStub;
  afterEach(() => {
    stub?.restore();
    document.body.innerHTML = '';
  });

  async function render(opts: { read: (forge: string) => ReturnType<typeof forgeDetail>; patch?: () => unknown }) {
    stub = stubHubClient({
      'GET /api/me': () => ({ ...OPERATOR_ME_RESPONSE, permissions: ['config:edit'] }),
      'GET /api/forges/{forge}': (_request: unknown, params: { forge: string }) => opts.read(params.forge),
      'PATCH /api/forges/{forge}': (opts.patch ?? (() => opts.read('frg_g'))) as never,
      'POST /api/forges/{forge}/retire': () => forgeDetail({ retired: true, revision: 9 }),
      'POST /api/forges/{forge}/enable': () => forgeDetail({ revision: 9 }),
      'GET /api/config/changes': (() => ({ changes: [], next_cursor: null })) as never,
    } as never);
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    await TestBed.configureTestingModule({
      imports: [TestForgeDetailHost],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(queryClient),
        provideRouter([{ path: 'setup/forges/:key', component: ForgeDetailPage }]),
        { provide: HUB_PROJECT_FILTER, useValue: signal('acme').asReadonly() },
      ],
    }).compileComponents();
    TestBed.inject(ViewportService).setOverride('desktop');
    const fixture = TestBed.createComponent(TestForgeDetailHost);
    document.body.appendChild(fixture.nativeElement);
    await TestBed.inject(Router).navigateByUrl('/setup/forges/frg_g');
    await settle(fixture, 12);
    const q = <E extends HTMLElement>(id: string) => document.querySelector<E>(`[data-testid="${id}"]`);
    const click = async (id: string) => {
      q(id)!.click();
      await settle(fixture, 12);
    };
    const type = async (id: string, value: string) => {
      const input = q<HTMLInputElement>(id)!;
      input.value = value;
      input.dispatchEvent(new Event('input', { bubbles: true }));
      await settle(fixture, 12);
    };
    const refetch = async () => {
      await queryClient.invalidateQueries();
      await settle(fixture, 12);
    };
    return { fixture, q, click, type, refetch };
  }

  it('hides the kind, marks slug, name, and API base, and holds Save with no change', async () => {
    const { click, q } = await render({ read: () => forgeDetail({ revision: 2 }) });
    await click('admin-forge-edit');
    expect(q('admin-forge-edit-field-kind')).toBeNull();
    expect(document.querySelectorAll('[data-testid="admin-forge-edit-dialog"] fleet-kit-field .req').length).toBe(3);
    expect(q<HTMLButtonElement>('kit-form-save')!.disabled).toBe(true);
  });

  it('sends the sparse body against the baseline revision after a refetch bumped it', async () => {
    let revision = 2;
    const { click, type, refetch } = await render({ read: () => forgeDetail({ revision }) });
    await click('admin-forge-edit');
    await type('admin-forge-edit-field-name', 'Enterprise');
    revision = 5;
    await refetch();
    await click('kit-form-save');
    const calls = stub.forRoute('/api/forges/frg_g', 'PATCH');
    expect(calls).toHaveLength(1);
    expect(calls[0].headers['if-match']).toBe('2');
    expect(calls[0].body).toEqual({ name: 'Enterprise' });
  });

  it('keeps the draft on a revision conflict on the form line, sends once, and the next edit sends the settled revision', async () => {
    let revision = 2;
    let conflict = true;
    const { click, type, q } = await render({
      read: () => forgeDetail({ revision }),
      patch: () =>
        conflict
          ? refuse(409, { type: 'urn:blizzard:problem:forge-revision-conflict', detail: { code: 'revision_conflict', current: 3, message: 'the forge changed since it was read' } })
          : forgeDetail({ revision: 4 }),
    });
    await click('admin-forge-edit');
    await type('admin-forge-edit-field-webBase', 'https://code.example.test');
    revision = 3;
    await click('kit-form-save');
    expect(stub.forRoute('/api/forges/frg_g', 'PATCH')).toHaveLength(1);
    expect(q('kit-form-line')?.textContent).toContain('the forge changed since it was read');
    expect(q<HTMLInputElement>('admin-forge-edit-field-webBase')!.value).toBe('https://code.example.test');

    conflict = false;
    await click('kit-form-cancel');
    expect(q('admin-forge-edit-dialog')).toBeNull();
    await click('admin-forge-edit');
    await type('admin-forge-edit-field-webBase', 'https://code.example.test');
    await click('kit-form-save');
    const calls = stub.forRoute('/api/forges/frg_g', 'PATCH');
    expect(calls).toHaveLength(2);
    expect(calls[1].headers['if-match']).toBe('3');
    expect(q('admin-forge-edit-dialog')).toBeNull();
  });

  it('sends a refused edit again unchanged, and reopens Edit with no old refusal', async () => {
    const { fixture, click, type, q } = await render({
      read: () => forgeDetail({ revision: 2 }),
      patch: () => refuse(409, { detail: 'edit refused' }),
    });
    await click('admin-forge-edit');
    await type('admin-forge-edit-field-name', 'Enterprise');
    await click('kit-form-save');
    expect(q('kit-form-line')?.textContent).toContain('edit refused');
    await click('kit-form-save');
    expect(stub.forRoute('/api/forges/frg_g', 'PATCH')).toHaveLength(2);
    expect(q('kit-form-line')?.textContent).toContain('edit refused');

    await click('kit-form-cancel');
    await click('admin-forge-edit');
    q('admin-forge-edit-field-name')!.dispatchEvent(new Event('blur'));
    await settle(fixture, 12);
    expect(q('kit-form-line')).toBeNull();
  });

  it('keeps a late refusal of the previous forge\'s save off the edit opened on the next forge', async () => {
    let release!: (value: unknown) => void;
    const { fixture, click, type, q } = await render({
      read: (forge) => forgeDetail({ forge_id: forge, revision: 2 }),
      patch: () => new Promise((resolve) => (release = resolve)),
    });
    await click('admin-forge-edit');
    await type('admin-forge-edit-field-name', 'Enterprise');
    q('kit-form-save')!.click();
    await pump(fixture);
    await TestBed.inject(Router).navigateByUrl('/setup/forges/frg_h');
    await pump(fixture);
    q('admin-forge-edit')!.click();
    await pump(fixture);
    q('admin-forge-edit-field-name')!.dispatchEvent(new Event('blur'));
    release(refuse(409, { detail: 'edit refused' }));
    await settle(fixture, 12);
    expect(q('admin-forge-edit-dialog')).not.toBeNull();
    expect(q('kit-form-line')).toBeNull();
  });

  it('shows the default timeout and delays, sends a stated pair, and holds Save on an invalid delay', async () => {
    const { click, type, q } = await render({ read: () => forgeDetail({ revision: 2 }) });
    const panel = document.body.textContent ?? '';
    expect(panel).toContain('30 s (default)');
    expect(panel).toContain('1, 3 s (default)');
    await click('admin-forge-edit');
    await type('admin-forge-edit-field-retryDelays', '1,-3');
    await click('kit-form-save');
    expect(stub.forRoute('/api/forges/frg_g', 'PATCH')).toHaveLength(0);
    await type('admin-forge-edit-field-attemptTimeout', '12');
    await type('admin-forge-edit-field-retryDelays', 'none');
    await click('kit-form-save');
    const calls = stub.forRoute('/api/forges/frg_g', 'PATCH');
    expect(calls).toHaveLength(1);
    expect(calls[0].body).toEqual({ attempt_timeout_seconds: 12, retry_delays_seconds: [] });
    expect(q('admin-forge-edit-dialog')).toBeNull();
  });

  it('shows a stated timeout and no retry, and clears both to null', async () => {
    const { click, type } = await render({ read: () => forgeDetail({ revision: 2, attempt_timeout_seconds: 12, retry_delays_seconds: [] }) });
    expect(document.body.textContent).toContain('12 s');
    await click('admin-forge-edit');
    await type('admin-forge-edit-field-attemptTimeout', '');
    await type('admin-forge-edit-field-retryDelays', '');
    await click('kit-form-save');
    expect(stub.forRoute('/api/forges/frg_g', 'PATCH')[0].body).toEqual({ attempt_timeout_seconds: null, retry_delays_seconds: null });
  });

  it('retires against the current revision', async () => {
    const { click } = await render({ read: () => forgeDetail({ revision: 2 }) });
    await click('admin-forge-retire');
    const [call] = stub.forRoute('/api/forges/frg_g/retire', 'POST');
    expect(call.headers['if-match']).toBe('2');
  });
});

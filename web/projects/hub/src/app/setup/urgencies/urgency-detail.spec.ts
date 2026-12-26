import { provideZonelessChangeDetection } from '@angular/core';
import { vi } from 'vitest';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { ViewportService } from 'fleet/viewport';
import { TAB_TENANT_KEY } from '../../core/auth/tenant-context';
import { configChangesPage, OPERATOR_ME_RESPONSE, settle, stubError, stubHubClient, type RequestClientStub, type StubDetailBody, type StubHttpError } from 'fleet/testing';
import { UrgencyDetail } from './urgency-detail';
import { hubConfigRecordKey, hubUrgencyIconKey } from '../../core/query-keys';

const urgency = { urgency_id: 'u', slug: 'soon', name: 'Soon', color: 'red', emoji: null, icon: null, retired: false, default: false, revision: 7, open_chunks: 0, place: 0, created_at: '2026-01-01T00:00:00Z', created_by: 'u', retire_refusal: null };
describe('UrgencyDetail writes', () => {
  let stub: RequestClientStub;
  afterEach(() => { stub?.restore(); localStorage.clear(); });
  async function open(retired = false, refuse = false, held?: Promise<typeof urgency | StubHttpError<number, StubDetailBody>>, emoji: string | null = null) {
    stub = stubHubClient({
      'GET /api/me': () => ({ ...OPERATOR_ME_RESPONSE, permissions: ['config:edit', 'chunk:control'] }),
      'GET /api/urgencies': () => ({ urgencies: [urgency] }),
      'GET /api/urgencies/{key}': (_request, { key }) => ({ ...urgency, urgency_id: key, retired, emoji }),
      'GET /api/config/changes': () => configChangesPage(),
      'PATCH /api/urgencies/{key}': () => held ?? (refuse ? stubError(409, { detail: 'stale edit' }) : urgency),
      'POST /api/urgencies/{key}/enable': () => refuse ? stubError(409, { detail: 'enable refused' }) : urgency,
      'POST /api/urgencies/{key}/retire': () => ({ ...urgency, retired: true, moved_chunks: 0 }),
    });
    TestBed.configureTestingModule({ providers: [provideZonelessChangeDetection(), provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })), provideRouter([{ path: 'setup/urgencies/:key', component: UrgencyDetail }])] });
    TestBed.inject(ViewportService).setOverride('desktop');
    const harness = await RouterTestingHarness.create();
    await harness.navigateByUrl('/setup/urgencies/u');
    await settle(harness.fixture);
    return harness;
  }
  it('edits with the shown revision and surfaces a refusal', async () => {
    const harness = await open(false, true);
    (harness.routeNativeElement as HTMLElement).querySelector<HTMLElement>('[data-testid="admin-urgency-edit"]')!.click();
    await settle(harness.fixture);
    TestBed.inject(QueryClient).setQueryData(hubConfigRecordKey('urgencies', 'u'), { ...urgency, revision: 8 });
    await settle(harness.fixture);
    const input = document.querySelector<HTMLInputElement>('[data-testid="admin-urgency-edit-field-name"]')!;
    input.value = 'Later'; input.dispatchEvent(new Event('input'));
    await settle(harness.fixture);
    document.querySelector<HTMLElement>('[data-testid="kit-form-save"]')!.click();
    await settle(harness.fixture);
    expect(stub.forRoute('/api/urgencies/u', 'PATCH')[0]).toMatchObject({ headers: { 'if-match': '7' }, body: { name: 'Later' } });
    expect(document.body.textContent).toContain('stale edit');
  });
  it('sends a refused edit again unchanged, and reopens Edit with no old refusal', async () => {
    const harness = await open(false, true);
    const startEdit = async () => {
      (harness.routeNativeElement as HTMLElement).querySelector<HTMLElement>('[data-testid="admin-urgency-edit"]')!.click();
      await settle(harness.fixture);
    };
    await startEdit();
    const input = document.querySelector<HTMLInputElement>('[data-testid="admin-urgency-edit-field-name"]')!;
    input.value = 'Later'; input.dispatchEvent(new Event('input'));
    await settle(harness.fixture);
    const save = () => document.querySelector<HTMLElement>('[data-testid="kit-form-save"]')!;
    save().click(); await settle(harness.fixture);
    expect(document.body.textContent).toContain('stale edit');
    save().click(); await settle(harness.fixture);
    expect(stub.forRoute('/api/urgencies/u', 'PATCH')).toHaveLength(2);
    expect(document.body.textContent).toContain('stale edit');

    document.querySelector<HTMLElement>('[data-testid="kit-form-cancel"]')!.click(); await settle(harness.fixture);
    await startEdit();
    document.querySelector<HTMLInputElement>('[data-testid="admin-urgency-edit-field-name"]')!.dispatchEvent(new Event('blur'));
    await settle(harness.fixture);
    expect(document.body.textContent).not.toContain('stale edit');
  });
  it.each(['/', '/🔥'])('shows the stored %s mark as text and saves a name-only edit', async (mark) => {
    const harness = await open(false, false, undefined, mark);
    (harness.routeNativeElement as HTMLElement).querySelector<HTMLElement>('[data-testid="admin-urgency-edit"]')!.click();
    await settle(harness.fixture);
    expect(document.querySelector<HTMLInputElement>('[data-testid="admin-urgency-edit-field-mark"]')?.value).toBe(mark);
    expect(document.querySelector('img[alt="Selected mark"]')).toBeNull();
    const name = document.querySelector<HTMLInputElement>('[data-testid="admin-urgency-edit-field-name"]')!;
    name.value = 'Later'; name.dispatchEvent(new Event('input'));
    await settle(harness.fixture);
    document.querySelector<HTMLElement>('[data-testid="kit-form-save"]')!.click();
    await settle(harness.fixture);
    expect(stub.forRoute('/api/urgencies/u', 'PATCH')[0].body).toEqual({ name: 'Later' });
  });
  it('holds save, cancel and dismissal until the edit settles', async () => {
    let release!: (value: typeof urgency) => void;
    const held = new Promise<typeof urgency>((resolve) => { release = resolve; });
    const harness = await open(false, false, held);
    (harness.routeNativeElement as HTMLElement).querySelector<HTMLElement>('[data-testid="admin-urgency-edit"]')!.click();
    await settle(harness.fixture);
    const input = document.querySelector<HTMLInputElement>('[data-testid="admin-urgency-edit-field-name"]')!;
    input.value = 'Later'; input.dispatchEvent(new Event('input'));
    await settle(harness.fixture);
    const save = document.querySelector<HTMLButtonElement>('[data-testid="kit-form-save"]')!;
    const cancel = document.querySelector<HTMLButtonElement>('[data-testid="kit-form-cancel"]')!;
    save.click();
    await vi.waitFor(() => { harness.fixture.detectChanges(); expect(stub.forRoute('/api/urgencies/u', 'PATCH')).toHaveLength(1); expect(save.disabled).toBe(true); });
    expect(cancel.disabled).toBe(true);
    save.click(); cancel.click();
    const dialog = document.querySelector<HTMLElement>('[data-testid="admin-urgency-edit-dialog"]')!;
    dialog.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    dialog.parentElement!.click();
    harness.fixture.detectChanges();
    expect(document.querySelector('[data-testid="admin-urgency-edit-dialog"]')).not.toBeNull();
    expect(stub.forRoute('/api/urgencies/u', 'PATCH')).toHaveLength(1);
    release(urgency);
    await vi.waitFor(async () => { await settle(harness.fixture); expect(document.querySelector('[data-testid="admin-urgency-edit-dialog"]')).toBeNull(); });
  });
  it.each(['succeeds', 'is refused'])('leaves another urgency\'s edit alone when the save it navigated away from %s', async (answer) => {
    let release!: (value: typeof urgency | StubHttpError<number, StubDetailBody>) => void;
    const held = new Promise<typeof urgency | StubHttpError<number, StubDetailBody>>((resolve) => { release = resolve; });
    const harness = await open(false, false, held);
    const startEdit = async () => {
      (harness.routeNativeElement as HTMLElement).querySelector<HTMLElement>('[data-testid="admin-urgency-edit"]')!.click();
      await settle(harness.fixture);
    };
    const name = () => document.querySelector<HTMLInputElement>('[data-testid="admin-urgency-edit-field-name"]')!;
    await startEdit();
    name().value = 'Later'; name().dispatchEvent(new Event('input'));
    await settle(harness.fixture);
    document.querySelector<HTMLElement>('[data-testid="kit-form-save"]')!.click();
    await vi.waitFor(() => { harness.fixture.detectChanges(); expect(stub.forRoute('/api/urgencies/u', 'PATCH')).toHaveLength(1); });
    void harness.navigateByUrl('/setup/urgencies/v');
    await vi.waitFor(() => { harness.fixture.detectChanges(); expect(document.querySelector('[data-testid="admin-urgency-edit-dialog"]')).toBeNull(); expect(stub.forRoute('/api/urgencies/v', 'GET')).toHaveLength(1); });
    await vi.waitFor(() => { harness.fixture.detectChanges(); expect((harness.routeNativeElement as HTMLElement).querySelector<HTMLButtonElement>('[data-testid="admin-urgency-edit"]')?.disabled).toBe(false); });
    (harness.routeNativeElement as HTMLElement).querySelector<HTMLElement>('[data-testid="admin-urgency-edit"]')!.click();
    harness.fixture.detectChanges();
    release(answer === 'succeeds' ? urgency : stubError(409, { detail: 'stale edit' }));
    await settle(harness.fixture);
    expect(document.querySelector('[data-testid="admin-urgency-edit-dialog"]')).not.toBeNull();
    expect(name().value).toBe('Soon');
    // A form line shows only once the form is touched.
    name().dispatchEvent(new Event('blur'));
    await settle(harness.fixture);
    expect(document.body.textContent).not.toContain('stale edit');
  });
  it('enables using the shown revision and surfaces a refusal', async () => {
    const harness = await open(true, true);
    (harness.routeNativeElement as HTMLElement).querySelector<HTMLElement>('[data-testid="admin-urgency-enable"]')!.click();
    await settle(harness.fixture);
    expect(stub.forRoute('/api/urgencies/u/enable', 'POST')[0].headers['if-match']).toBe('7');
    expect(harness.routeNativeElement?.textContent).toContain('enable refused');
  });
  it('confirms retirement even when no chunks need moving', async () => {
    const harness = await open();
    (harness.routeNativeElement as HTMLElement).querySelector<HTMLElement>('[data-testid="admin-urgency-retire"]')!.click();
    await settle(harness.fixture);
    expect(stub.forRoute('/api/urgencies/u/retire', 'POST')).toHaveLength(0);
    expect(document.querySelector('[data-testid="admin-urgency-retire-dialog"]')?.textContent).toContain('0 open chunks');
  });
});

describe('UrgencyDetail image mark', () => {
  const imaged = { ...urgency, icon: { digest: 'abc', media_type: 'image/png' } };
  const bytes = '\x89PNG\r\n\x1a\nbytes';
  const dataUrl = `data:image/png;base64,${btoa(bytes)}`;
  let stub: RequestClientStub;
  afterEach(() => { stub?.restore(); localStorage.clear(); sessionStorage.clear(); });
  async function edit(change: () => void) {
    stub = stubHubClient({
      'GET /api/me': () => ({ ...OPERATOR_ME_RESPONSE, permissions: ['config:edit', 'chunk:control'] }),
      'GET /api/urgencies': () => ({ urgencies: [imaged] }),
      'GET /api/urgencies/{key}': () => imaged,
      'GET /api/config/changes': () => configChangesPage(),
      'PATCH /api/urgencies/{key}': () => imaged,
    });
    sessionStorage.setItem(TAB_TENANT_KEY, 'ten_a');
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(hubUrgencyIconKey('ten_a', 'u', 'abc'), new Blob([Uint8Array.from(bytes, (char) => char.charCodeAt(0))], { type: 'image/png' }));
    TestBed.configureTestingModule({ providers: [provideZonelessChangeDetection(), provideTanStackQuery(client), provideRouter([{ path: 'setup/urgencies/:key', component: UrgencyDetail }])] });
    TestBed.inject(ViewportService).setOverride('desktop');
    const harness = await RouterTestingHarness.create();
    await harness.navigateByUrl('/setup/urgencies/u');
    await vi.waitFor(async () => {
      await settle(harness.fixture);
      expect((harness.routeNativeElement as HTMLElement).querySelector<HTMLButtonElement>('[data-testid="admin-urgency-edit"]')?.disabled).toBe(false);
    });
    (harness.routeNativeElement as HTMLElement).querySelector<HTMLElement>('[data-testid="admin-urgency-edit"]')!.click();
    await settle(harness.fixture);
    expect(document.querySelector('img[alt="Selected mark"]')?.getAttribute('src')).toBe(dataUrl);
    change();
    await settle(harness.fixture);
    document.querySelector<HTMLElement>('[data-testid="kit-form-save"]')!.click();
    await settle(harness.fixture);
    return stub.forRoute('/api/urgencies/u', 'PATCH')[0]?.body;
  }

  async function mountWithBlob(blob: Blob) {
    stub = stubHubClient({
      'GET /api/me': () => ({ ...OPERATOR_ME_RESPONSE, permissions: ['config:edit', 'chunk:control'] }),
      'GET /api/urgencies': () => ({ urgencies: [imaged] }),
      'GET /api/urgencies/{key}': () => imaged,
      'GET /api/config/changes': () => configChangesPage(),
      'PATCH /api/urgencies/{key}': () => imaged,
    });
    sessionStorage.setItem(TAB_TENANT_KEY, 'ten_a');
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(hubUrgencyIconKey('ten_a', 'u', 'abc'), blob);
    TestBed.configureTestingModule({ providers: [provideZonelessChangeDetection(), provideTanStackQuery(client), provideRouter([{ path: 'setup/urgencies/:key', component: UrgencyDetail }])] });
    TestBed.inject(ViewportService).setOverride('desktop');
    const harness = await RouterTestingHarness.create();
    await harness.navigateByUrl('/setup/urgencies/u');
    await settle(harness.fixture);
    return { harness, client };
  }

  it('holds edit while image conversion is loading and opens with the image baseline once ready', async () => {
    let resolve!: (value: ArrayBuffer) => void;
    const pending = new Promise<ArrayBuffer>((done) => { resolve = done; });
    const blob = new Blob([Uint8Array.from(bytes, (char) => char.charCodeAt(0))], { type: 'image/png' });
    vi.spyOn(blob, 'arrayBuffer').mockReturnValue(pending);
    const { harness } = await mountWithBlob(blob);
    expect((harness.routeNativeElement as HTMLElement).querySelector('[data-testid="admin-urgency-edit"]')).toBeNull();
    expect(document.querySelector('[data-testid="admin-urgency-edit-dialog"]')).toBeNull();
    resolve(Uint8Array.from(bytes, (char) => char.charCodeAt(0)).buffer);
    await vi.waitFor(async () => { await settle(harness.fixture); expect((harness.routeNativeElement as HTMLElement).querySelector('[data-testid="admin-urgency-edit"]')).not.toBeNull(); });
    (harness.routeNativeElement as HTMLElement).querySelector<HTMLElement>('[data-testid="admin-urgency-edit"]')!.click(); await settle(harness.fixture);
    expect(document.querySelector('img[alt="Selected mark"]')?.getAttribute('src')).toBe(dataUrl);
  });

  it('shows an image conversion failure and never offers an empty mark for edit', async () => {
    const blob = new Blob([Uint8Array.from(bytes, (char) => char.charCodeAt(0))], { type: 'image/png' });
    vi.spyOn(blob, 'arrayBuffer').mockRejectedValue(new Error('unreadable'));
    const { harness } = await mountWithBlob(blob);
    await vi.waitFor(async () => { await settle(harness.fixture); expect(harness.routeNativeElement?.textContent).toContain('Could not load the urgency image'); });
    expect((harness.routeNativeElement as HTMLElement).querySelector('[data-testid="admin-urgency-edit"]')).toBeNull();
    expect(document.querySelector('[data-testid="admin-urgency-edit-dialog"]')).toBeNull();
    expect(stub.forRoute('/api/urgencies/u', 'PATCH')).toHaveLength(0);
  });

  it('shows an image fetch failure after retries and never offers edit', async () => {
    stub = stubHubClient({
      'GET /api/me': () => ({ ...OPERATOR_ME_RESPONSE, permissions: ['config:edit', 'chunk:control'] }),
      'GET /api/urgencies': () => ({ urgencies: [imaged] }),
      'GET /api/urgencies/{key}': () => imaged,
      'GET /api/urgencies/{key}/icon': () => stubError(503, { detail: 'unavailable' }),
      'GET /api/config/changes': () => configChangesPage(),
    });
    sessionStorage.setItem(TAB_TENANT_KEY, 'ten_a');
    const client = new QueryClient({ defaultOptions: { queries: { retry: 1, retryDelay: 0 } } });
    TestBed.configureTestingModule({ providers: [provideZonelessChangeDetection(), provideTanStackQuery(client), provideRouter([{ path: 'setup/urgencies/:key', component: UrgencyDetail }])] });
    TestBed.inject(ViewportService).setOverride('desktop');
    const harness = await RouterTestingHarness.create();
    await harness.navigateByUrl('/setup/urgencies/u');
    await vi.waitFor(async () => {
      await settle(harness.fixture);
      expect(harness.routeNativeElement?.textContent).toContain('Could not load the urgency image');
    });
    expect(stub.forRoute('/api/urgencies/u/icon')).toHaveLength(2);
    expect((harness.routeNativeElement as HTMLElement).querySelector('[data-testid="admin-urgency-edit"]')).toBeNull();
    expect(document.querySelector('[data-testid="admin-urgency-edit-dialog"]')).toBeNull();
  });

  it('does not let a prior digest conversion unlock a newer icon', async () => {
    let resolve!: (value: ArrayBuffer) => void;
    const pending = new Promise<ArrayBuffer>((done) => { resolve = done; });
    const oldBlob = new Blob([Uint8Array.from(bytes, (char) => char.charCodeAt(0))], { type: 'image/png' });
    vi.spyOn(oldBlob, 'arrayBuffer').mockReturnValue(pending);
    const { harness, client } = await mountWithBlob(oldBlob);
    const nextBlob = new Blob(['new'], { type: 'image/png' });
    let resolveNext!: (value: ArrayBuffer) => void;
    vi.spyOn(nextBlob, 'arrayBuffer').mockReturnValue(new Promise<ArrayBuffer>((done) => { resolveNext = done; }));
    client.setQueryData(hubUrgencyIconKey('ten_a', 'u', 'next'), nextBlob);
    client.setQueryData(hubConfigRecordKey('urgencies', 'u'), { ...imaged, revision: 8, icon: { ...imaged.icon, digest: 'next' } });
    await settle(harness.fixture);
    resolve(Uint8Array.from(bytes, (char) => char.charCodeAt(0)).buffer); await settle(harness.fixture);
    expect((harness.routeNativeElement as HTMLElement).querySelector('[data-testid="admin-urgency-edit"]')).toBeNull();
    resolveNext(new TextEncoder().encode('new').buffer);
    await vi.waitFor(async () => { await settle(harness.fixture); expect((harness.routeNativeElement as HTMLElement).querySelector('[data-testid="admin-urgency-edit"]')).not.toBeNull(); });
    (harness.routeNativeElement as HTMLElement).querySelector<HTMLElement>('[data-testid="admin-urgency-edit"]')!.click(); await settle(harness.fixture);
    expect(document.querySelector('img[alt="Selected mark"]')?.getAttribute('src')).toBe(`data:image/png;base64,${btoa('new')}`);
  });

  it.each(['loading', 'error'] as const)('keeps an open image edit saveable when a later icon is %s', async (state) => {
    const { harness, client } = await mountWithBlob(new Blob([Uint8Array.from(bytes, (char) => char.charCodeAt(0))], { type: 'image/png' }));
    await vi.waitFor(async () => { await settle(harness.fixture); expect((harness.routeNativeElement as HTMLElement).querySelector('[data-testid="admin-urgency-edit"]')).not.toBeNull(); });
    (harness.routeNativeElement as HTMLElement).querySelector<HTMLElement>('[data-testid="admin-urgency-edit"]')!.click();
    await settle(harness.fixture);
    const input = document.querySelector<HTMLInputElement>('[data-testid="admin-urgency-edit-field-name"]')!;
    input.value = 'Later'; input.dispatchEvent(new Event('input')); await settle(harness.fixture);
    const nextBlob = new Blob(['new'], { type: 'image/png' });
    let reject!: (reason: Error) => void;
    const pending = new Promise<ArrayBuffer>((_, rejectRead) => { reject = rejectRead; });
    vi.spyOn(nextBlob, 'arrayBuffer').mockReturnValue(pending);
    client.setQueryData(hubUrgencyIconKey('ten_a', 'u', 'next'), nextBlob);
    client.setQueryData(hubConfigRecordKey('urgencies', 'u'), { ...imaged, revision: 8, icon: { ...imaged.icon, digest: 'next' } });
    await settle(harness.fixture);
    if (state === 'error') {
      reject(new Error('failed'));
      await vi.waitFor(async () => { await settle(harness.fixture); expect(harness.routeNativeElement?.textContent).toContain('Could not load the urgency image'); });
    }
    expect(document.querySelector('[data-testid="admin-urgency-edit-dialog"]')).not.toBeNull();
    expect(document.querySelector<HTMLInputElement>('[data-testid="admin-urgency-edit-field-name"]')?.value).toBe('Later');
    expect(document.querySelector('img[alt="Selected mark"]')?.getAttribute('src')).toBe(dataUrl);
    document.querySelector<HTMLElement>('[data-testid="kit-form-save"]')!.click();
    await settle(harness.fixture);
    expect(stub.forRoute('/api/urgencies/u', 'PATCH')[0]).toMatchObject({ headers: { 'if-match': '7' }, body: { name: 'Later' } });
  });

  it('shows the shared icon as the previous data URL and saves a name-only edit without a mark', async () => {
    const body = await edit(() => {
      const input = document.querySelector<HTMLInputElement>('[data-testid="admin-urgency-edit-field-name"]')!;
      input.value = 'Later'; input.dispatchEvent(new Event('input'));
    });
    expect(body).toEqual({ name: 'Later' });
  });

  it('clears the image mark', async () => {
    const body = await edit(() => document.querySelector<HTMLElement>('[data-testid="admin-urgency-edit-field-mark-clear"]')!.click());
    expect(body).toEqual({ emoji: null, icon: null });
  });
});

describe('UrgencyDetail make default', () => {
  let stub: RequestClientStub;
  afterEach(() => { stub?.restore(); localStorage.clear(); });
  const other = { ...urgency, urgency_id: 'd', slug: 'now', name: 'Now', default: true };
  const saved = { default_urgency: { urgency_id: 'u', slug: 'soon' }, default_graph: 'default', revision: 9, updated_at: '2026-01-01T00:00:00Z', updated_by: 'u' };
  async function open(record: typeof urgency, refuse = false, held?: Promise<typeof saved>) {
    stub = stubHubClient({
      'GET /api/me': () => ({ ...OPERATOR_ME_RESPONSE, permissions: ['config:edit'] }),
      'GET /api/urgencies': () => ({ urgencies: [other, record] }),
      'GET /api/urgencies/{key}': () => record,
      'GET /api/config/changes': () => configChangesPage(),
      'GET /api/settings': () => ({ default_urgency: { urgency_id: 'd', slug: 'now' }, default_graph: 'default', revision: 8, updated_at: '2026-01-01T00:00:00Z', updated_by: 'u' }),
      'PATCH /api/settings': () => held ?? (refuse ? stubError(409, { detail: 'default refused' }) : saved),
    });
    TestBed.configureTestingModule({ providers: [provideZonelessChangeDetection(), provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })), provideRouter([{ path: 'setup/urgencies/:key', component: UrgencyDetail }])] });
    TestBed.inject(ViewportService).setOverride('desktop');
    const harness = await RouterTestingHarness.create();
    await harness.navigateByUrl(`/setup/urgencies/${record.urgency_id}`);
    await settle(harness.fixture);
    return harness;
  }
  const button = (harness: RouterTestingHarness) =>
    (harness.routeNativeElement as HTMLElement).querySelector<HTMLButtonElement>('[data-testid="admin-urgencies-default"] button, button[data-testid="admin-urgencies-default"]');

  it('is offered in the header only on a live urgency that is not the default', async () => {
    let harness = await open(urgency);
    expect(harness.routeNativeElement?.querySelector('[data-testid="admin-urgency-actions"] [data-testid="admin-urgencies-default"]')).not.toBeNull();
    stub.restore(); TestBed.resetTestingModule();
    harness = await open({ ...other });
    expect(harness.routeNativeElement?.querySelector('[data-testid="admin-urgencies-default"]')).toBeNull();
    stub.restore(); TestBed.resetTestingModule();
    harness = await open({ ...urgency, retired: true });
    expect(harness.routeNativeElement?.querySelector('[data-testid="admin-urgencies-default"]')).toBeNull();
  });

  it('sends the settings revision and hides as soon as the change is pending', async () => {
    let release!: (value: typeof saved) => void;
    const held = new Promise<typeof saved>((resolve) => { release = resolve; });
    const harness = await open(urgency, false, held);
    button(harness)!.click();
    await vi.waitFor(() => { harness.fixture.detectChanges(); expect(stub.forRoute('/api/settings', 'PATCH')).toHaveLength(1); });
    expect(stub.forRoute('/api/settings', 'PATCH')[0]).toMatchObject({ headers: { 'if-match': '8' }, body: { default_urgency: 'u' } });
    expect(harness.routeNativeElement?.querySelector('[data-testid="admin-urgencies-default"]')).toBeNull();
    release(saved);
    await settle(harness.fixture);
    expect(stub.forRoute('/api/settings', 'PATCH')).toHaveLength(1);
  });

  it('displays a refusal and offers the action again', async () => {
    const harness = await open(urgency, true);
    button(harness)!.click();
    await settle(harness.fixture);
    expect(harness.routeNativeElement?.textContent).toContain('default refused');
    expect(button(harness)?.disabled).toBe(false);
  });

  it('keeps revisions off the overview, under their own tab', async () => {
    const harness = await open(urgency);
    const root = harness.routeNativeElement as HTMLElement;
    expect(root.querySelector('app-config-revisions')).toBeNull();
    root.querySelector<HTMLElement>('[data-testid="admin-urgency-tab-revisions"]')!.click();
    await settle(harness.fixture);
    expect(root.querySelector('app-config-revisions')).not.toBeNull();
  });
});

describe('UrgencyDetail retire', () => {
  let stub: RequestClientStub;
  afterEach(() => { stub?.restore(); localStorage.clear(); });
  type Shown = Partial<Omit<typeof urgency, 'retire_refusal'>> & { retire_refusal?: 'is_default' | 'move_refused' | 'in_use' | null };
  async function open(shown: Shown, refuse = false, preselected = true) {
    const other = { ...urgency, urgency_id: 'o', slug: 'later', default: preselected };
    stub = stubHubClient({
      'GET /api/me': () => ({ ...OPERATOR_ME_RESPONSE, permissions: ['config:edit', 'chunk:control'] }),
      'GET /api/urgencies': () => ({ urgencies: [{ ...urgency, ...shown }, other] }),
      'GET /api/urgencies/{key}': () => ({ ...urgency, ...shown }),
      'GET /api/config/changes': () => configChangesPage(),
      'POST /api/urgencies/{key}/retire': () => refuse ? stubError(409, { detail: 'destination retired' }) : { ...urgency, retired: true, moved_chunks: 0 },
    });
    TestBed.configureTestingModule({ providers: [provideZonelessChangeDetection(), provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })), provideRouter([{ path: 'setup/urgencies/:key', component: UrgencyDetail }])] });
    TestBed.inject(ViewportService).setOverride('desktop');
    const harness = await RouterTestingHarness.create();
    await harness.navigateByUrl('/setup/urgencies/u');
    await settle(harness.fixture);
    return harness;
  }
  const retireButton = (harness: RouterTestingHarness) =>
    (harness.routeNativeElement as HTMLElement).querySelector<HTMLButtonElement>('[data-testid="admin-urgency-retire"]')!;

  it('withholds Retire with the hub\'s reason even when the urgency is neither default nor in use', async () => {
    const harness = await open({ default: false, open_chunks: 0, retire_refusal: 'is_default' });
    expect(retireButton(harness).disabled).toBe(true);
    expect(harness.routeNativeElement?.textContent).toContain('Choose another default before retiring this urgency.');
  });

  it('offers Retire when the hub refuses nothing, even on the default with open chunks', async () => {
    const harness = await open({ default: true, open_chunks: 2, retire_refusal: null });
    expect(retireButton(harness).disabled).toBe(false);
    retireButton(harness).click();
    await settle(harness.fixture);
    const dialog = document.querySelector('[data-testid="admin-urgency-retire-dialog"]')!;
    expect(dialog.querySelector('fleet-kit-select')).toBeNull();
  });

  it('asks for a destination on in_use and shows the hub\'s refusal of the write in the dialog', async () => {
    const harness = await open({ open_chunks: 2, retire_refusal: 'in_use' }, true);
    expect(retireButton(harness).disabled).toBe(false);
    retireButton(harness).click();
    await settle(harness.fixture);
    const dialog = () => document.querySelector('[data-testid="admin-urgency-retire-dialog"]')!;
    expect(dialog().querySelector('fleet-kit-select')).not.toBeNull();
    [...dialog().querySelectorAll<HTMLButtonElement>('fleet-kit-button button')].find((b) => b.textContent?.trim() === 'Retire')!.click();
    await settle(harness.fixture);
    expect(stub.forRoute('/api/urgencies/u/retire', 'POST')[0].body).toEqual({ move_to: 'o' });
    expect(dialog().textContent).toContain('destination retired');
  });

  it('holds the dialog\'s Retire while a needed destination is unchosen', async () => {
    const harness = await open({ open_chunks: 2, retire_refusal: 'in_use' }, false, false);
    retireButton(harness).click();
    await settle(harness.fixture);
    const dialog = document.querySelector('[data-testid="admin-urgency-retire-dialog"]')!;
    const confirm = [...dialog.querySelectorAll<HTMLButtonElement>('fleet-kit-button button')].find((b) => b.textContent?.trim() === 'Retire')!;
    expect(confirm.disabled).toBe(true);
  });
});

describe('UrgencyDetail lifecycle scope', () => {
  let stub: RequestClientStub;
  afterEach(() => { stub?.restore(); localStorage.clear(); });

  it('keeps another urgency live mid-retire, and shows the first retire\'s refusal only on its own record', async () => {
    const other = { ...urgency, urgency_id: 'o', slug: 'later', name: 'Later' };
    let refuse!: () => void;
    const held = new Promise<void>((resolve) => { refuse = resolve; });
    stub = stubHubClient({
      'GET /api/me': () => ({ ...OPERATOR_ME_RESPONSE, permissions: ['config:edit', 'chunk:control'] }),
      'GET /api/urgencies': () => ({ urgencies: [urgency, other] }),
      'GET /api/urgencies/{key}': (_request, { key }) => key === 'o' ? other : urgency,
      'GET /api/config/changes': () => configChangesPage(),
      'POST /api/urgencies/{key}/retire': async () => { await held; return stubError(409, { detail: 'retire refused' }); },
    });
    TestBed.configureTestingModule({ providers: [provideZonelessChangeDetection(), provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })), provideRouter([{ path: 'setup/urgencies/:key', component: UrgencyDetail }])] });
    TestBed.inject(ViewportService).setOverride('desktop');
    const harness = await RouterTestingHarness.create();
    await harness.navigateByUrl('/setup/urgencies/u');
    await settle(harness.fixture);
    const root = () => harness.routeNativeElement as HTMLElement;
    const control = (action: string) => root().querySelector<HTMLButtonElement>(`[data-testid="admin-urgency-${action}"]`)!;
    const dialog = () => document.querySelector('[data-testid="admin-urgency-retire-dialog"]');

    control('retire').click();
    await settle(harness.fixture);
    [...dialog()!.querySelectorAll<HTMLButtonElement>('fleet-kit-button button')].find((b) => b.textContent?.trim() === 'Retire')!.click();
    await vi.waitFor(() => { harness.fixture.detectChanges(); expect(stub.forRoute('/api/urgencies/u/retire', 'POST')).toHaveLength(1); });
    expect(control('retire').disabled).toBe(true);

    void harness.navigateByUrl('/setup/urgencies/o');
    await vi.waitFor(() => { harness.fixture.detectChanges(); expect(root().querySelector('h2')?.textContent).toContain('Later'); });
    expect(control('retire').disabled).toBe(false);
    expect(control('edit').disabled).toBe(false);
    expect(dialog()).toBeNull();

    refuse();
    await settle(harness.fixture);
    expect(root().textContent).not.toContain('retire refused');
    expect(dialog()).toBeNull();

    await harness.navigateByUrl('/setup/urgencies/u');
    await settle(harness.fixture);
    expect(dialog()?.textContent).toContain('retire refused');
  });

  /** Starts `u`'s retire, holds it until `settleFirst`, and moves to `o` with `o`'s retire dialog open. */
  async function openSecondDialogMidRetire(refuseFirst: boolean) {
    const other = { ...urgency, urgency_id: 'o', slug: 'later', name: 'Later' };
    const retired = { ...urgency, retired: true, moved_chunks: 0 };
    let settleFirst!: () => void;
    const held = new Promise<void>((resolve) => { settleFirst = resolve; });
    stub = stubHubClient({
      'GET /api/me': () => ({ ...OPERATOR_ME_RESPONSE, permissions: ['config:edit', 'chunk:control'] }),
      'GET /api/urgencies': () => ({ urgencies: [urgency, other] }),
      'GET /api/urgencies/{key}': (_request, { key }) => key === 'o' ? other : urgency,
      'GET /api/config/changes': () => configChangesPage(),
      'POST /api/urgencies/{key}/retire': async (_request, { key }) => {
        if (key === 'o') return retired;
        await held;
        return refuseFirst ? stubError(409, { detail: 'retire refused' }) : retired;
      },
    });
    TestBed.configureTestingModule({ providers: [provideZonelessChangeDetection(), provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })), provideRouter([{ path: 'setup/urgencies/:key', component: UrgencyDetail }])] });
    TestBed.inject(ViewportService).setOverride('desktop');
    const harness = await RouterTestingHarness.create();
    await harness.navigateByUrl('/setup/urgencies/u');
    await settle(harness.fixture);
    const retire = () => (harness.routeNativeElement as HTMLElement).querySelector<HTMLButtonElement>('[data-testid="admin-urgency-retire"]')!;
    const dialog = () => document.querySelector('[data-testid="admin-urgency-retire-dialog"]');
    const confirm = () => [...dialog()!.querySelectorAll<HTMLButtonElement>('fleet-kit-button button')].find((b) => b.textContent?.trim() === 'Retire')!;

    retire().click();
    await settle(harness.fixture);
    confirm().click();
    await vi.waitFor(() => { harness.fixture.detectChanges(); expect(stub.forRoute('/api/urgencies/u/retire', 'POST')).toHaveLength(1); });
    void harness.navigateByUrl('/setup/urgencies/o');
    await vi.waitFor(() => { harness.fixture.detectChanges(); expect(harness.routeNativeElement?.querySelector('h2')?.textContent).toContain('Later'); });
    retire().click();
    await vi.waitFor(() => { harness.fixture.detectChanges(); expect(dialog()).not.toBeNull(); });
    return { harness, settleFirst, dialog, confirm };
  }

  it('leaves a second urgency\'s retire dialog open when the first retire finishes', async () => {
    const { harness, settleFirst, dialog } = await openSecondDialogMidRetire(false);
    settleFirst();
    await settle(harness.fixture);
    expect(dialog()).not.toBeNull();
  });

  it('keeps the first retire\'s refusal after a second urgency\'s retire is sent', async () => {
    const { harness, settleFirst, confirm } = await openSecondDialogMidRetire(true);
    confirm().click();
    await vi.waitFor(() => { harness.fixture.detectChanges(); expect(stub.forRoute('/api/urgencies/o/retire', 'POST')).toHaveLength(1); });
    settleFirst();
    await settle(harness.fixture);
    await harness.navigateByUrl('/setup/urgencies/u');
    await settle(harness.fixture);
    expect(harness.routeNativeElement?.textContent).toContain('retire refused');
  });
});

import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { type RequestClientStub, stubError, stubHubClient } from 'fleet/testing';

import { injectHubSettingsWriter } from './hub-settings.service';

describe('injectHubSettingsWriter', () => {
  let stub: RequestClientStub;

  function configure(patch: NonNullable<Parameters<typeof stubHubClient>[0]['PATCH /api/admin/settings']>) {
    stub = stubHubClient({ 'PATCH /api/admin/settings': patch });
    TestBed.configureTestingModule({
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })),
      ],
    });
    return TestBed.runInInjectionContext(() => injectHubSettingsWriter());
  }
  const written = () => stub.forRoute('/api/admin/settings', 'PATCH');

  afterEach(() => stub.restore());

  it('sends every set and unset key in one PATCH against the read revision', async () => {
    const writer = configure(() => ({ revision: 8, settings: [] }));
    expect(await writer.write({ revision: 7, set: { alpha: 75, beta: 'warn' }, unset: ['gamma'] })).toEqual({ ok: true });
    expect(written()).toHaveLength(1);
    expect(written()[0].body).toEqual({ set: { alpha: 75, beta: 'warn' }, unset: ['gamma'] });
    expect(written()[0].headers['if-match']).toBe('7');
  });

  it("puts the hub's whole-config settings-invalid refusal on the page line", async () => {
    const message = "produces_mode must be one of ['enforce', 'warn'], got 'bogus'";
    const writer = configure(() =>
      stubError(422, { type: 'urn:blizzard:problem:settings-invalid', status: 422, detail: `config: ${message}`, errors: { config: message } }),
    );
    expect(await writer.write({ revision: 7, set: { produces_mode: 'bogus' }, unset: [] })).toEqual({ ok: false, fields: {}, form: `config: ${message}` });
  });

  it('answers a revision conflict on the page line and sends once', async () => {
    const writer = configure(() => stubError(409, { type: 'urn:blizzard:problem:revision-conflict', status: 409, detail: 'conflict' }));
    const outcome = await writer.write({ revision: 7, set: { alpha: 75 }, unset: [] });
    expect(outcome).toMatchObject({ ok: false, fields: {} });
    expect(outcome.ok ? null : outcome.form).toContain('Someone else changed the settings');
    expect(written()).toHaveLength(1);
  });
});

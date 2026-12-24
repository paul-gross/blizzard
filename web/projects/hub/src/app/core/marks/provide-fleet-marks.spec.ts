import { Component, inject, provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { FLEET_MARKS } from 'fleet/core';
import { hubClient } from 'fleet/hub-api';
import { LIVE_COVERED_POLL_BACKSTOP_MS } from 'fleet/shell';
import { hostRegistryView, runnerRegistryView } from 'fleet/testing';
import { vi } from 'vitest';

import { TenantContext } from '../auth/tenant-context';
import { hubGraphMarksKey } from '../query-keys';
import { provideFleetMarks } from './provide-fleet-marks';

@Component({ selector: 'app-marks-host', template: '' })
class MarksHost {
  readonly marks = inject(FLEET_MARKS);
}

describe('provideFleetMarks', () => {
  const { fetch: fetchConfig, baseUrl } = hubClient.getConfig();
  let requests: string[];
  let iconAnswer: () => Response;

  beforeEach(() => {
    requests = [];
    iconAnswer = () => new Response('png', { headers: { 'Content-Type': 'image/png' } });
    const image = { emoji: null, icon_digest: 'd1' };
    const answers: Record<string, unknown> = {
      '/api/marks/graphs': { graphs: [{ graph_id: 'gr_1', mark: image }], nodes: [{ node_id: 'nd_1', mark: { emoji: '🔨', icon_digest: null } }] },
      '/api/runners': { runners: [runnerRegistryView({ runner_id: 'rn_1', mark: image })] },
      '/api/hosts': { hosts: [hostRegistryView({ host_id: 'ho_1', runner_ids: ['rn_1'], mark: { emoji: '🏠', icon_digest: null } })] },
    };
    hubClient.setConfig({
      baseUrl: 'http://hub.test',
      fetch: (async (input: Request) => {
        const { pathname } = new URL(input.url);
        requests.push(pathname);
        if (pathname.startsWith('/api/marks/icons/')) {
          const response = iconAnswer();
          const type = response.headers.get('Content-Type') ?? '';
          response.blob = async () => new Blob(['png'], { type });
          return response;
        }
        return new Response(JSON.stringify(answers[pathname]), { headers: { 'Content-Type': 'application/json' } });
      }) as typeof fetch,
    });
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:mark');
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => undefined);
    TestBed.configureTestingModule({
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        { provide: TenantContext, useValue: { current: signal('ten_a') } },
        provideFleetMarks(),
      ],
    });
  });
  afterEach(() => {
    hubClient.setConfig({ fetch: fetchConfig, baseUrl });
    vi.restoreAllMocks();
  });

  it("resolves every owner's mark, reading an image they share once", async () => {
    const { marks } = TestBed.createComponent(MarksHost).componentInstance;
    await vi.waitFor(() => expect(marks().graph.get('gr_1')?.iconUrl).toBe('blob:mark'));
    expect(marks().runner.get('rn_1')?.iconUrl).toBe('blob:mark');
    expect(marks().node.get('nd_1')?.emoji).toBe('🔨');
    expect(marks().host.get('ho_1')?.emoji).toBe('🏠');
    expect(marks().runnerHost.get('rn_1')?.emoji).toBe('🏠');
    expect(requests.filter((path) => path.startsWith('/api/marks/icons/'))).toEqual(['/api/marks/icons/d1']);
  });

  it('gives an answer that is no image no URL', async () => {
    iconAnswer = () => new Response('nope', { headers: { 'Content-Type': 'text/plain' } });
    const { marks } = TestBed.createComponent(MarksHost).componentInstance;
    await vi.waitFor(() => expect(requests).toContain('/api/marks/icons/d1'));
    await vi.waitFor(() => expect(marks().runner.has('rn_1')).toBe(true));
    expect(marks().runner.get('rn_1')).toEqual({ emoji: null, iconUrl: null });
  });

  it("polls the graph marks at the backstop, a new mint's marks naming no live event", async () => {
    await TestBed.createComponent(MarksHost).whenStable();
    const query = TestBed.inject(QueryClient).getQueryCache().find({ queryKey: hubGraphMarksKey, exact: true });
    expect(query?.observers[0].options.refetchInterval).toBe(LIVE_COVERED_POLL_BACKSTOP_MS);
  });
});

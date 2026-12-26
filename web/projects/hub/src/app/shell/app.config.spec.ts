import { TestBed } from '@angular/core/testing';
import { QueryClient } from '@tanstack/angular-query-experimental';
import { FLEET_MARKS } from 'fleet/core';
import { hubClient } from 'fleet/hub-api';
import { flagsResponse, OPERATOR_ME_RESPONSE, type RequestClientStub, stubHubClient } from 'fleet/testing';
import { vi } from 'vitest';

import { appConfig } from './app.config';

/** Asserts against the app's own provider list, which a spec assembling its own providers cannot see. */
describe('hub appConfig', () => {
  let stub: RequestClientStub;

  beforeEach(() => {
    stub = stubHubClient({
      'GET /api/me': () => OPERATOR_ME_RESPONSE,
      'GET /api/flags': () => flagsResponse(),
      'GET /api/marks/graphs': () => ({ graphs: [{ graph_id: 'gr_1', mark: { emoji: '📦', icon_digest: null } }], nodes: [], ends: [] }),
      'GET /api/runners': () => ({ runners: [] }),
      'GET /api/hosts': () => ({ hosts: [] }),
    });
    TestBed.configureTestingModule({ providers: appConfig.providers });
  });

  afterEach(() => {
    // The config's one QueryClient outlives the injector, and its interceptors sit on the module-level client.
    TestBed.inject(QueryClient).clear();
    stub.restore();
    hubClient.interceptors.request.clear();
    hubClient.interceptors.response.clear();
  });

  it("resolves the marks from the hub's own reads", async () => {
    const marks = TestBed.inject(FLEET_MARKS);
    await vi.waitFor(() => {
      TestBed.tick();
      expect(marks().graph.get('gr_1')?.emoji).toBe('📦');
    });
  });
});

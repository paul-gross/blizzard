import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { vi } from 'vitest';

import { gardenScopeView, type RequestClientStub, stubHubClient } from 'fleet/testing';
import { injectScopeLifecycleMutation } from './scope-lifecycle.mutations';
import { HUB_PROJECT_FILTER } from '../../core/project-filter';

describe('injectScopeLifecycleMutation', () => {
  let stub: RequestClientStub;
  let queryClient: QueryClient;

  beforeEach(() => {
    stub = stubHubClient({
      'POST /api/projects/{project}/scopes/{slug}/retire': () => gardenScopeView({ slug: 'blizzard', retired: true }),
      'POST /api/projects/{project}/scopes/{slug}/enable': () => gardenScopeView({ slug: 'blizzard' }),
    });
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    TestBed.configureTestingModule({
      providers: [provideZonelessChangeDetection(), provideTanStackQuery(queryClient), { provide: HUB_PROJECT_FILTER, useValue: signal('acme').asReadonly() }],
    });
  });

  afterEach(() => stub.restore());

  it('routes to the retire verb when retired=true, with `by: operator`', async () => {
    const mutation = TestBed.runInInjectionContext(() => injectScopeLifecycleMutation());

    await mutation.mutateAsync({ scope: { project: 'acme', slug: 'blizzard' }, revision: 1, retired: true });

    const calls = stub.forRoute('/api/projects/acme/scopes/blizzard/retire', 'POST');
    expect(calls).toHaveLength(1);
    expect(calls[0].body).toEqual({});
    expect(stub.forRoute('/api/projects/acme/scopes/blizzard/enable', 'POST')).toHaveLength(0);
  });

  it('routes to the enable verb when retired=false', async () => {
    const mutation = TestBed.runInInjectionContext(() => injectScopeLifecycleMutation());

    await mutation.mutateAsync({ scope: { project: 'acme', slug: 'blizzard' }, revision: 1, retired: false });

    const calls = stub.forRoute('/api/projects/acme/scopes/blizzard/enable', 'POST');
    expect(calls).toHaveLength(1);
    expect(calls[0].body).toEqual({});
    expect(stub.forRoute('/api/projects/acme/scopes/blizzard/retire', 'POST')).toHaveLength(0);
  });

  it("addresses the scope's own project, never the lensed one", async () => {
    const mutation = TestBed.runInInjectionContext(() => injectScopeLifecycleMutation());

    await mutation.mutateAsync({ scope: { project: 'winter', slug: 'blizzard' }, revision: 1, retired: true });

    expect(stub.forRoute('/api/projects/winter/scopes/blizzard/retire', 'POST')).toHaveLength(1);
    expect(stub.forRoute('/api/projects/acme/scopes/blizzard/retire', 'POST')).toHaveLength(0);
  });

  it('sends the revision captured at confirmation as If-Match, and none when the scope has none', async () => {
    const mutation = TestBed.runInInjectionContext(() => injectScopeLifecycleMutation());

    await mutation.mutateAsync({ scope: { project: 'acme', slug: 'blizzard' }, revision: 4, retired: true });
    await mutation.mutateAsync({ scope: { project: 'winter', slug: 'blizzard' }, revision: null, retired: true });

    expect(stub.forRoute('/api/projects/acme/scopes/blizzard/retire', 'POST')[0].headers['if-match']).toBe('4');
    expect(stub.forRoute('/api/projects/winter/scopes/blizzard/retire', 'POST')[0].headers['if-match']).toBeUndefined();
  });

  it('invalidates the scope list on success', async () => {
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
    const mutation = TestBed.runInInjectionContext(() => injectScopeLifecycleMutation());

    await mutation.mutateAsync({ scope: { project: 'acme', slug: 'blizzard' }, revision: 1, retired: true });

    const keys = invalidateSpy.mock.calls.map((call) => (call[0] as { queryKey: readonly unknown[] }).queryKey);
    expect(keys).toContainEqual(['hub', 'scopes']);
  });
});

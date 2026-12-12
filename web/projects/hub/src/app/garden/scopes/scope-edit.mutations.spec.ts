import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { vi } from 'vitest';

import { gardenScopeView, type RequestClientStub, stubHubClient } from 'fleet/testing';
import { injectEditScopeMutation } from './scope-edit.mutations';
import { HUB_PROJECT_FILTER } from '../../core/project-filter';

describe('injectEditScopeMutation', () => {
  let stub: RequestClientStub;
  let queryClient: QueryClient;

  beforeEach(() => {
    stub = stubHubClient({
      'PATCH /api/projects/{project}/scopes/{slug}': () => gardenScopeView({ slug: 'blizzard', description: 'updated' }),
    });
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    TestBed.configureTestingModule({
      providers: [provideZonelessChangeDetection(), provideTanStackQuery(queryClient), { provide: HUB_PROJECT_FILTER, useValue: signal('acme').asReadonly() }],
    });
  });

  afterEach(() => stub.restore());

  it('patches the description onto the scope', async () => {
    const mutation = TestBed.runInInjectionContext(() => injectEditScopeMutation());

    await mutation.mutateAsync({ scope: { project: 'acme', slug: 'blizzard' }, revision: 3, description: 'updated' });

    const calls = stub.forRoute('/api/projects/acme/scopes/blizzard', 'PATCH');
    expect(calls).toHaveLength(1);
    expect(calls[0].body).toEqual({ description: 'updated' });
    expect(calls[0].headers['if-match']).toBe('3');
  });

  it("addresses the scope's own project, never the lensed one", async () => {
    const mutation = TestBed.runInInjectionContext(() => injectEditScopeMutation());

    await mutation.mutateAsync({ scope: { project: 'winter', slug: 'blizzard' }, revision: 3, description: 'updated' });

    expect(stub.forRoute('/api/projects/winter/scopes/blizzard', 'PATCH')).toHaveLength(1);
    expect(stub.forRoute('/api/projects/acme/scopes/blizzard', 'PATCH')).toHaveLength(0);
  });

  it('invalidates the scope list on a successful edit', async () => {
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
    const mutation = TestBed.runInInjectionContext(() => injectEditScopeMutation());

    await mutation.mutateAsync({ scope: { project: 'acme', slug: 'blizzard' }, revision: 3, description: 'updated' });

    const keys = invalidateSpy.mock.calls.map((call) => (call[0] as { queryKey: readonly unknown[] }).queryKey);
    expect(keys).toContainEqual(['hub', 'scopes']);
  });
});

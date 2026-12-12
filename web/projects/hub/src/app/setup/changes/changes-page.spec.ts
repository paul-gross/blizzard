import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { configChangeView, configChangesPage, settle, type RequestClientStub, stubHubClient } from 'fleet/testing';
import { vi } from 'vitest';

import { ChangesPage } from './changes-page';

describe('ChangesPage', () => {
  let stub: RequestClientStub;
  afterEach(() => { stub?.restore(); vi.unstubAllGlobals(); });

  it('shows the first server total while paging older changes', async () => {
    vi.stubGlobal('IntersectionObserver', class {
      observe() { /* nothing to observe */ }
      unobserve() { /* nothing observed to drop */ }
      disconnect() { /* nothing observed to drop */ }
    });
    stub = stubHubClient({
      'GET /api/config/changes': (request) => request.search.includes('before=9')
        ? configChangesPage({ changes: [configChangeView({ id: 8 })], total: 999 })
        : configChangesPage({ changes: [configChangeView({ id: 9 })], total: 42, next_before: 9 }),
      'GET /api/urgencies': () => ({ urgencies: [] }),
      'GET /api/repositories': () => ({ repositories: [] }),
      'GET /api/work-sources': () => ({ sources: [] }),
      'GET /api/forges': () => ({ forges: [] }),
      'GET /api/credentials': () => ({ credentials: [], bindings: [], forge_bindings: [] }),
    });
    TestBed.configureTestingModule({ imports: [ChangesPage], providers: [provideZonelessChangeDetection(), provideRouter([]),
      provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } }))] });
    const fixture = TestBed.createComponent(ChangesPage);
    await settle(fixture);
    const root = fixture.nativeElement as HTMLElement;
    expect(root.querySelector('[data-testid="admin-changes-foot"]')?.textContent).toContain('Showing 1 of 42 changes');
    root.querySelector<HTMLButtonElement>('[data-testid="admin-changes-load-older"]')!.click();
    await settle(fixture);
    expect(root.querySelector('[data-testid="admin-changes-foot"]')?.textContent).toContain('Showing 2 of 42 changes');
    expect(stub.forRoute('/api/config/changes', 'GET').map((r) => r.search)).toEqual(['?limit=50', '?before=9&limit=50']);
  });
});

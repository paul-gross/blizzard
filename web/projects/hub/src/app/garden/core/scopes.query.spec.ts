import { ChangeDetectionStrategy, Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';

import { gardenScopeView, type RequestClientStub, stubHubClient, settle } from 'fleet/testing';
import { injectHubScopeRoutinesQuery, injectHubScopesQuery } from './scopes.query';

@Component({
  selector: 'app-test-scopes-query-host',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: '',
})
class TestScopesQueryHost {
  readonly query = injectHubScopesQuery();
}

@Component({
  selector: 'app-test-scopes-of-winter-host',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: '',
})
class TestScopesOfWinterHost {
  readonly query = injectHubScopesQuery(() => ({ project: 'winter' }));
  readonly routines = injectHubScopeRoutinesQuery(() => ({ project: 'winter', slug: 'web' }));
}

@Component({
  selector: 'app-test-scope-without-project-host',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: '',
})
class TestScopeWithoutProjectHost {
  readonly unnamed = injectHubScopeRoutinesQuery(() => ({ project: null, slug: 'web' }));
}

describe('injectHubScopesQuery', () => {
  let stub: RequestClientStub;
  afterEach(() => stub?.restore());

  it('reads the scope list off GET /api/scopes', async () => {
    stub = stubHubClient({
      'GET /api/scopes': () => [gardenScopeView({ slug: 'blizzard', description: 'the hub itself' })],
    });
    TestBed.configureTestingModule({
      imports: [TestScopesQueryHost],
      providers: [provideZonelessChangeDetection(), provideTanStackQuery(new QueryClient())],
    });
    const fixture = TestBed.createComponent(TestScopesQueryHost);
    await settle(fixture);

    expect(fixture.componentInstance.query.data()).toMatchObject([{ slug: 'blizzard', description: 'the hub itself' }]);
    expect(stub.forRoute('/api/scopes', 'GET')).toHaveLength(1);
  });

  it('reads an explicit project’s scopes, and a scope’s routines, inside that project with no lens', async () => {
    stub = stubHubClient({
      'GET /api/projects/{project}/scopes': () => [gardenScopeView({ slug: 'web' })],
      'GET /api/projects/{project}/scopes/{slug}/routines': () => ['rtn_1'],
    });
    TestBed.configureTestingModule({
      imports: [TestScopesOfWinterHost],
      providers: [provideZonelessChangeDetection(), provideTanStackQuery(new QueryClient())],
    });
    const fixture = TestBed.createComponent(TestScopesOfWinterHost);
    await settle(fixture);

    expect(fixture.componentInstance.query.data()).toMatchObject([{ slug: 'web' }]);
    expect(fixture.componentInstance.routines.data()).toEqual(['rtn_1']);
    expect(stub.forRoute('/api/projects/winter/scopes', 'GET')).toHaveLength(1);
    expect(stub.forRoute('/api/projects/winter/scopes/web/routines', 'GET')).toHaveLength(1);
    expect(stub.forRoute('/api/scopes', 'GET')).toHaveLength(0);
  });

  it('never reads a scope’s routines for a scope that names no project', async () => {
    stub = stubHubClient({});
    TestBed.configureTestingModule({
      imports: [TestScopeWithoutProjectHost],
      providers: [provideZonelessChangeDetection(), provideTanStackQuery(new QueryClient())],
    });
    const fixture = TestBed.createComponent(TestScopeWithoutProjectHost);
    await settle(fixture);

    expect(fixture.componentInstance.unnamed.fetchStatus()).toBe('idle');
  });
});

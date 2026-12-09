import {
  ChangeDetectionStrategy,
  Component,
  provideZonelessChangeDetection,
} from '@angular/core';
import { TestBed } from '@angular/core/testing';
import {
  QueryClient,
  provideTanStackQuery,
} from '@tanstack/angular-query-experimental';
import {
  settle,
  type RequestClientStub,
  stubHubClient,
  workSourceSummary,
} from 'fleet/testing';

import { hubConfigListKey, hubConfigRecordKey } from '../../core/query-keys';
import {
  injectWorkSourceQuery,
  injectWorkSourcesQuery,
} from './work-sources.query';

@Component({
  selector: 'app-test-work-source-query-host',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: '',
})
class WorkSourceQueryHost {
  readonly list = injectWorkSourcesQuery(() => false);
  readonly record = injectWorkSourceQuery(() => 'wsrc_j');
}

describe('work-source query projections', () => {
  let stub: RequestClientStub;
  afterEach(() => stub?.restore());

  it('hands domain records to list and record readers while the cache holds the wire', async () => {
    const wire = workSourceSummary({ built_in: true });
    stub = stubHubClient({
      'GET /api/work-sources': () => ({ sources: [wire] }),
      'GET /api/work-sources/{source}': () => wire,
    });
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    TestBed.configureTestingModule({
      imports: [WorkSourceQueryHost],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(client),
      ],
    });
    const fixture = TestBed.createComponent(WorkSourceQueryHost);
    await settle(fixture);

    expect(fixture.componentInstance.list.data()).toMatchObject([
      { id: 'wsrc_j', builtIn: true },
    ]);
    expect(fixture.componentInstance.record.data()).toMatchObject({
      id: 'wsrc_j',
      builtIn: true,
    });
    expect(
      client.getQueryData(hubConfigListKey('work-sources', false)),
    ).toEqual([wire]);
    expect(
      client.getQueryData(hubConfigRecordKey('work-sources', 'wsrc_j')),
    ).toEqual(wire);
  });
});

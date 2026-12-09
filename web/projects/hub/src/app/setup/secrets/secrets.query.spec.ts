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
  secretView,
  settle,
  type RequestClientStub,
  stubHubClient,
} from 'fleet/testing';

import { hubConfigListKey, hubConfigRecordKey } from '../../core/query-keys';
import { injectSecretQuery, injectSecretsQuery } from './secrets.query';

@Component({
  selector: 'app-test-secret-query-host',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: '',
})
class SecretQueryHost {
  readonly list = injectSecretsQuery(() => false);
  readonly record = injectSecretQuery(() => 'gh-token');
}

describe('secret query projections', () => {
  let stub: RequestClientStub;
  afterEach(() => stub?.restore());

  it('hands domain records to list and record readers while the cache holds the wire', async () => {
    const wire = secretView({ replaced_by_name: 'Paul' });
    stub = stubHubClient({
      'GET /api/secrets': () => [wire],
      'GET /api/secrets/{name}': () => wire,
    });
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    TestBed.configureTestingModule({
      imports: [SecretQueryHost],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(client),
      ],
    });
    const fixture = TestBed.createComponent(SecretQueryHost);
    await settle(fixture);

    expect(fixture.componentInstance.list.data()).toMatchObject([
      { name: 'gh-token', replacedByName: 'Paul' },
    ]);
    expect(fixture.componentInstance.record.data()).toMatchObject({
      name: 'gh-token',
      replacedByName: 'Paul',
    });
    expect(client.getQueryData(hubConfigListKey('secrets', false))).toEqual([
      wire,
    ]);
    expect(
      client.getQueryData(hubConfigRecordKey('secrets', 'gh-token')),
    ).toEqual(wire);
  });
});

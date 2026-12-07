import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { Router, provideRouter } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { type FlagsRead, flagGuard, provideFlags } from 'fleet/shell';

import { providePanelScope } from './panel-filters';

@Component({ selector: 'app-test-view', template: '' })
class View {}

describe('flagGuard under the panel scope', () => {
  it('keeps the panel filters on the redirect away from a flagged-off page', async () => {
    const read: FlagsRead = { queryKey: ['test', 'flags'], queryFn: async () => ({ flags: { shiny: false }, overridden: [] }) };
    TestBed.configureTestingModule({
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        provideFlags(read),
        providePanelScope(),
        provideRouter([
          { path: 'shiny', canActivate: [flagGuard('shiny')], component: View },
          { path: '**', component: View },
        ]),
      ],
    });
    const router = TestBed.inject(Router);
    await router.navigateByUrl('/board?runner=r1&project=p1');

    await router.navigateByUrl('/shiny?runner=r1&project=p1');

    const url = router.parseUrl(router.url);
    expect(url.root.children['primary']).toBeUndefined();
    expect(url.queryParams).toEqual({ runner: 'r1', project: 'p1' });
  });
});

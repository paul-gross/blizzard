import { ChangeDetectionStrategy, Component, provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter, Router, RouterOutlet, type Routes } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { ViewportService } from 'fleet/viewport';
import {
  OPERATOR_ME_RESPONSE,
  gardenCadenceView,
  gardenChoreView,
  type RequestClientStub,
  settle,
  stubHubClient,
} from 'fleet/testing';

import { GardeningCadencesPage } from './gardening-cadences-page';
import { HUB_PROJECT_FILTER } from '../../core/project-filter';

/** Stands in for `GardeningCadenceDetail`, whose own behavior is `gardening-cadence-detail.spec.ts`'s. */
@Component({
  selector: 'app-test-cadence-detail',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: '<span data-testid="cadence-detail-stub"></span>',
})
class TestCadenceDetail {}

@Component({ selector: 'app-test-cadences-host', imports: [RouterOutlet], template: '<router-outlet />' })
class TestCadencesHost {}

const routes: Routes = [
  {
    path: 'gardening/cadences',
    component: GardeningCadencesPage,
    children: [
      { path: '', component: TestCadenceDetail },
      { path: ':cadenceSlug', component: TestCadenceDetail },
    ],
  },
];

const EVENING = gardenCadenceView({
  slug: 'evening',
  name: 'Evening sweep',
  chores: [gardenChoreView()],
});

/** Exercises the `/gardening/cadences` list container: its rows and its selection. */
describe('GardeningCadencesPage', () => {
  let stub: RequestClientStub;
  afterEach(() => stub?.restore());

  async function render(opts: { cadences?: readonly unknown[] } = {}) {
    stub = stubHubClient({
      'GET /api/me': () => OPERATOR_ME_RESPONSE,
      'GET /api/flags': () => ({ flags: {}, overridden: [] }),
      'GET /api/projects/{project}/cadences': () => (opts.cadences ?? [EVENING]) as never,
    });
    await TestBed.configureTestingModule({
      imports: [TestCadencesHost],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        provideRouter(routes),
        { provide: HUB_PROJECT_FILTER, useValue: signal('acme').asReadonly() },
      ],
    }).compileComponents();
    TestBed.inject(ViewportService).setOverride('desktop');
    const fixture = TestBed.createComponent(TestCadencesHost);
    const router = TestBed.inject(Router);
    await router.navigateByUrl('/gardening/cadences');
    await settle(fixture, 12);
    const el = fixture.nativeElement as HTMLElement;
    const q = (testid: string) => el.querySelector<HTMLElement>(`[data-testid="${testid}"]`);
    return { fixture, router, el, q };
  }

  it("lists the project's cadences and opens the first on desktop", async () => {
    const { q, router } = await render();

    expect(q('gardening-cadence-row-evening')?.textContent).toContain('Evening sweep');
    expect(router.url).toBe('/gardening/cadences/evening');
    expect(stub.forRoute('/api/projects/acme/cadences', 'GET')).toHaveLength(1);
  });

  it('labels the list panel just Cadences', async () => {
    const { el } = await render();
    expect(el.querySelector('.gc-left .p-hdr .lbl')?.textContent?.trim()).toBe('Cadences');
  });

  it('offers no way to create a cadence, and reads no flag', async () => {
    const { q } = await render();
    expect(q('gardening-cadence-new')).toBeNull();
    expect(q('gardening-cadence-create')).toBeNull();
    expect(stub.forRoute('/api/flags', 'GET')).toHaveLength(0);
  });
});

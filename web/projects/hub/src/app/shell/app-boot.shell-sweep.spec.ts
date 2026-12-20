import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { Router, provideRouter } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { EVENT_SOURCE_FACTORY, ViewportService, provideFlags } from 'fleet/shell';
import { OPERATOR_ME_RESPONSE, chunkCountsView, fleetSpendView, settle, stubHubClient } from 'fleet/testing';
import { page } from 'vitest/browser';
import { hubFlagsRead } from '../core/flags.query';
import { App } from './app';
import { SIDE_NAV_COLLAPSED_KEY } from './nav/side-nav-state';

@Component({
  selector: 'app-boot-test-content',
  template: '<div data-testid="boot-test-content">Ready</div>',
  styles: ':host { display: block; flex: 1; min-height: 0; }',
})
class TestContent {}

/** Stubs every read the shell makes, `/api/me` held until `release` answers it. */
function stubShell() {
  let release!: (me: typeof OPERATOR_ME_RESPONSE) => void;
  const identity = new Promise<typeof OPERATOR_ME_RESPONSE>((resolve) => { release = resolve; });
  const stub = stubHubClient({
    'GET /api/me': () => identity,
    'GET /api/auth/providers': () => [],
    'GET /api/flags': () => ({ flags: {}, overridden: [] }),
    'GET /api/health': () => ({ status: 'ok', service: 'blizzard-hub', version: '0.0.0', overridden: [] }),
    'GET /api/chunk-counts': () => chunkCountsView(),
    'GET /api/spend': () => fleetSpendView(),
    'GET /api/projects': () => ({ projects: [] }),
  });
  return { stub, release: (me: typeof OPERATOR_ME_RESPONSE) => release(me) };
}

async function configure(client: QueryClient) {
  await TestBed.configureTestingModule({
    imports: [App],
    providers: [
      provideZonelessChangeDetection(),
      provideTanStackQuery(client),
      provideFlags(hubFlagsRead),
      provideRouter([{ path: '**', component: TestContent }]),
      { provide: EVENT_SOURCE_FACTORY, useValue: () => ({
        addEventListener: () => undefined,
        close: () => undefined,
      }) },
    ],
  }).compileComponents();
}

describe('app boot chrome (web:shell-sweep)', () => {
  for (const width of [390, 320]) {
    it(`holds navigation at the bottom through identity loading and ready content at ${width}px`, async () => {
      await page.viewport(width, 844);
      sessionStorage.clear();
      localStorage.clear();
      let release!: (me: typeof OPERATOR_ME_RESPONSE) => void;
      const identity = new Promise<typeof OPERATOR_ME_RESPONSE>((resolve) => { release = resolve; });
      const stub = stubHubClient({
        'GET /api/me': () => identity,
        'GET /api/auth/providers': () => [],
        'GET /api/flags': () => ({ flags: {}, overridden: [] }),
        'GET /api/health': () => ({ status: 'ok', service: 'blizzard-hub', version: '0.0.0', overridden: [] }),
        'GET /api/chunk-counts': () => chunkCountsView(),
        'GET /api/spend': () => fleetSpendView(),
        'GET /api/projects': () => ({ projects: [] }),
      });
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      await TestBed.configureTestingModule({
        imports: [App],
        providers: [
          provideZonelessChangeDetection(),
          provideTanStackQuery(client),
          provideFlags(hubFlagsRead),
          provideRouter([{ path: '**', component: TestContent }]),
          { provide: EVENT_SOURCE_FACTORY, useValue: () => ({
            addEventListener: () => undefined,
            close: () => undefined,
          }) },
        ],
      }).compileComponents();
      TestBed.inject(ViewportService).setOverride('mobile');
      const fixture = TestBed.createComponent(App);
      const root = fixture.nativeElement as HTMLElement;
      root.style.cssText = 'display:block;height:844px';
      document.body.appendChild(root);
      try {
        await TestBed.inject(Router).navigateByUrl('/p/blizzard/events/-1');
        await settle(fixture);
        const bootNav = root.querySelector<HTMLElement>('nav[aria-label="Navigation loading"]')!;
        expect(bootNav).not.toBeNull();
        expect(bootNav.querySelectorAll('a,button')).toHaveLength(0);
        expect(bootNav.querySelector('.active')?.textContent?.trim()).toBe('Events');
        const bootAppbar = root.querySelector<HTMLElement>('fleet-mobile-appbar [data-testid="boot-appbar"]')!;
        expect(bootAppbar.getAttribute('aria-label')).toBe('Winter Fleet hub loading');
        expect(bootAppbar.querySelector('fleet-brand-mark')).not.toBeNull();
        const before = bootNav.getBoundingClientRect();
        const bootHeader = bootAppbar.getBoundingClientRect();
        expect(before.height).toBeGreaterThanOrEqual(50);
        expect(before.bottom).toBeCloseTo(root.getBoundingClientRect().bottom, 0);

        release(OPERATOR_ME_RESPONSE);
        await settle(fixture);
        const nav = root.querySelector<HTMLElement>('[data-testid="mobile-tab-bar"]')!;
        expect(root.querySelector('[data-testid="boot-test-content"]')).not.toBeNull();
        expect(nav.getBoundingClientRect().top).toBeCloseTo(before.top, 0);
        const titlebar = root.querySelector<HTMLElement>('fleet-mobile-titlebar')!.getBoundingClientRect();
        expect(bootHeader.height, 'the boot header').toBe(titlebar.height);
        expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(width);
      } finally {
        release(OPERATOR_ME_RESPONSE);
        fixture.destroy();
        root.remove();
        client.clear();
        stub.restore();
        localStorage.clear();
        sessionStorage.clear();
      }
    });
  }

  for (const collapsed of [false, true]) {
    it(`opens the desktop boot sidebar and bar at the live shell's size, ${collapsed ? 'collapsed' : 'expanded'}`, async () => {
      await page.viewport(1280, 800);
      sessionStorage.clear();
      localStorage.clear();
      localStorage.setItem(SIDE_NAV_COLLAPSED_KEY, collapsed ? '1' : '0');
      const { stub, release } = stubShell();
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      await configure(client);
      TestBed.inject(ViewportService).setOverride('desktop');
      const fixture = TestBed.createComponent(App);
      const root = fixture.nativeElement as HTMLElement;
      root.style.cssText = 'display:block;height:800px';
      document.body.appendChild(root);
      try {
        await TestBed.inject(Router).navigateByUrl('/board');
        await settle(fixture);
        const bootSide = root.querySelector<HTMLElement>('aside.boot-side')!.getBoundingClientRect();
        const bootBar = root.querySelector<HTMLElement>('.boot-bar')!.getBoundingClientRect();
        const px = (token: string) => parseFloat(getComputedStyle(root).getPropertyValue(token));
        expect(bootSide.width).toBeCloseTo(px(collapsed ? '--side-nav-rail-width' : '--side-nav-width'), 0);

        release(OPERATOR_ME_RESPONSE);
        await settle(fixture);
        await new Promise((resolve) => requestAnimationFrame(resolve));
        const side = root.querySelector<HTMLElement>('app-side-nav')!.getBoundingClientRect();
        const bar = root.querySelector<HTMLElement>('[data-testid="board-header"]')!.getBoundingClientRect();
        expect(side.width, 'the live sidebar').toBeCloseTo(bootSide.width, 0);
        expect(bar.height, 'the live bar').toBeCloseTo(bootBar.height, 0);
        expect(bar.left, 'the live content column').toBeCloseTo(bootBar.left, 0);
      } finally {
        release(OPERATOR_ME_RESPONSE);
        fixture.destroy();
        root.remove();
        client.clear();
        stub.restore();
        localStorage.clear();
        sessionStorage.clear();
      }
    });
  }
});

import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { Router, provideRouter } from '@angular/router';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { OPERATOR_ME_RESPONSE, projectView, stubHubClient } from 'fleet/testing';
import { page } from 'vitest/browser';

import { TAB_TENANT_KEY } from '../../core/auth/tenant-context';
import { MobileTitlebar } from './mobile-titlebar';

@Component({ selector: 'app-test-sweep-view', template: '' })
class TestView {}

/** A tenant with several long-named projects, so the lensed project's name competes for the bar's room. */
const PROJECTS = [
  'Blizzard',
  'Celestial Navigation Platform',
  'Northwind Interplanetary Logistics',
  'Glacier',
  'Snowball Reference Implementation',
  'Avalanche',
  'Permafrost Archive and Recovery',
].map((name, i) =>
  projectView({
    project_id: `proj_${i}`,
    slug: name.toLowerCase().split(' ')[0],
    name,
    color: 'teal',
    created_at: '2026-10-01T00:00:00Z',
  }),
);

// Phone widths, down to the narrowest the board renders.
const PHONE_WIDTHS = [430, 390, 360, 320];

/**
 * The mobile titlebar under a project lens, under `web:shell-sweep`: the bar names the lensed project, and a long
 * project name stays inside the bar with a visible share of it, the live dot and the menu on screen and hit-testable,
 * at every phone width.
 */
describe('mobile titlebar lens sweep (web:shell-sweep)', () => {
  it('names a long lensed project without pushing the dot or the menu off screen', async () => {
    const pageErrors: string[] = [];
    const onError = (e: ErrorEvent) => pageErrors.push(e.message);
    window.addEventListener('error', onError);

    sessionStorage.setItem(TAB_TENANT_KEY, 'ten_operator');
    const stub = stubHubClient({
      'GET /api/me': () => OPERATOR_ME_RESPONSE,
      'GET /api/projects': () => ({ projects: PROJECTS }),
    });
    await TestBed.configureTestingModule({
      imports: [MobileTitlebar],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient()),
        provideRouter([
          {
            path: 'p/:projectSlug',
            children: [{ path: '**', component: TestView }],
          },
          { path: '**', component: TestView },
        ]),
      ],
    }).compileComponents();
    await TestBed.inject(Router).navigateByUrl('/p/northwind/board');
    const fixture = TestBed.createComponent(MobileTitlebar);
    fixture.componentRef.setInput('live', true);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    await new Promise((resolve) => setTimeout(resolve, 50));
    await fixture.whenStable();

    try {
      const detail = root.querySelector<HTMLElement>('[data-testid="mobile-titlebar-lens"] .name');
      expect(detail?.textContent?.trim(), 'the lensed project is not named').toBe('Northwind Interplanetary Logistics');
      for (const width of PHONE_WIDTHS) {
        await page.viewport(width, 800);
        await new Promise((resolve) => requestAnimationFrame(resolve));
        const label = `width=${width}`;

        const bar = root.querySelector<HTMLElement>('[data-testid="mobile-titlebar"]')!;
        expect(bar.getBoundingClientRect().right, `${label}: the bar is past the viewport`).toBeLessThanOrEqual(
          window.innerWidth,
        );
        expect(document.documentElement.scrollWidth, `${label}: the page scrolls sideways`).toBeLessThanOrEqual(
          window.innerWidth,
        );
        expect(detail!.getBoundingClientRect().width, `${label}: the project's name has no room`).toBeGreaterThan(40);

        for (const testid of ['mobile-titlebar-livedot', 'mobile-titlebar-menu']) {
          const el = root.querySelector<HTMLElement>(`[data-testid="${testid}"]`);
          expect(el, `${label}: no ${testid}`).not.toBeNull();
          const rect = el!.getBoundingClientRect();
          expect(rect.right, `${label}: ${testid} is past the viewport (${rect.right})`).toBeLessThanOrEqual(
            window.innerWidth,
          );
          const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
          expect(el!.contains(hit), `${label}: ${testid}'s center hit-tests to something else`).toBe(true);
        }
      }
    } finally {
      stub.restore();
      root.remove();
      sessionStorage.clear();
      window.removeEventListener('error', onError);
    }

    expect(pageErrors, `page errors fired during the sweep: ${pageErrors.join('; ')}`).toEqual([]);
  });
});

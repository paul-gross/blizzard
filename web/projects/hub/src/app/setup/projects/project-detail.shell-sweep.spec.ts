import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import type { Project } from '../../core/project.domain';
import type { InAppLink } from 'fleet/shell';
import {
  chunkCountsView,
  configChangesPage,
  OPERATOR_ME_RESPONSE,
  type RequestClientStub,
  settle,
  stubHubClient,
} from 'fleet/testing';
import { commands, page } from 'vitest/browser';

import { ProjectLens, lensLink } from '../../core/project-lens';
import { ProjectDetail } from './project-detail';
import { ProjectOverviewCard } from './project-overview-card';

/**
 * The project overview's real-render proof (`web:shell-sweep`) of what it shows before and
 * after its reads answer: no project picked, the queue and the Revisions tab while their reads
 * are in flight (no `0`, no empty copy), a project with no revisions, and the color picker in
 * the Edit dialog — each without horizontal overflow. Run via `npm run shell-sweep` (`web/scripts/shell-sweep.js`).
 */
const PROJECT: Project = {
  project_id: 'proj_b',
  slug: 'blizzard',
  name: 'Blizzard',
  description: 'The orchestration platform itself',
  color: 'teal',
  revision: 1,
  created_at: '2026-09-20T00:00:00Z',
};

function lensOnAll() {
  return {
    slug: signal<string | null>(null).asReadonly(),
    lensed: signal(false).asReadonly(),
    link: (link: InAppLink) => lensLink(link, null),
  };
}

describe('ProjectDetail overview shell sweep', () => {
  let stub: RequestClientStub;

  it.each([1280, 390, 320])('divides populated overview lines without end borders at %ipx', async (width) => {
    await page.viewport(width, 800);
    await TestBed.configureTestingModule({
      imports: [ProjectOverviewCard],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    const fixture = TestBed.createComponent(ProjectOverviewCard);
    fixture.componentRef.setInput('heading', 'Runners');
    fixture.componentRef.setInput('none', 'None');
    fixture.componentRef.setInput('testid', 'overview');
    fixture.componentRef.setInput('lines', [
      { name: 'runner one', detail: 'first workspace' },
      { name: 'runner two', detail: 'second workspace' },
    ]);
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    try {
      const items = root.querySelectorAll<HTMLElement>('fleet-kit-divided-list > ul > li');
      expect(items).toHaveLength(2);
      for (const [index, item] of [...items].entries()) {
        expect(getComputedStyle(item).borderTopWidth).toBe(index === 0 ? '0px' : '1px');
        expect(getComputedStyle(item).borderBottomWidth).toBe('0px');
        expect(item.getBoundingClientRect().right).toBeLessThanOrEqual(root.getBoundingClientRect().right + 1);
      }
      expect(root.scrollWidth).toBeLessThanOrEqual(root.clientWidth);
    } finally {
      root.remove();
    }
  });

  /** Mounts the detail at `url`; `answered` false holds the counts and history reads in flight. */
  async function open(width: number, url: string, answered: boolean) {
    await page.viewport(width, 800);
    const pending = new Promise<never>(() => undefined);
    stub = stubHubClient({
      'GET /api/me': () => ({ ...OPERATOR_ME_RESPONSE, permissions: [...OPERATOR_ME_RESPONSE.permissions, 'project:edit' as const, 'link:edit' as const] }),
      'GET /api/projects/{project}': () => PROJECT,
      'GET /api/projects/{project}/source-links': () => ({ source_links: [] }),
      'GET /api/projects/{project}/repository-links': () => ({ repository_links: [] }),
      'GET /api/work-sources': () => ({ sources: [] }),
      'GET /api/repositories': () => ({ repositories: [] }),
      'GET /api/runners': () => ({ runners: [] }),
      'GET /api/config/changes': () => (answered ? configChangesPage() : pending),
      'GET /api/chunk-counts': () =>
        answered ? chunkCountsView({ ready: 0, running: 0, done: 0, done_since: 0 }) : pending,
    });
    TestBed.configureTestingModule({
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(new QueryClient({ defaultOptions: { queries: { retry: false } } })),
        provideRouter([
          { path: 'setup/projects', component: ProjectDetail },
          { path: 'setup/projects/:key', component: ProjectDetail },
        ]),
        { provide: ProjectLens, useValue: lensOnAll() },
      ],
    });
    const harness = await RouterTestingHarness.create();
    const root = harness.fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    if (answered) {
      await harness.navigateByUrl(url);
      await settle(harness.fixture);
    } else {
      // A read held in flight keeps the fixture from ever going stable, so wait for the page itself instead.
      void harness.navigateByUrl(url);
      await expect.poll(() => root.querySelector('[data-testid="admin-projects-detail"]'), { timeout: 5000 }).not.toBeNull();
    }
    return { harness, root };
  }

  afterEach(async () => {
    stub?.restore();
    await page.viewport(1280, 800);
  });

  const find = (root: HTMLElement, testid: string) => root.querySelector<HTMLElement>(`[data-testid="${testid}"]`);

  function noHorizontalOverflow(root: HTMLElement, width: number) {
    expect(root.scrollWidth).toBeLessThanOrEqual(width);
  }

  for (const width of [1280, 390]) {
    it(`renders the unwired callout in warning roles at ${width}px`, async () => {
      const style = document.createElement('style');
      style.textContent = await commands.readFile('projects/fleet/src/lib/core/design/tokens.css');
      document.head.appendChild(style);
      const { harness, root } = await open(width, '/setup/projects/proj_b', true);
      // Distinguish roles that could otherwise alias the same palette colour.
      root.style.setProperty('--c-warn', 'rgb(11, 22, 33)');
      root.style.setProperty('--c-warn-wash', 'rgb(44, 55, 66)');
      root.style.setProperty('--c-warn-faint', 'rgb(77, 88, 99)');
      const callout = find(root, 'admin-projects-callout')!;
      expect(callout.getBoundingClientRect().height).toBeGreaterThan(0);
      const computed = getComputedStyle(callout);
      expect(computed.color).toBe('rgb(11, 22, 33)');
      expect(computed.borderTopColor).toBe('rgb(44, 55, 66)');
      expect(computed.backgroundColor).toBe('rgb(77, 88, 99)');
      noHorizontalOverflow(root, width);
      harness.fixture.destroy();
      root.remove();
      style.remove();
    });

    it(`asks for a pick when no project is open at ${width}px`, async () => {
      const { harness, root } = await open(width, '/setup/projects', true);
      expect(find(root, 'admin-projects-detail-empty')?.textContent).toContain('Pick a project');
      expect(find(root, 'admin-projects-detail')).toBeNull();
      noHorizontalOverflow(root, width);
      harness.fixture.destroy();
      root.remove();
    });

    it(`shows no queue and no empty revisions while their reads are in flight at ${width}px`, async () => {
      const { harness, root } = await open(width, '/setup/projects/proj_b', false);
      expect(find(root, 'admin-projects-detail')).not.toBeNull();
      expect(find(root, 'admin-projects-queue')).toBeNull();
      expect(root.textContent).not.toContain('0 done today');
      find(root, 'admin-projects-tab-revisions')!.click();
      await expect.poll(() => root.textContent, { timeout: 5000 }).toContain('Loading revisions…');
      expect(find(root, 'admin-projects-revisions-empty')).toBeNull();
      noHorizontalOverflow(root, width);
      harness.fixture.destroy();
      root.remove();
    });

    it(`states the color beside the name and in its fact, and wraps the picker's twelve chips and Custom inside the Edit dialog at ${width}px`, async () => {
      const { harness, root } = await open(width, '/setup/projects/proj_b', true);
      expect(find(root, 'admin-projects-color')?.textContent).toContain('teal');
      const header = root.querySelector<HTMLElement>('fleet-kit-record-head fleet-kit-swatch')!.getBoundingClientRect();
      const name = root.querySelector<HTMLElement>('fleet-kit-record-head .name')!.getBoundingClientRect();
      expect(header.right, 'the swatch overlaps the name').toBeLessThanOrEqual(name.left + 0.5);

      expect(find(root, 'admin-projects-color-open')).toBeNull();
      // Writes are a desktop affair: the Edit control is absent on mobile.
      if (width < 768) {
        expect(find(root, 'admin-projects-edit')).toBeNull();
        harness.fixture.destroy();
        root.remove();
        return;
      }
      find(root, 'admin-projects-edit')!.click();
      await settle(harness.fixture);
      const dialog = document.querySelector<HTMLElement>('[data-testid="admin-projects-edit-dialog"]')!;
      const chips = [...dialog.querySelectorAll<HTMLElement>('[data-testid="project-color-picker"] fleet-kit-chip[role="option"]')];
      expect(chips).toHaveLength(13);
      const panel = dialog.getBoundingClientRect();
      for (const chip of chips) {
        const box = chip.getBoundingClientRect();
        expect(box.width, 'a chip has zero width').toBeGreaterThan(0);
        expect(box.right, 'a chip overflows the dialog').toBeLessThanOrEqual(panel.right + 0.5);
        expect(box.left, 'a chip starts left of the dialog').toBeGreaterThanOrEqual(panel.left - 0.5);
      }
      harness.fixture.destroy();
      root.remove();
    });

    it(`says so when the project has no revisions, once read, at ${width}px`, async () => {
      const { harness, root } = await open(width, '/setup/projects/proj_b', true);
      expect(find(root, 'admin-projects-queue')?.textContent).toContain('0 ready · 0 running · 0 done today');
      expect(find(root, 'admin-projects-created')?.textContent).toMatch(/ago/);
      find(root, 'admin-projects-tab-revisions')!.click();
      await settle(harness.fixture);
      const empty = find(root, 'admin-projects-revisions-empty')!;
      expect(empty.textContent).toContain('No revisions recorded.');
      expect(empty.getBoundingClientRect().height).toBeGreaterThan(0);
      const tabs = root.querySelector<HTMLElement>('[role="tablist"]')!;
      expect(getComputedStyle(tabs).height).toBe('30px');
      noHorizontalOverflow(root, width);
      harness.fixture.destroy();
      root.remove();
    });
  }
});

import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { page } from 'vitest/browser';
import { repositoryCard } from '../cards/record-cards.model';
import { ProjectLinkPanel } from './project-link-panel';
import type { ProjectLinkRowVm } from './projects.model';

/** A repository link whose name, locator and branch are all long unbroken runs. */
function linkRow(name: string, branch: string): ProjectLinkRowVm {
  const card = repositoryCard(name, ['/setup', 'repositories', 'repo'], undefined, { name: branch, marker: 'override' });
  return {
    key: 'repo',
    name,
    builtIn: false,
    revision: 1,
    branch: { name: branch, marker: 'override', override: branch, inherits: 'main' },
    card: { ...card, locator: 'a-very-long-owner-and-repository-locator-without-natural-breaks-abcdefghijk', forge: 'github' },
  };
}

describe('ProjectLinkPanel viewport layout', () => {
  afterEach(async () => { await page.viewport(1280, 800); });

  async function mount(width: number, row: ProjectLinkRowVm, canEdit: boolean) {
    await page.viewport(width, 800);
    await TestBed.configureTestingModule({
      imports: [ProjectLinkPanel],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
    const fixture = TestBed.createComponent(ProjectLinkPanel);
    for (const [key, value] of Object.entries({ rows: [row], emptyText: 'None', linkLabel: 'Link', testid: 'p', canEdit })) {
      fixture.componentRef.setInput(key, value);
    }
    const root = fixture.nativeElement as HTMLElement;
    document.body.appendChild(root);
    await fixture.whenStable();
    return { fixture, root, card: root.querySelector<HTMLElement>('[data-testid="p-card-' + row.name + '"]')! };
  }

  for (const width of [390, 1280]) {
    it(`keeps a long override and its badge readable inside the card at ${width}px`, async () => {
      const branchName = 'longbranch'.repeat(40);
      const { fixture, root, card } = await mount(width, linkRow('a-very-long-repository-name-without-natural-breaks-abcdefghijk', branchName), true);
      try {
        root.style.setProperty('--c-ref', 'rgb(11, 22, 33)');
        root.style.setProperty('--c-body', 'rgb(44, 55, 66)');
        const branch = root.querySelector<HTMLElement>('[data-testid^="p-branch-"]')!;
        expect(getComputedStyle(branch.querySelector<HTMLElement>('.branch')!).color).toBe('rgb(11, 22, 33)');
        expect(getComputedStyle(card.querySelector<HTMLElement>('.value')!).color).toBe('rgb(44, 55, 66)');
        const badge = branch.querySelector<HTMLElement>('fleet-kit-badge')!;
        const label = badge.firstElementChild as HTMLElement;
        const bounds = card.getBoundingClientRect();
        const badgeBounds = badge.getBoundingClientRect();
        expect(branch.textContent).toContain(branchName);
        expect(branch.scrollWidth).toBeLessThanOrEqual(branch.clientWidth + 1);
        expect(badge.textContent?.trim()).toBe('override');
        expect(getComputedStyle(badge).whiteSpace).toBe('nowrap');
        expect(label.scrollWidth).toBeLessThanOrEqual(label.clientWidth + 1);
        expect(badgeBounds.left).toBeGreaterThanOrEqual(bounds.left - 1);
        expect(badgeBounds.right).toBeLessThanOrEqual(bounds.right + 1);
        expect(root.scrollWidth).toBeLessThanOrEqual(width);
      } finally {
        fixture.destroy();
        root.remove();
      }
    });

    it(`keeps the name, the meta line and the top-right actions inside the card at ${width}px`, async () => {
      const name = width === 390 ? 'a-very-long-repository-name-without-natural-breaks-abcdefghijk' : 'repository';
      const { fixture, root, card } = await mount(width, linkRow(name, 'feature/branch'), true);
      try {
        const box = card.getBoundingClientRect();
        const nameEl = root.querySelector<HTMLElement>('[data-testid="p-name-' + name + '"]')!;
        const meta = card.querySelector<HTMLElement>('.meta')!;
        const unlink = root.querySelector<HTMLElement>('[data-testid="p-unlink-' + name + '"]')!;
        const edit = root.querySelector<HTMLElement>('[data-testid="p-edit-branch-' + name + '"]')!;
        for (const element of [nameEl, meta, unlink, edit]) {
          const rect = element.getBoundingClientRect();
          expect(rect.width).toBeGreaterThan(20);
          expect(rect.left).toBeGreaterThanOrEqual(box.left - 1);
          expect(rect.right).toBeLessThanOrEqual(box.right + 1);
        }
        expect(nameEl.scrollWidth).toBeLessThanOrEqual(nameEl.clientWidth + 1);
        // The actions sit at the card's top right, level with the name; the meta line runs below the name.
        expect(unlink.getBoundingClientRect().top).toBeLessThan(nameEl.getBoundingClientRect().bottom);
        expect(box.right - unlink.getBoundingClientRect().right).toBeLessThan(16);
        expect(meta.getBoundingClientRect().top).toBeGreaterThanOrEqual(nameEl.getBoundingClientRect().bottom - 1);
        expect(root.scrollWidth).toBeLessThanOrEqual(width);
      } finally {
        fixture.destroy();
        root.remove();
      }
    });
  }
});

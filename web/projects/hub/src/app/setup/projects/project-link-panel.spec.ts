import { CdkDrag, CdkDropList, type CdkDragDrop } from '@angular/cdk/drag-drop';
import { provideZonelessChangeDetection } from '@angular/core';
import { type ComponentFixture, TestBed } from '@angular/core/testing';
import { By } from '@angular/platform-browser';
import { provideRouter } from '@angular/router';
import { repositoryCard } from '../cards/record-cards.model';
import type { LandingPosition } from './project-landing-order.domain';
import type { LandingSection, LandingSections } from './project-landing-order.model';
import { ProjectLinkPanel } from './project-link-panel';
import type { ProjectLinkRowVm } from './projects.model';

const row = (key: string, name: string): ProjectLinkRowVm => ({
  key,
  name,
  builtIn: false,
  revision: 1,
  branch: { name: 'main', marker: 'inherited', override: null, inherits: 'main' },
  card: repositoryCard(name, ['/setup', 'repositories', key], undefined, { name: 'main', marker: 'inherited' }),
});
const SECTIONS: LandingSections = { ranked: [row('repo_a', 'alpha'), row('repo_b', 'bravo')], unranked: [row('repo_x', 'xray')] };

describe('ProjectLinkPanel', () => {
  async function mount(canEdit: boolean, sections: LandingSections | null = SECTIONS, explainer = '') {
    await TestBed.configureTestingModule({
      imports: [ProjectLinkPanel],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
    const fixture = TestBed.createComponent(ProjectLinkPanel);
    const set = (name: string, value: unknown) => fixture.componentRef.setInput(name, value);
    set('explainer', explainer);
    set('rows', [...SECTIONS.ranked, ...SECTIONS.unranked]);
    set('emptyText', 'None.');
    set('linkLabel', '+ Link');
    set('canEdit', canEdit);
    set('sections', sections);
    set('testid', 'p');
    fixture.detectChanges();
    await fixture.whenStable();
    return fixture;
  }

  const names = (el: HTMLElement, section: string) =>
    [...el.querySelectorAll(`[data-testid="p-${section}"] .name`)].map((node) => node.textContent?.trim());

  /** Fire a drop on one section's list through its real `(cdkDropListDropped)` binding. A pointer drag is an e2e
   * concern; this owns the index arithmetic the event carries. */
  function drop(fixture: ComponentFixture<ProjectLinkPanel>, from: LandingSection, to: LandingSection, key: string, previousIndex: number, currentIndex: number) {
    const lists = fixture.debugElement.queryAll(By.directive(CdkDropList)).map((list) => list.injector.get(CdkDropList));
    const target = lists.find((list) => list.data === to)!;
    const source = lists.find((list) => list.data === from)!;
    target.dropped.emit({ item: { data: key }, previousContainer: source, container: target, previousIndex, currentIndex } as unknown as CdkDragDrop<unknown>);
  }

  it('renders the ranked section first, then "Unranked", in the given order', async () => {
    const el = (await mount(true)).nativeElement as HTMLElement;

    expect(names(el, 'ranked')).toEqual(['alpha', 'bravo']);
    expect(names(el, 'unranked')).toEqual(['xray']);
    expect(el.querySelector('[data-testid="p-unranked-heading"]')?.textContent).toContain('Unranked');
  });

  it('arms dragging only for canEdit; a read-only viewer sees the same two plain sections', async () => {
    const armed = await mount(true);
    expect(armed.debugElement.queryAll(By.directive(CdkDropList))).toHaveLength(2);
    expect(armed.debugElement.queryAll(By.directive(CdkDrag))).toHaveLength(3);
    TestBed.resetTestingModule();

    const plain = await mount(false);
    const el = plain.nativeElement as HTMLElement;
    expect(plain.debugElement.queryAll(By.directive(CdkDropList))).toHaveLength(0);
    expect(plain.debugElement.queryAll(By.directive(CdkDrag))).toHaveLength(0);
    expect(names(el, 'ranked')).toEqual(['alpha', 'bravo']);
    expect(names(el, 'unranked')).toEqual(['xray']);
  });

  it('emits the one position a drop asks for, and nothing for a drop that changes nothing', async () => {
    const fixture = await mount(true);
    const emitted: LandingPosition[] = [];
    fixture.componentInstance.reposition.subscribe((request) => emitted.push(request));

    drop(fixture, 'unranked', 'ranked', 'repo_x', 0, 1);
    drop(fixture, 'ranked', 'unranked', 'repo_a', 0, 0);
    drop(fixture, 'ranked', 'ranked', 'repo_b', 1, 1);

    expect(emitted).toEqual([
      { repository: 'repo_x', afterRepository: 'repo_a' },
      { repository: 'repo_a', unranked: true },
    ]);
  });

  it('lists the rows flat without sections', async () => {
    const el = (await mount(true, null)).nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="p-ranked"]')).toBeNull();
    expect(el.querySelectorAll('[data-testid="p-rows"] .name')).toHaveLength(3);
  });

  it('disables the drag of a row whose reposition is in flight, and re-arms it once the move settles', async () => {
    const fixture = await mount(true);
    const drags = () => fixture.debugElement.queryAll(By.directive(CdkDrag)).map((node) => node.injector.get(CdkDrag).disabled);
    expect(drags()).toEqual([false, false, false]);

    fixture.componentRef.setInput('pendingRepositionKeys', new Set(['repo_b']));
    fixture.detectChanges();
    expect(drags()).toEqual([false, true, false]);

    fixture.componentRef.setInput('pendingRepositionKeys', new Set());
    fixture.detectChanges();
    expect(drags()).toEqual([false, false, false]);
  });

  it('renders each link as a card whose name alone links to the record', async () => {
    const el = (await mount(false)).nativeElement as HTMLElement;
    const card = el.querySelector<HTMLElement>('[data-testid="p-card-alpha"]')!;
    const name = el.querySelector<HTMLAnchorElement>('[data-testid="p-name-alpha"]')!;

    expect(card.closest('app-repository-card')).not.toBeNull();
    expect(name.tagName).toBe('A');
    expect(name.getAttribute('href')).toBe('/setup/repositories/repo_a');
    expect(card.querySelectorAll('a')).toHaveLength(1);
    expect(el.querySelector('[data-testid="p-branch-alpha"]')?.textContent).toContain('inherited');
  });

  it('marks ranked cards with the ranked accent, unranked ones not', async () => {
    const el = (await mount(true)).nativeElement as HTMLElement;
    const ranked = (name: string) => el.querySelector(`[data-testid="p-card-${name}"]`)!.classList.contains('ranked');

    expect([ranked('alpha'), ranked('bravo'), ranked('xray')]).toEqual([true, true, false]);
  });

  it('puts a grip only on draggable cards', async () => {
    const armed = (await mount(true)).nativeElement as HTMLElement;
    expect(armed.querySelectorAll('app-reorder-grip')).toHaveLength(3);
    TestBed.resetTestingModule();

    expect(((await mount(false)).nativeElement as HTMLElement).querySelectorAll('app-reorder-grip')).toHaveLength(0);
    TestBed.resetTestingModule();

    expect(((await mount(true, null)).nativeElement as HTMLElement).querySelectorAll('app-reorder-grip')).toHaveLength(0);
  });

  describe('with nothing ranked', () => {
    const UNRANKED: LandingSections = { ranked: [], unranked: SECTIONS.ranked };

    it('shows the placeholder, with the drag hint, when the viewer may edit', async () => {
      const el = (await mount(true, UNRANKED)).nativeElement as HTMLElement;
      const placeholder = el.querySelector('[data-testid="p-ranked-empty"]');
      expect(placeholder?.textContent).toContain('No landing order yet');
      expect(placeholder?.textContent).toContain('Drag a repository here');
      expect(el.querySelector('[data-testid="p-ranked"]')?.contains(placeholder)).toBe(true);
    });

    it('shows the placeholder without the drag hint to a read-only viewer', async () => {
      const el = (await mount(false, UNRANKED)).nativeElement as HTMLElement;
      const placeholder = el.querySelector('[data-testid="p-ranked-empty"]');
      expect(placeholder?.textContent).toContain('No landing order yet');
      expect(placeholder?.textContent).not.toContain('Drag');
    });

    it('hides the placeholder once a repository is ranked', async () => {
      const fixture = await mount(true, UNRANKED);
      fixture.componentRef.setInput('sections', SECTIONS);
      await fixture.whenStable();
      expect((fixture.nativeElement as HTMLElement).querySelector('[data-testid="p-ranked-empty"]')).toBeNull();
    });

    it('turns a drop onto the empty landing order into a reposition', async () => {
      const fixture = await mount(true, UNRANKED);
      const emitted: LandingPosition[] = [];
      fixture.componentInstance.reposition.subscribe((request) => emitted.push(request));

      drop(fixture, 'unranked', 'ranked', 'repo_b', 1, 0);

      expect(emitted).toEqual([{ repository: 'repo_b', afterRepository: null }]);
    });
  });

  describe('top bar', () => {
    const top = (el: HTMLElement) => el.querySelector('.top');

    it('shows the explainer and the Link button together', async () => {
      const el = (await mount(true, null, 'Repositories belong to the tenant.')).nativeElement as HTMLElement;
      expect(el.querySelector('[data-testid="p-explainer"]')?.textContent).toContain('belong to the tenant');
      expect(el.querySelector('[data-testid="p-link"]')).not.toBeNull();
    });

    it('carries only the Link button without an explainer', async () => {
      const el = (await mount(true, null)).nativeElement as HTMLElement;
      expect(top(el)).not.toBeNull();
      expect(el.querySelector('[data-testid="p-explainer"]')).toBeNull();
      expect(el.querySelector('[data-testid="p-link"]')).not.toBeNull();
    });

    it('carries only the explainer for a viewer who may not edit, and is gone with neither', async () => {
      let el = (await mount(false, null, 'Text.')).nativeElement as HTMLElement;
      expect(el.querySelector('[data-testid="p-explainer"]')).not.toBeNull();
      expect(el.querySelector('[data-testid="p-link"]')).toBeNull();
      TestBed.resetTestingModule();

      el = (await mount(false, null)).nativeElement as HTMLElement;
      expect(top(el)).toBeNull();
    });
  });
});

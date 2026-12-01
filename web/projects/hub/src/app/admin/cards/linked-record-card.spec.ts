import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';

import { LinkedRecordCard } from './linked-record-card';
import { type RecordCardVm, repositoryCard, workSourceCard } from './record-cards.model';
import { RepositoryCard } from './repository-card';
import { WorkSourceCard } from './work-source-card';

const base = { route: ['/admin', 'x', 'k'], retired: false } as const;
const CARDS: Record<string, RecordCardVm> = {
  repository: { ...base, type: 'repository', name: 'blizzard', locator: 'acme/blizzard', forge: 'github', branch: { name: 'main', marker: 'base' } },
  work_source: { ...base, type: 'work_source', name: 'jira', provider: 'jira', locator: 'acme', forge: null, flags: ['edits'], builtIn: false },
  forge: { ...base, type: 'forge', name: 'github', kind: 'github', host: 'github.com' },
  credential: { ...base, type: 'credential', name: 'app', binding: 'app-binding', forge: 'github' },
  secret: { ...base, type: 'secret', name: 'token', references: 0 },
  plain: { ...base, type: 'plain', name: 'thing', detail: 'some detail' },
};

describe('LinkedRecordCard', () => {
  async function mount(card: RecordCardVm) {
    await TestBed.configureTestingModule({
      imports: [LinkedRecordCard],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
    const fixture = TestBed.createComponent(LinkedRecordCard);
    fixture.componentRef.setInput('card', card);
    fixture.componentRef.setInput('testid', 'c');
    fixture.componentRef.setInput('nameTestid', 'c-name');
    await fixture.whenStable();
    return fixture.nativeElement as HTMLElement;
  }

  it.each([
    ['repository', 'app-repository-card', 'acme/blizzard'],
    ['work_source', 'app-work-source-card', 'edits'],
    ['forge', 'app-forge-card', 'github.com'],
    ['credential', 'app-credential-card', 'app-binding'],
    ['secret', 'app-secret-card', 'unreferenced'],
    ['plain', 'app-record-card', 'some detail'],
  ])('renders a %s as its typed card', async (type, selector, meta) => {
    const el = await mount(CARDS[type]);
    const card = el.querySelector<HTMLElement>('[data-testid="c"]')!;
    expect(card.closest(selector)).not.toBeNull();
    expect(card.textContent).toContain(meta);
  });

  it('links only the name to the record', async () => {
    const el = await mount(CARDS['forge']);
    const name = el.querySelector<HTMLAnchorElement>('[data-testid="c-name"]')!;
    expect(name.tagName).toBe('A');
    expect(name.getAttribute('href')).toBe('/admin/x/k');
    expect(el.querySelectorAll('a')).toHaveLength(1);
  });

  it('leaves the name plain without a route, and badges a retired record', async () => {
    const el = await mount({ ...CARDS['secret'], route: null, retired: true });
    expect(el.querySelector('[data-testid="c-name"]')?.tagName).toBe('SPAN');
    expect(el.textContent).toContain('retired');
  });
});

@Component({
  imports: [RepositoryCard, WorkSourceCard],
  template: `
    <app-repository-card [card]="repository" accent="ranked" testid="repo">
      <span recordCardLead data-testid="lead">grip</span>
      <span recordCardActions data-testid="action">Unlink</span>
    </app-repository-card>
    <app-work-source-card [card]="builtIn" testid="hub" />
  `,
})
class SlotHost {
  readonly repository = repositoryCard('blizzard', null, undefined, { name: 'rust', marker: 'override' });
  readonly builtIn = workSourceCard('hub', null, undefined, true);
}

describe('typed record cards', () => {
  async function mount() {
    await TestBed.configureTestingModule({ imports: [SlotHost], providers: [provideZonelessChangeDetection()] }).compileComponents();
    const fixture = TestBed.createComponent(SlotHost);
    await fixture.whenStable();
    return fixture.nativeElement as HTMLElement;
  }

  it('pass the lead and actions slots through to the card shell, and the accent onto it', async () => {
    const el = await mount();
    const card = el.querySelector<HTMLElement>('[data-testid="repo"]')!;
    expect(card.tagName).toBe('APP-RECORD-CARD');
    expect(card.classList.contains('ranked')).toBe(true);
    expect(card.firstElementChild?.getAttribute('data-testid')).toBe('lead');
    expect(card.querySelector('.actions [data-testid="action"]')).not.toBeNull();
    expect(card.textContent).toContain('rust');
    expect(card.textContent).toContain('override');
  });

  it('set "· built-in" beside the built-in source\'s name and hide the empty slots', async () => {
    const el = await mount();
    const card = el.querySelector<HTMLElement>('[data-testid="hub"]')!;
    expect(card.querySelector('.head .aside')?.textContent).toContain('built-in');
    expect(card.textContent).toContain('linked to every project');
    expect(card.querySelector('.actions')?.children).toHaveLength(0);
  });
});

import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { vi } from 'vitest';

import type { ConfigChange } from '../../core/config-history/config-history.domain';
import { ChangesFeedView } from './changes-feed-view';
import { feedChange, feedDays, feedFilterOptions, type FeedFilterChoice, KIND_OPTIONS } from './changes-feed.model';

function change(id: number, overrides: Partial<ConfigChange> = {}): ConfigChange {
  return {
    id, revision: 2, actor: 'u1', door: 'cli', actor_name: 'Alice', apply_id: null, record_label: null, op: 'edit',
    record_kind: 'repository', record_key: 'winter', recorded_at: '2026-03-10T09:00:00',
    diff: [{ field: 'base_branch', old: 'master', new: 'main', old_label: null, new_label: null }],
    ...overrides,
  };
}

const wide = change(1, {
  diff: Array.from({ length: 6 }, (_, i) => ({ field: `f${i}`, old: 'a', new: 'b', old_label: null, new_label: null })),
});

describe('ChangesFeedView', () => {
  let observed: Element[];
  beforeEach(() => {
    observed = [];
    vi.stubGlobal('IntersectionObserver', class {
      observe(el: Element) { observed.push(el); }
      unobserve() { /* nothing observed to drop */ }
      disconnect() { /* nothing observed to drop */ }
    });
    TestBed.configureTestingModule({ imports: [ChangesFeedView], providers: [provideZonelessChangeDetection(), provideRouter([])] });
  });
  afterEach(() => vi.unstubAllGlobals());

  async function render(inputs: Record<string, unknown> = {}) {
    const fixture = TestBed.createComponent(ChangesFeedView);
    const cards = [feedChange(change(2, { op: 'create' }), new Map()), feedChange(wide, new Map())];
    const all: Record<string, unknown> = {
      days: feedDays(cards, new Date(2026, 2, 10, 12)), state: 'ready', emptyText: 'none', kindOptions: KIND_OPTIONS,
      filterOptions: feedFilterOptions(cards, { actor: '', door: '', op: '' }), selected: { kind: '', actor: '', door: '', op: '' }, loaded: 2, shown: 2, total: 9,
      hasMore: true, ...inputs,
    };
    for (const [name, value] of Object.entries(all)) fixture.componentRef.setInput(name, value);
    await fixture.whenStable();
    return { fixture, root: fixture.nativeElement as HTMLElement };
  }

  it('renders four filters, day headings, cards with op glyph colour and diffs, and the loaded count', async () => {
    const { root } = await render();
    expect(root.querySelectorAll('fleet-kit-select')).toHaveLength(4);
    expect(root.querySelector('.day-head')?.textContent).toBe('Today');
    const cards = root.querySelectorAll<HTMLElement>('[data-testid="admin-change"]');
    expect(cards).toHaveLength(2);
    expect(cards[0].querySelector<HTMLElement>('.icon')!.style.color).toBe('var(--green)');
    expect(cards[0].querySelector('.old')).toBeNull();
    expect(cards[0].querySelector('.diff-row')?.textContent).toContain('main');
    expect(cards[1].querySelector('.old')?.textContent).toBe('a');
    expect(cards[0].textContent).toContain('by Alice via cli');
    expect(root.querySelector('[data-testid="admin-changes-foot"]')?.textContent).toContain('Showing 2 of 9 changes');
  });

  it('folds a long diff behind "+N more" and asks to expand it', async () => {
    const { fixture, root } = await render();
    const card = root.querySelectorAll<HTMLElement>('[data-testid="admin-change"]')[1];
    expect(card.querySelectorAll('.diff-row')).toHaveLength(3);
    const expanded: number[] = [];
    fixture.componentInstance.expand.subscribe((id) => expanded.push(id));
    const more = card.querySelector<HTMLButtonElement>('button.more')!;
    expect(more.textContent).toContain('+3 more');
    more.click();
    expect(expanded).toEqual([1]);

    const open = await render({ expanded: new Set([1]) });
    expect(open.root.querySelectorAll('[data-testid="admin-change"]')[1].querySelectorAll('.diff-row')).toHaveLength(6);
  });

  it('marks a deep-linked card and notes one not among the loaded changes', async () => {
    const { root } = await render({ selectedKey: '1', deepLinkMissing: false });
    expect(root.querySelectorAll('.ch.target')).toHaveLength(1);
    const missing = await render({ selectedKey: '77', deepLinkMissing: true });
    expect(missing.root.querySelector('[data-testid="admin-changes-deeplink-missing"]')?.textContent).toContain('Change 77');
  });

  it('says a client-side filter covers only the loaded changes while more remain', async () => {
    const { root } = await render({ clientFiltered: true, shown: 1 });
    expect(root.querySelector('[data-testid="admin-changes-foot"]')?.textContent).toContain('Filtering the 2 most recent');
  });

  it('keeps paging open when the loaded-only filters match nothing', async () => {
    const { root } = await render({ days: [], clientFiltered: true, shown: 0, emptyText: 'No changes match these filters.' });
    expect(root.querySelector('[data-testid="admin-changes-empty"]')?.textContent).toBe('No changes match these filters.');
    expect(root.querySelector('[data-testid="admin-changes-foot"]')?.textContent).toContain('scroll or Load older');
    expect(root.querySelector('[data-testid="admin-changes-load-older"]')).not.toBeNull();
    expect(observed).toEqual([root.querySelector('.sentinel')]);
  });

  it('asks for older changes from the button and from the scroll sentinel', async () => {
    const { fixture, root } = await render();
    let asks = 0;
    fixture.componentInstance.loadOlder.subscribe(() => asks++);
    root.querySelector<HTMLElement>('[data-testid="admin-changes-load-older"]')!.click();
    expect(asks).toBe(1);
    expect(observed).toEqual([root.querySelector('.sentinel')]);
  });

  it('emits a filter choice by field', async () => {
    const { fixture, root } = await render();
    const choices: FeedFilterChoice[] = [];
    fixture.componentInstance.choose.subscribe((c) => choices.push(c));
    root.querySelector<HTMLElement>('[data-testid="changes-door-filter"] button, button[data-testid="changes-door-filter"]')?.click();
    await fixture.whenStable();
    document.querySelector<HTMLElement>('[data-testid="changes-door-cli"]')?.click();
    expect(choices).toEqual([{ field: 'door', value: 'cli' }]);
  });
});

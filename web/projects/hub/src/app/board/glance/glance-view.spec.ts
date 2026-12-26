import { signal, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { FLEET_MARKS, NO_FLEET_MARKS, type Urgency } from 'fleet/core';
import type { KitAsyncStateValue } from 'fleet/kit';
import { QueryClient, provideTanStackQuery } from '@tanstack/angular-query-experimental';
import { TenantContext } from '../../core/auth/tenant-context';

import type { GlanceListGroups, GlanceRow } from './glance-board.model';
import { GlanceView, type Vitals } from './glance-view';

const VITALS: Vitals = {
  needsYou: 0,
  running: 0,
  ready: 0,
  done: 0,
  runnersUpLabel: '0/0',
};

const EMPTY: GlanceListGroups = { live: [], ready: [], backlog: [], done: [] };

/** A running card with nothing spent, no runner, and no work items, unless a case says otherwise. */
const row = (fields: Partial<GlanceRow> = {}): GlanceRow => ({
  chunkId: 'ch_01row0000000000000000000000',
  shortId: 'C-0001',
  lane: 'running',
  status: 'running',
  laneStatus: 'running',
  statusWord: null,
  node: 'build',
  nodeId: '',
  terminal: false,
  graphId: 'gr_1',
  graphName: null,
  graphProgress: [],
  completedAt: null,
  runner: null,
  gated: false,
  ask: null,
  lines: [],
  itemsRead: true,
  costUsd: 0,
  costPartial: false,
  estimatedCostUsd: null,
  projectColor: null,
  ...fields,
});

const text = (el: Element | null | undefined): string | undefined => el?.textContent?.replace(/\s+/g, ' ').trim();

describe('GlanceView', () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [GlanceView],
      providers: [provideZonelessChangeDetection(), provideRouter([]), provideTanStackQuery(new QueryClient()), { provide: TenantContext, useValue: { current: signal(null) } }],
    }).compileComponents();
  });

  function render(list: Partial<GlanceListGroups> = {}, listState: KitAsyncStateValue = 'ready', spendState: KitAsyncStateValue = 'ready') {
    const fixture = TestBed.createComponent(GlanceView);
    fixture.componentRef.setInput('vitals', VITALS);
    fixture.componentRef.setInput('list', { ...EMPTY, ...list });
    fixture.componentRef.setInput('listState', listState);
    fixture.componentRef.setInput('spendState', spendState);
    return fixture;
  }

  async function cards(list: Partial<GlanceListGroups>): Promise<HTMLElement[]> {
    const fixture = render(list);
    await fixture.whenStable();
    return [...(fixture.nativeElement as HTMLElement).querySelectorAll<HTMLElement>('[data-testid="glance-card"]')];
  }

  it('shows a blocked marking on a ready card and omits it on an unblocked card', async () => {
    const rendered = await cards({ ready: [row({ lane: 'ready', status: 'ready', blocked: { label: 'C-NGDA', counted: false, title: 'ch_prerequisite', state: 'running' } }), row({ lane: 'ready', status: 'ready' })] });
    const marking = rendered[0].querySelector('[data-testid="chunk-blocked-by"]');
    expect(text(marking)).toBe('blocked by C-NGDA (running)');
    expect(marking?.getAttribute('title')).toBe('ch_prerequisite');
    expect(rendered[1].querySelector('[data-testid="chunk-blocked-by"]')).toBeNull();
  });

  it('shows blocked alone when the blocker label is empty', async () => {
    const [card] = await cards({ ready: [row({ blocked: { label: '', counted: false, title: '', state: null } })] });
    expect(text(card.querySelector('[data-testid="chunk-blocked-by"]'))).toBe('blocked');
  });

  it('allows a long blocker to shrink with an ellipsis while retaining its full title', async () => {
    const label = 'a-very-long-blocker-reference-that-exceeds-a-phone-width';
    const [card] = await cards({ ready: [row({ blocked: { label, counted: false, title: label, state: null } })] });
    const marking = card.querySelector<HTMLElement>('[data-testid="chunk-blocked-by"]')!;
    const style = getComputedStyle(card.querySelector('fleet-chunk-blocked')!);
    expect(marking.title).toBe(label);
    expect(style.textOverflow).toBe('ellipsis');
    expect(style.minWidth).toBe('0px');
  });

  it('shows non-default urgency only on unfinished cards without changing row order', async () => {
    const urgent = { id: 'u', name: 'Urgent', slug: 'urgent', default: false, emoji: '🔥', color: 'red', icon: null } as Urgency;
    const normal = { ...urgent, id: 'n', name: 'Normal', default: true } as Urgency;
    const ref = { id: 'u', slug: 'urgent' };
    const fixture = render({ live: [row({ chunkId: 'a', urgency: ref }), row({ chunkId: 'b', urgency: { id: 'n', slug: 'normal' } })], done: [row({ chunkId: 'c', terminal: true, urgency: ref })] });
    fixture.componentRef.setInput('urgencies', [urgent, normal]);
    await fixture.whenStable();
    const cards = [...(fixture.nativeElement as HTMLElement).querySelectorAll('[data-testid="glance-card"]')];
    expect(cards.map((card) => card.getAttribute('data-chunk'))).toEqual(['a', 'b', 'c']);
    expect(cards.map((card) => card.querySelector('.banner-label')?.textContent?.trim() ?? null)).toEqual(['Urgent', null, null]);
  });

  it("shows the image mark of a row's (pending) urgency from the icon URL map", async () => {
    const imaged = { id: 'p', name: 'Pending', slug: 'pending', default: false, emoji: null, color: 'red', icon: { digest: 'd', mediaType: 'image/png' } } as Urgency;
    const fixture = render({ live: [row({ chunkId: 'a', urgency: { id: 'p', slug: 'pending' } })] });
    fixture.componentRef.setInput('urgencies', [imaged]);
    fixture.componentRef.setInput('urgencyIconUrls', { p: 'blob:pending' });
    await fixture.whenStable();
    expect((fixture.nativeElement as HTMLElement).querySelector('[data-testid="glance-card"] img.mark')?.getAttribute('src')).toBe('blob:pending');
  });

  it('renders the five vitals', async () => {
    const fixture = render();
    fixture.componentRef.setInput('vitals', { needsYou: 2, running: 3, ready: 4, done: 5, runnersUpLabel: '1/2' });
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    const vital = (id: string) => text(el.querySelector(`[data-testid="${id}"] .cell-count`));
    expect([vital('vital-needs-you'), vital('vital-running'), vital('vital-ready'), vital('vital-done-today'), vital('vital-runners-up')]).toEqual([
      '2',
      '3',
      '4',
      '5',
      '1/2',
    ]);
    expect(text(el.querySelector('[data-testid="vital-done-today"] .cell-caption'))).toBe('Done');
  });

  it('uses the supplied policy heading without showing policy prose', async () => {
    const fixture = render();
    fixture.componentRef.setInput('donePolicy', { heading: 'Finished', explanation: 'Server-selected completed work', cutoffs: [] });
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;
    expect(text(el.querySelector('[data-testid="vital-done-today"] .cell-caption'))).toBe('Finished');
    expect(text(el.querySelector('[data-testid="glance-done-divider"]'))).toContain('Finished');
    expect(el.textContent).not.toContain('Server-selected completed work');
    el.querySelector<HTMLElement>('[data-testid="vital-done-today"]')?.click();
    await fixture.whenStable();
    expect(el.querySelector('[data-testid="glance-done-divider"]')).toBeNull();
    expect(text(el.querySelector('[data-testid="vital-done-today"] .cell-caption'))).toBe('Finished');
    expect(el.textContent).not.toContain('Server-selected completed work');
  });

  it('shows the list\'s loading, error, and empty states in place of the list', async () => {
    const fixture = render({}, 'loading');
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('[data-testid="glance-list-loading"]')).not.toBeNull();
    expect(el.querySelector('[data-testid="glance-list"]')).toBeNull();

    fixture.componentRef.setInput('listState', 'error');
    await fixture.whenStable();
    expect(el.querySelector('[data-testid="glance-list-error"]')).not.toBeNull();

    fixture.componentRef.setInput('listState', 'empty');
    await fixture.whenStable();
    expect(text(el.querySelector('[data-testid="glance-list-empty"]'))).toContain('NOTHING ON THE BOARD');
  });

  it('shows the spend panel\'s own loading placeholder distinctly from its error state', async () => {
    const fixture = render({}, 'ready', 'loading');
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="glance-spend-loading"]')).not.toBeNull();
    expect(el.querySelector('[data-testid="glance-spend-loading"]')?.classList.contains('inline')).toBe(true);
    expect(el.querySelector('[data-testid="glance-spend-row"]')).toBeNull();

    fixture.componentRef.setInput('spendState', 'error');
    await fixture.whenStable();
    expect(el.querySelector('[data-testid="glance-spend-error"]')).not.toBeNull();
    expect(el.querySelector('[data-testid="glance-spend-error"]')?.classList.contains('inline')).toBe(true);

    fixture.componentRef.setInput('spendState', 'empty');
    await fixture.whenStable();
    expect(text(el.querySelector('[data-testid="glance-spend-empty"]'))).toBe('—');
    expect(el.querySelector('[data-testid="glance-spend-empty"]')?.classList.contains('inline')).toBe(true);
  });

  it('renders live, then READY, the divider, BACKLOG, the divider, then done, as one list', async () => {
    const fixture = render({
      live: [row({ chunkId: 'ch_live' })],
      ready: [row({ chunkId: 'ch_ready', lane: 'ready', status: 'ready' })],
      backlog: [row({ chunkId: 'ch_backlog', lane: 'notready', status: 'not_ready' })],
      done: [row({ chunkId: 'ch_done', lane: 'done', status: 'done' })],
    });
    await fixture.whenStable();
    const items = [...(fixture.nativeElement as HTMLElement).querySelectorAll('[data-testid="glance-list"] > li')];

    expect(items.map((li) => li.getAttribute('data-chunk') ?? li.getAttribute('data-testid'))).toEqual([
      'ch_live',
      'ch_ready',
      'glance-ready-divider',
      'ch_backlog',
      'glance-done-divider',
      'ch_done',
    ]);
  });

  it('keeps both dividers with nothing either side of them', async () => {
    const fixture = render({ live: [row()] });
    await fixture.whenStable();

    expect((fixture.nativeElement as HTMLElement).querySelector('[data-testid="glance-ready-divider"]')).not.toBeNull();
    expect((fixture.nativeElement as HTMLElement).querySelector('[data-testid="glance-done-divider"]')).not.toBeNull();
  });

  it('meta-lines a card with its node and holding runner, host and name each their own span', async () => {
    const [card] = await cards({ live: [row({ node: 'review', runner: { id: 'rn_1', host: 'atlas', name: 'r-claude' } })] });

    expect(text(card.querySelector('.step'))).toBe('review');
    expect(text(card.querySelector('[data-testid="glance-runner"] .r-host'))).toBe('atlas');
    expect(text(card.querySelector('[data-testid="glance-runner"] .r-name'))).toBe('r-claude');
    expect(text(card.querySelector('[data-testid="glance-runner"]'))).toBe('atlas/r-claude');
  });

  it('names a runner with no known host by its name alone, and no runner at all where none holds it', async () => {
    const [hostless, idle] = await cards({
      live: [row({ chunkId: 'ch_a', runner: { id: 'rn_1', host: null, name: 'r-claude' } }), row({ chunkId: 'ch_b' })],
    });

    expect(hostless.querySelector('.r-host')).toBeNull();
    expect(text(hostless.querySelector('[data-testid="glance-runner"]'))).toBe('r-claude');
    expect(idle.querySelector('[data-testid="glance-runner"]')).toBeNull();
  });

  it('pills an open gate, words a paused status, and carries an open ask under the card', async () => {
    const [card] = await cards({ live: [row({ gated: true, statusWord: 'paused', ask: 'Which branch?' })] });

    expect(text(card.querySelector('.gate'))).toBe('gate');
    expect(text(card.querySelector('[data-testid="glance-row-status"]'))).toBe('paused');
    expect(text(card.querySelector('[data-testid="glance-ask"]'))).toBe('Which branch?');
  });

  it('carries no gate, status word, or ask where the row has none', async () => {
    const [card] = await cards({ live: [row()] });

    expect(card.querySelector('.gate')).toBeNull();
    expect(card.querySelector('[data-testid="glance-row-status"]')).toBeNull();
    expect(card.querySelector('[data-testid="glance-ask"]')).toBeNull();
  });

  it('tints a card with its project color and edges it with its status color', async () => {
    const [tinted, plain] = await cards({ live: [row({ chunkId: 'ch_a', projectColor: 'teal' }), row({ chunkId: 'ch_b' })] });

    expect(tinted.classList).toContain('tinted');
    expect(tinted.style.getPropertyValue('--project-tint')).not.toBe('');
    expect(tinted.style.getPropertyValue('--status-color')).not.toBe('');
    expect(plain.classList).not.toContain('tinted');
  });

  it('links each card to its chunk\'s detail page', async () => {
    const [card] = await cards({ live: [row({ chunkId: 'ch_01link', shortId: 'C-LINK', ask: 'Choose a direction' })] });

    const hit = card.querySelector('a.hit');
    expect(hit?.getAttribute('href')).toContain('/board/chunk/ch_01link');
    expect(hit?.getAttribute('aria-label')).toBe('Open chunk C-LINK');
    const ask = card.querySelector('[data-testid="glance-ask"]');
    expect(ask?.textContent).toContain('Choose a direction');
    expect(ask?.closest('a')).toBeNull();
  });

  it("renders a card's and the spend panel's own entirely-estimated figure as the estimate alone, marked ~", async () => {
    const fixture = render({ live: [row({ estimatedCostUsd: 0.07 })] });
    fixture.componentRef.setInput('spend', {
      since: '2026-07-20T00:00:00Z',
      input_tokens: 900,
      output_tokens: 400,
      cache_read_tokens: 0,
      cache_create_tokens: 0,
      cost_usd: 0,
      cost_partial: false,
      estimated_cost_usd: 0.07,
    });
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(text(el.querySelector('[data-testid="glance-cost"]'))).toBe('~$0.07');
    expect(text(el.querySelector('[data-testid="glance-spend-value"] .part'))).toBe('~$0.07');
  });

  it('adds a Yesterday row under Today once the yesterday read lands', async () => {
    const spend = {
      since: '2026-07-20T00:00:00Z',
      until: '2026-07-20T12:00:00Z',
      input_tokens: 1_000,
      output_tokens: 500,
      cache_read_tokens: 9_000,
      cache_create_tokens: 0,
      cost_usd: 1.5,
      cost_partial: false,
      estimated_cost_usd: null,
    };
    const fixture = render();
    fixture.componentRef.setInput('spend', spend);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('[data-testid="glance-spend-yesterday"]')).toBeNull();

    fixture.componentRef.setInput('spendYesterday', { ...spend, cost_usd: 3 });
    await fixture.whenStable();
    expect(text(el.querySelector('[data-testid="glance-spend-yesterday"] .part'))).toBe('$3.00');
    expect([...el.querySelectorAll('[data-testid="glance-spend-row"] .label')].map(text)).toEqual(['Today', 'Yesterday']);
  });

  it('folds a billed cost and its own estimate into one card figure, marked ~', async () => {
    const [card] = await cards({ live: [row({ costUsd: 0.05, estimatedCostUsd: 2 })] });

    expect(text(card.querySelector('[data-testid="glance-cost"]'))).toBe('~$2.05');
  });

  it('renders no ~ marker for a chunk/spend read with no estimate', async () => {
    const fixture = render({ live: [row({ costUsd: 2.03 })] });
    fixture.componentRef.setInput('spend', {
      since: '2026-07-20T00:00:00Z',
      input_tokens: 900,
      output_tokens: 400,
      cache_read_tokens: 0,
      cache_create_tokens: 0,
      cost_usd: 18.4,
      cost_partial: false,
    });
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(text(el.querySelector('[data-testid="glance-cost"]'))).toBe('$2.03');
    expect(text(el.querySelector('[data-testid="glance-spend-row"]'))).toContain('$18.40');
  });

  it('renders no cost figure on a card that has spent nothing and carries no estimate', async () => {
    const [card] = await cards({ live: [row()] });

    expect(card.querySelector('[data-testid="glance-cost"]')).toBeNull();
  });

  it("leads a card with its work item's label and title", async () => {
    const [card] = await cards({ live: [row({ lines: [{ label: 'toy-web#6', title: 'Announce form errors', url: null }] })] });

    expect(text(card.querySelector('[data-testid="glance-work-ref"]'))).toBe('toy-web#6');
    expect(text(card.querySelector('[data-testid="glance-title"]'))).toBe('Announce form errors');
  });

  it("holds a card's title in a skeleton until its work items are read", async () => {
    const [card] = await cards({ ready: [row({ lines: [{ label: 'toy-api#1', title: null, url: null }], itemsRead: false })] });

    expect(text(card.querySelector('[data-testid="glance-work-ref"]'))).toBe('toy-api#1');
    expect(card.querySelector('[data-testid="glance-title-skeleton"]')).not.toBeNull();
    expect(card.querySelector('[data-testid="glance-title"]')).toBeNull();
  });

  it('heads a card with no work item with its short id alone, and no empty work-ref', async () => {
    const [card] = await cards({ ready: [row({ shortId: 'C-0007' })] });

    expect(text(card.querySelector('.head'))).toBe('C-0007');
    expect(card.querySelector('[data-testid="glance-work-ref"]')).toBeNull();
  });

  it("names a grouped chunk's later work items each under its own label", async () => {
    const [card] = await cards({
      ready: [
        row({
          lines: [
            { label: 'toy-api#1', title: 'Rate-limit login', url: null },
            { label: 'toy-web#3', title: 'Drop moment.js', url: null },
          ],
        }),
      ],
    });

    expect([...card.querySelectorAll('[data-testid="glance-work-ref"]')].map(text)).toEqual(['toy-api#1', 'toy-web#3']);
    expect([...card.querySelectorAll('[data-testid="glance-title"]')].map(text)).toEqual(['Rate-limit login', 'Drop moment.js']);
  });

  it("names a card's step with its graph when the hub names the graph, and bare when it names none", async () => {
    const [named, bare] = await cards({ live: [row({ chunkId: 'ch_a', graphName: 'adv-dwf' }), row({ chunkId: 'ch_b' })] });

    expect(text(named.querySelector('.step'))).toBe('adv-dwf/build');
    expect(text(bare.querySelector('.step'))).toBe('build');
  });

  it('carries the node strip on a card mid-graph, at its current node, and none on a finished card', async () => {
    const [running, done] = await cards({
      live: [row({ chunkId: 'ch_run', nodeId: 'nd_build', graphProgress: [{ nodeId: 'nd_build', name: 'build', state: 'current' }] })],
      done: [row({ chunkId: 'ch_done', lane: 'done', status: 'done', terminal: true, graphProgress: [{ nodeId: 'nd_build', name: 'build', state: 'passed' }] })],
    });

    expect(running.querySelector('[data-testid="node-strip"] .block')?.getAttribute('data-state')).toBe('current');
    expect(done.querySelector('[data-testid="node-strip"]')).toBeNull();
  });

  it('stamps a done card with its completion, and no other card', async () => {
    const [live, done] = await cards({
      live: [row({ chunkId: 'ch_live' })],
      done: [row({ chunkId: 'ch_done', lane: 'done', status: 'done', terminal: true, completedAt: '2026-07-16T11:00:00.000Z' })],
    });

    expect(done.querySelector('[data-testid="glance-done-at"]')).not.toBeNull();
    expect(done.querySelector('[data-testid="glance-done-age"]')?.textContent).toMatch(/^\[.+\]$/);
    expect(live.querySelector('[data-testid="glance-done-at"]')).toBeNull();
    expect(live.querySelector('[data-testid="glance-done-age"]')).toBeNull();
  });

  describe('the vitals filter', () => {
    const LIST: Partial<GlanceListGroups> = {
      live: [row({ chunkId: 'ch_needs', lane: 'needs', status: 'needs_human' }), row({ chunkId: 'ch_run' })],
      ready: [row({ chunkId: 'ch_ready', lane: 'ready', status: 'ready' })],
      backlog: [row({ chunkId: 'ch_backlog', lane: 'notready', status: 'not_ready' })],
      done: [row({ chunkId: 'ch_done', lane: 'done', status: 'done', terminal: true })],
    };

    const listed = (el: HTMLElement) =>
      [...el.querySelectorAll('[data-testid="glance-list"] > li')].map((li) => li.getAttribute('data-chunk') ?? li.getAttribute('data-testid'));

    async function tap(fixture: ReturnType<typeof render>, id: string): Promise<HTMLButtonElement> {
      const tile = (fixture.nativeElement as HTMLElement).querySelector<HTMLButtonElement>(`[data-testid="${id}"]`)!;
      tile.click();
      await fixture.whenStable();
      return tile;
    }

    it('narrows the list to one vital, dropping the dividers, and clears on a second tap', async () => {
      const fixture = render(LIST);
      await fixture.whenStable();
      const el = fixture.nativeElement as HTMLElement;

      const tile = await tap(fixture, 'vital-running');
      expect(listed(el)).toEqual(['ch_run']);
      expect(tile.getAttribute('aria-pressed')).toBe('true');
      expect(tile.classList).toContain('on');

      await tap(fixture, 'vital-running');
      expect(listed(el)).toContain('glance-ready-divider');
      expect(listed(el)).toHaveLength(7);
      expect(tile.getAttribute('aria-pressed')).toBe('false');
    });

    it('moves the filter from one vital to another, pressing only the one tapped', async () => {
      const fixture = render(LIST);
      await fixture.whenStable();
      const el = fixture.nativeElement as HTMLElement;

      const needs = await tap(fixture, 'vital-needs-you');
      expect(listed(el)).toEqual(['ch_needs']);
      const done = await tap(fixture, 'vital-done-today');
      expect(listed(el)).toEqual(['ch_done']);
      expect(needs.getAttribute('aria-pressed')).toBe('false');
      expect(done.getAttribute('aria-pressed')).toBe('true');
    });

    it('says so when a vital it is narrowed to has no cards', async () => {
      const fixture = render({ live: [row()] });
      await fixture.whenStable();

      await tap(fixture, 'vital-ready');
      expect(text((fixture.nativeElement as HTMLElement).querySelector('[data-testid="glance-filter-empty"]'))).toBe('Nothing here.');
    });

    it('leaves the runners-up tile a plain count, not a toggle', async () => {
      const fixture = render(LIST);
      await fixture.whenStable();

      expect((fixture.nativeElement as HTMLElement).querySelector('[data-testid="vital-runners-up"]')?.tagName).toBe('DIV');
    });
  });

  it('says a failed work line did not reach the forge, with the message on the title and the card link', async () => {
    const fixture = render({ live: [row({ lines: [{ label: 'hub#1', title: null, failure: 'rate limited' }] })] });
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;
    const title = el.querySelector('[data-testid="glance-title"]');

    expect(text(title)).toBe('Failed to reach the forge');
    expect(title?.getAttribute('title')).toBe('rate limited');
    expect(el.querySelector('.hit')?.getAttribute('title')).toBe('rate limited');
  });

  it('keeps the last node mark after manual completion on a graph without a done mark', async () => {
    TestBed.overrideProvider(FLEET_MARKS, { useValue: signal({ ...NO_FLEET_MARKS, node: new Map([['nd_1', { emoji: '🔨', iconUrl: null }]]) }) });
    const [card] = await cards({ done: [row({ lane: 'done', status: 'done', laneStatus: 'done', terminal: true, nodeId: 'nd_1', graphName: 'release' })] });
    expect(card.querySelector('.step')?.textContent).toBe('release/🔨');
  });

  it('shows the graph’s stopped mark alongside the stopped lane glyph', async () => {
    TestBed.overrideProvider(FLEET_MARKS, { useValue: signal({ ...NO_FLEET_MARKS, stopped: new Map([['gr_1', { emoji: '🚧', iconUrl: null }]]) }) });
    const [card] = await cards({ done: [row({ lane: 'done', status: 'stopped', laneStatus: 'stopped', statusWord: 'stopped', terminal: true })] });
    expect(text(card.querySelector('[data-testid="glance-row-status"]'))).toContain('🚧');
    expect(card.querySelector('fleet-lane-icon')?.getAttribute('data-glyph')).toBe('stopped');
  });

  it("draws a card's step and runner by their marks, the step's hover text in words", async () => {
    TestBed.overrideProvider(FLEET_MARKS, {
      useValue: signal({
        ...NO_FLEET_MARKS,
        graph: new Map([['gr_1', { emoji: '📦', iconUrl: null }]]),
        node: new Map([['nd_1', { emoji: '🔨', iconUrl: null }]]),
        runnerHost: new Map([['rn_1', { emoji: '🏠', iconUrl: null }]]),
        runner: new Map([['rn_1', { emoji: '🤖', iconUrl: null }]]),
      }),
    });
    const [card] = await cards({ live: [row({ graphName: 'adv-dwf', nodeId: 'nd_1', runner: { id: 'rn_1', name: 'r-claude', host: 'xps' } })] });
    expect(card.querySelector('.step')?.textContent).toBe('📦/🔨');
    expect(card.querySelector('.step')?.getAttribute('title')).toBe('adv-dwf/build (nd_1)');
    expect(card.querySelector('[data-testid="glance-runner"]')?.textContent).toBe('🏠/🤖');
  });
});

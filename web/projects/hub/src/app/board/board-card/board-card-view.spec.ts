import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { ChunkCard } from 'fleet/chunk-card';
import { FLEET_MARKS, type FleetMarks, namePartsText, NO_FLEET_MARKS } from 'fleet/core';
import { type BoardCard, boardCardView, chunkBlocked } from './board-card-view.model';

const PREREQ = 'ch_01prereq00000000000000000';
/** The marking the shell derives for `count` unmet prerequisites, the blocker's status `state` when it is on the board. */
const blockedBy = (count: number, state: string | null = null) =>
  chunkBlocked({ prerequisite_chunk_id: PREREQ, unmet_count: count }, new Map(state ? [[PREREQ, state]] : []));

const BASE: BoardCard = {
  chunkId: 'ch_01done0000000000000000000',
  shortId: 'C-0000',
  status: 'done', laneStatus: 'done',
  terminal: true,
  promotable: false,
  node: 'done',
  nodeId: 'nd_done',
  graphId: 'gr_1',
  graphName: null,
  graphProgress: [],
  workLines: [],
  itemsRead: true,
  costUsd: 0,
  costPartial: false,
  estimatedCostUsd: null,
  completedAt: '2026-07-13T00:00:01+00:00',
  blocked: null,
};

async function renderFixture(card: BoardCard, gated = false, canControl = false) {
  await TestBed.configureTestingModule({
    imports: [ChunkCard],
    providers: [provideZonelessChangeDetection()],
  }).compileComponents();
  const fixture = TestBed.createComponent(ChunkCard);
  fixture.componentRef.setInput('card', boardCardView(card));
  fixture.componentRef.setInput('gated', gated);
  fixture.componentRef.setInput('canControl', canControl);
  await fixture.whenStable();
  return fixture;
}

async function render(card: BoardCard, gated = false, canControl = false) {
  return (await renderFixture(card, gated, canControl)).nativeElement as HTMLElement;
}

/** `n` titled work items, "Item 1" … "Item n", each under its label `hub#1` … `hub#n`. */
const items = (n: number) => Array.from({ length: n }, (_, i) => ({ label: `hub#${i + 1}`, title: `Item ${i + 1}` }));

const titlesOf = (el: HTMLElement) => [...el.querySelectorAll('[data-testid="chunk-title"]')].map((title) => title.textContent?.trim());

describe('ChunkCard work item titles', () => {
  const RUNNING: BoardCard = { ...BASE, status: 'running', laneStatus: 'running', terminal: false, node: 'build', completedAt: null };

  it('keeps the work-ref chips once the title arrives, with the title beneath them', async () => {
    const el = await render({ ...RUNNING, workLines: [{ label: 'hub#7', title: 'Migrate the event log' }] });
    expect(titlesOf(el)).toEqual(['Migrate the event log']);
    const chip = el.querySelector('[data-testid="work-ref-chip"]')!;
    expect(chip.textContent?.trim()).toBe('hub#7');
    expect(chip.nextElementSibling?.getAttribute('data-testid')).toBe('chunk-title');
    expect(el.querySelector('[data-testid="chunk-title-skeleton"]')).toBeNull();
  });

  it('pairs each work ref with its own title, one pair after another', async () => {
    const el = await render({
      ...RUNNING,
      workLines: [
        { label: 'hub#1', title: 'First' },
        { label: 'hub#2', title: 'Second' },
      ],
    });
    const order = [...el.querySelectorAll('[data-testid="work-ref-chip"], [data-testid="chunk-title"]')].map((node) =>
      node.textContent?.trim(),
    );
    expect(order).toEqual(['hub#1', 'First', 'hub#2', 'Second']);
  });

  it('holds a one-line skeleton under the work-ref labels while the titles are unread', async () => {
    const el = await render({ ...RUNNING, workLines: [{ label: 'hub#7', title: null }], itemsRead: false });
    expect(titlesOf(el)).toEqual([]);
    expect(el.querySelector('[data-testid="work-ref-chip"]')?.textContent?.trim()).toBe('hub#7');
    expect(el.querySelectorAll('[data-testid="chunk-title-skeleton"] .bar')).toHaveLength(1);
  });

  it('names a read item with no title by its label alone, with no skeleton', async () => {
    const el = await render({
      ...RUNNING,
      workLines: [{ label: 'hub#7', title: null }],
    });
    expect(el.querySelector('[data-testid="work-ref-chip"]')?.textContent?.trim()).toBe('hub#7');
    expect(titlesOf(el)).toEqual([]);
    expect(el.querySelector('[data-testid="chunk-title-skeleton"]')).toBeNull();
  });

  it('keeps the same step row titled or not — the step, then the id', async () => {
    for (const itemsRead of [false, true]) {
      const el = await render({
        ...RUNNING,
        shortId: 'C-QQFM',
        workLines: items(1),
        itemsRead,
      });
      const row = el.querySelector('[data-testid="chunk-node"]')!.parentElement!;
      expect(row.firstElementChild?.getAttribute('data-testid')).toBe('chunk-node');
      expect(row.lastElementChild?.textContent?.trim()).toBe('C-QQFM');
      TestBed.resetTestingModule();
    }
  });

  it('names every item of a group of three, with no fold', async () => {
    const el = await render({ ...RUNNING, workLines: items(3) });
    expect(titlesOf(el)).toEqual(['Item 1', 'Item 2', 'Item 3']);
    expect(el.querySelector('[data-testid="chunk-title-fold"]')).toBeNull();
  });

  it('folds a larger group to its first two titles, and opens in place without selecting', async () => {
    const fixture = await renderFixture({ ...RUNNING, workLines: items(5) });
    const el = fixture.nativeElement as HTMLElement;
    const selected = vi.fn();
    fixture.componentInstance.selectChunk.subscribe(selected);
    expect(titlesOf(el)).toEqual(['Item 1', 'Item 2']);

    const fold = el.querySelector<HTMLElement>('[data-testid="chunk-title-fold"]')!;
    expect(fold.textContent?.trim()).toBe('+3 more');
    fold.click();
    await fixture.whenStable();

    expect(titlesOf(el)).toEqual(['Item 1', 'Item 2', 'Item 3', 'Item 4', 'Item 5']);
    expect(el.querySelector('[data-testid="chunk-title-fold"]')?.textContent?.trim()).toBe('show less');
    expect(selected).not.toHaveBeenCalled();
  });

  it("drops the status word where the lane's heading already names it, titled or not", async () => {
    for (const itemsRead of [false, true]) {
      const el = await render({ ...RUNNING, workLines: items(1), itemsRead });
      expect(el.querySelector('[data-testid="chunk-status"]')).toBeNull();
      TestBed.resetTestingModule();
    }
  });

  it('keeps the status word where it says more than the lane', async () => {
    const el = await render({
      ...RUNNING,
      status: 'paused', laneStatus: 'paused',
      workLines: items(1),
    });
    expect(el.querySelector('[data-testid="chunk-status"]')?.textContent?.trim()).toBe('paused');
  });

  it('says a status in words, its whole word in the hover text', async () => {
    const el = await render({ ...RUNNING, status: 'waiting_on_human', laneStatus: 'waiting_on_human', workLines: items(1) });
    const status = el.querySelector('[data-testid="chunk-status"]');
    expect(status?.textContent?.trim()).toBe('waiting on human');
    expect(status?.getAttribute('title')).toBe('waiting on human');
  });
});


describe('ChunkCard completion stamp (issue #173)', () => {
  it('renders the completion time on a done-lane card', async () => {
    const el = await render(BASE);

    const stamp = el.querySelector('[data-testid="chunk-done-at"]');
    expect(stamp).not.toBeNull();
    // formatWhen's short form, via fleet-when — no new date formatter.
    expect(stamp?.textContent?.trim().length).toBeGreaterThan(0);
  });

  it('renders no timestamp for a done-lane card with no completedAt', async () => {
    const el = await render({ ...BASE, completedAt: null });

    expect(el.querySelector('[data-testid="chunk-done-at"]')).toBeNull();
  });

  it('renders no timestamp outside the done lane', async () => {
    const el = await render({ ...BASE, status: 'running', laneStatus: 'running', terminal: false, completedAt: null });

    expect(el.querySelector('[data-testid="chunk-done-at"]')).toBeNull();
  });

  it('renders no timestamp for a non-done-lane card even if it somehow carries a completedAt', async () => {
    // Defensive: the lane gates the render, not completedAt's own null-ness alone.
    const el = await render({ ...BASE, status: 'running', laneStatus: 'running', terminal: false, completedAt: '2026-07-13T00:00:01+00:00' });

    expect(el.querySelector('[data-testid="chunk-done-at"]')).toBeNull();
  });
});

describe('ChunkCard DONE-column layout (issue #215)', () => {
  it('shows "done" once, in the step slot, and no status word', async () => {
    const el = await render(BASE);

    expect(el.querySelector('[data-testid="chunk-node"]')?.textContent?.trim()).toBe('done');
    expect(el.querySelector('[data-testid="chunk-status"]')).toBeNull();
  });

  it('shows "stopped" in the step slot for a stopped chunk, not its last node name', async () => {
    const el = await render({ ...BASE, status: 'stopped', laneStatus: 'stopped', node: 'deliver' });

    expect(el.querySelector('[data-testid="chunk-node"]')?.textContent?.trim()).toBe('stopped');
    expect(el.querySelector('[data-testid="chunk-status"]')).toBeNull();
  });

  it('still names the status for a non-done-lane card', async () => {
    const el = await render({ ...BASE, status: 'paused', laneStatus: 'paused', terminal: false, node: 'build', completedAt: null });

    expect(el.querySelector('[data-testid="chunk-status"]')?.textContent?.trim()).toBe('paused');
    expect(el.querySelector('[data-testid="chunk-node"]')?.textContent?.trim()).toBe('build');
  });
});

describe('ChunkCard work-ref chips (issue #176)', () => {
  it('renders one chip per pointer label, in order, each carrying its own title', async () => {
    const el = await render({
      ...BASE,
      workLines: ['blizzard#146', 'blizzard#164', 'widget#9'].map((label) => ({ label, title: null })),
    });

    const chips = el.querySelectorAll('[data-testid="work-ref-chip"]');
    expect(Array.from(chips).map((c) => c.textContent?.trim())).toEqual(['blizzard#146', 'blizzard#164', 'widget#9']);
    expect(Array.from(chips).map((c) => c.getAttribute('title'))).toEqual(['blizzard#146', 'blizzard#164', 'widget#9']);
  });

  it('renders exactly one chip for a single pointer label', async () => {
    const el = await render({ ...BASE, workLines: [{ label: 'blizzard#146', title: null }] });

    const chips = el.querySelectorAll('[data-testid="work-ref-chip"]');
    expect(chips).toHaveLength(1);
    expect(chips[0].textContent?.trim()).toBe('blizzard#146');
  });

  it('renders no chip when there are no pointer labels', async () => {
    const el = await render({ ...BASE, workLines: [] });

    expect(el.querySelectorAll('[data-testid="work-ref-chip"]')).toHaveLength(0);
  });
});

describe('ChunkCard cost figure', () => {
  it('renders an entirely estimated card as the estimate alone, marked ~', async () => {
    const el = await render({ ...BASE, costUsd: 0, costPartial: false, estimatedCostUsd: 0.07 });

    expect(el.querySelector('[data-testid="card-cost"]')?.textContent?.trim()).toBe('~$0.07');
  });

  it('renders no cost figure for a card with no billed cost, no estimate, and not partial', async () => {
    const el = await render(BASE);

    expect(el.querySelector('[data-testid="card-cost"]')).toBeNull();
  });

  it('folds a billed cost and its own estimate into one figure, marked ~', async () => {
    const el = await render({ ...BASE, costUsd: 0.42, costPartial: false, estimatedCostUsd: 0.07 });

    expect(el.querySelector('[data-testid="card-cost"]')?.textContent?.trim()).toBe('~$0.49');
  });

  it('marks a partial billed cost with a trailing +', async () => {
    const el = await render({ ...BASE, costUsd: 0.42, costPartial: true, estimatedCostUsd: null });

    expect(el.querySelector('[data-testid="card-cost"]')?.textContent?.trim()).toBe('$0.42+');
  });
});

describe('ChunkCard blocked marking (issue #461)', () => {
  it('renders nothing when the card carries no blocked marking', async () => {
    const el = await render({ ...BASE, status: 'ready', laneStatus: 'ready', terminal: false, blocked: null });

    expect(el.querySelector('[data-testid="chunk-blocked-by"]')).toBeNull();
  });

  it('names the one prerequisite by its compact ref when exactly one is unmet', async () => {
    const el = await render({ ...BASE, status: 'ready', laneStatus: 'ready', terminal: false, blocked: blockedBy(1) });

    const marking = el.querySelector('[data-testid="chunk-blocked-by"]');
    expect(marking?.textContent?.replace(/\s+/g, ' ').trim()).toBe('blocked by C-0000');
  });

  it("qualifies a single blocker with that blocker's own state", async () => {
    const el = await render({
      ...BASE,
      status: 'ready', laneStatus: 'ready',
      terminal: false,
      blocked: blockedBy(1, 'running'),
    });

    const marking = el.querySelector('[data-testid="chunk-blocked-by"]');
    expect(marking?.textContent?.replace(/\s+/g, ' ').trim()).toBe('blocked by C-0000 (running)');
  });

  it('withholds the state when several chunks block it — a count names no single state', async () => {
    const el = await render({
      ...BASE,
      status: 'ready', laneStatus: 'ready',
      terminal: false,
      blocked: blockedBy(2, 'running'),
    });

    expect(el.querySelector('[data-testid="chunk-blocked-by-state"]')).toBeNull();
    expect(el.querySelector('[data-testid="chunk-blocked-by"]')?.textContent?.replace(/\s+/g, ' ').trim()).toBe('blocked by 2 chunks');
  });

  it('counts the prerequisites instead of naming the first when more than one is unmet', async () => {
    const el = await render({ ...BASE, status: 'ready', laneStatus: 'ready', terminal: false, blocked: blockedBy(2) });

    const marking = el.querySelector('[data-testid="chunk-blocked-by"]');
    expect(marking?.textContent?.replace(/\s+/g, ' ').trim()).toBe('blocked by 2 chunks');
    expect(marking?.textContent).not.toContain('C-0000');
  });

  it('references the prerequisite rather than reaching it — no link, no nested control', async () => {
    const el = await render({ ...BASE, status: 'ready', laneStatus: 'ready', terminal: false, blocked: blockedBy(1) });

    const marking = el.querySelector('[data-testid="chunk-blocked-by"]')!;
    expect(marking.querySelector('a, button')).toBeNull();
    expect(marking.tagName).toBe('SPAN');
  });

  it('keeps every other control and the status unaffected by carrying a blocked marking', async () => {
    const el = await render({
      ...BASE,
      status: 'paused', laneStatus: 'paused',
      terminal: false,
      node: 'build',
      blocked: blockedBy(1),
    });

    expect(el.querySelector('[data-testid="chunk-status"]')?.textContent?.trim()).toBe('paused');
    expect(el.querySelector('[data-testid="chunk-node"]')?.textContent?.trim()).toBe('build');
  });
});

describe('ChunkCard delivery block', () => {
  const PR = { repo: 'widget', number: 42, url: 'https://forge.example/widget/pull/42' };
  const LANDED = { repo: 'service', commit_hash: 'abc123', url: 'https://forge.example/service/commit/abc123' };

  it('shows only the open PR link on a delivering chunk, never a landed hash', async () => {
    const el = await render({ ...BASE, status: 'delivering', laneStatus: 'delivering', terminal: false, node: 'deliver', openPrs: [PR], landedRepos: [LANDED] });

    expect(el.querySelector('[data-testid="card-pr-link"]')?.textContent).toContain('widget PR #42');
    expect(el.querySelector('[data-testid="card-landed-link"]')).toBeNull();
    expect(el.querySelector('[data-testid="card-landed-text"]')).toBeNull();
  });

  it('shows no delivery block on a landed done-lane chunk', async () => {
    const el = await render({ ...BASE, status: 'done', laneStatus: 'done', landedRepos: [LANDED] });

    expect(el.querySelector('[data-testid="card-delivery"]')).toBeNull();
  });

  it('shows no delivery block on a stopped chunk whose PR is still open', async () => {
    const el = await render({ ...BASE, status: 'stopped', laneStatus: 'stopped', openPrs: [PR] });

    expect(el.querySelector('[data-testid="card-delivery"]')).toBeNull();
  });

  it('shows the open PR link in the needs-human lane', async () => {
    const needs = await render({ ...BASE, status: 'needs_human', laneStatus: 'needs_human', terminal: false, openPrs: [PR] });
    expect(needs.querySelector('[data-testid="card-pr-link"]')).not.toBeNull();
  });
});

describe('ChunkCard gate marker', () => {
  const WAITING: BoardCard = { ...BASE, status: 'waiting_on_human', laneStatus: 'waiting_on_human', terminal: false, node: 'approve-gate', completedAt: null };

  it('marks a card `gate` when its chunk has an open decision, beside the unchanged status', async () => {
    const el = await render(WAITING, true);

    expect(el.querySelector('[data-testid="chunk-gate"]')?.textContent?.trim()).toBe('gate');
    expect(el.querySelector('[data-testid="chunk-status"]')?.textContent?.trim()).toBe('waiting on human');
  });

  it('carries no marker when the chunk is not flagged', async () => {
    const el = await render(WAITING);

    expect(el.querySelector('[data-testid="chunk-gate"]')).toBeNull();
  });
});

describe('ChunkCard open control', () => {
  const PR = { repo: 'widget', number: 42, url: 'https://forge.example/widget/pull/42' };
  const DELIVERING: BoardCard = {
    ...BASE,
    status: 'delivering', laneStatus: 'delivering',
    terminal: false,
    promotable: true,
    completedAt: null,
    openPrs: [PR],
    workLines: items(5),
  };

  it("names the focusable button 'Open chunk <id>'", async () => {
    const el = await render({ ...BASE, shortId: 'C-OPEN' });

    const button = el.querySelector('fleet-kit-card-open .row');
    expect(button?.getAttribute('aria-label')).toBe('Open chunk C-OPEN');
  });

  it('opens the chunk from its button and from a click on the rows over it', async () => {
    const fixture = await renderFixture(DELIVERING, false, true);
    const el = fixture.nativeElement as HTMLElement;
    const selected = vi.fn();
    fixture.componentInstance.selectChunk.subscribe(selected);

    el.querySelector<HTMLElement>('fleet-kit-card-open .row')!.click();
    el.querySelector<HTMLElement>('[data-testid="chunk-title"]')!.click();
    el.querySelector<HTMLElement>('[data-testid="chunk-id"]')!.click();

    expect(selected.mock.calls).toEqual([[DELIVERING.chunkId], [DELIVERING.chunkId], [DELIVERING.chunkId]]);
  });

  it('leaves the PR link to act for itself', async () => {
    const fixture = await renderFixture(DELIVERING, false, true);
    const el = fixture.nativeElement as HTMLElement;
    const selected = vi.fn();
    fixture.componentInstance.selectChunk.subscribe(selected);

    const link = el.querySelector<HTMLAnchorElement>('[data-testid="card-pr-link"]')!;
    link.addEventListener('click', (event) => event.preventDefault());
    link.click();

    expect(selected).not.toHaveBeenCalled();
  });
});

describe('ChunkCard backlog controls', () => {
  it('carries no Promote control, even on a promotable card under chunk control', async () => {
    const el = await render({ ...BASE, status: 'not_ready', laneStatus: 'not_ready', terminal: false, promotable: true, completedAt: null }, false, true);

    expect(el.querySelector('[data-testid="promote-chunk"]')).toBeNull();
  });
});

describe('ChunkCard done-lane membership', () => {
  it("renders the completion stamp off the hub's terminal flag, not the status value", async () => {
    const flagged = await render({ ...BASE, status: 'running', laneStatus: 'running', terminal: true });

    expect(flagged.querySelector('[data-testid="chunk-done-at"]')).not.toBeNull();
    expect(flagged.querySelector('[data-testid="chunk-status"]')).toBeNull();
  });

  it('treats an unflagged done-status card as outside the done lane', async () => {
    const unflagged = await render({ ...BASE, status: 'done', laneStatus: 'done', terminal: false });

    expect(unflagged.querySelector('[data-testid="chunk-done-at"]')).toBeNull();
    expect(unflagged.querySelector('[data-testid="chunk-status"]')?.textContent?.trim()).toBe('done');
  });
});

describe('ChunkCard project tint', () => {
  it("tints the card by its project's palette color, titled with the project's name", async () => {
    const el = await render({ ...BASE, projectColor: 'teal', projectName: 'blizzard' });

    const card = el.querySelector<HTMLElement>('[data-testid="chunk-card"]')!;
    expect(card.classList.contains('tinted')).toBe(true);
    expect(card.style.getPropertyValue('--project-tint')).toBe('var(--project-teal, var(--label-dim))');
    expect(card.getAttribute('title')).toBe('blizzard');
  });

  it('tints by a custom color as typed, unlifted', async () => {
    const el = await render({ ...BASE, projectColor: '#0A0B0C' });

    expect(el.querySelector<HTMLElement>('[data-testid="chunk-card"]')?.style.getPropertyValue('--project-tint')).toBe('#0a0b0c');
  });

  it('leaves a card with no project color untinted, with no swatch', async () => {
    const el = await render({ ...BASE, projectColor: null });

    const card = el.querySelector<HTMLElement>('[data-testid="chunk-card"]')!;
    expect(card.classList.contains('tinted')).toBe(false);
    expect(card.style.getPropertyValue('--project-tint')).toBe('');
    expect(el.querySelector('fleet-kit-swatch')).toBeNull();
  });
});

describe('boardCardView step label', () => {
  const RUNNING: BoardCard = { ...BASE, status: 'running', laneStatus: 'running', terminal: false, node: 'build', nodeId: 'nd_build', completedAt: null };
  const HELD: BoardCard = { ...RUNNING, graphName: 'adv-dwf', runnerId: 'rn_1', runnerName: 'r-claude', hostName: 'xps' };

  it('names the step by graph/node when the hub names the graph, then the holding runner by host/runner', () => {
    expect(namePartsText(boardCardView({ ...RUNNING, graphName: 'adv-dwf' }).step)).toBe('adv-dwf/build');
    expect(namePartsText(boardCardView(HELD).step)).toBe('adv-dwf/build · xps/r-claude');
    expect(boardCardView(HELD).stepTitle).toBe('adv-dwf/build · xps/r-claude (nd_build)');
  });

  it('leaves the runner off the list row, which names its holder in a cell of its own', () => {
    expect(namePartsText(boardCardView(HELD, 'row').step)).toBe('adv-dwf/build');
    expect(boardCardView(HELD, 'row').holder?.name).toBe('r-claude');
  });

  it('keeps the bare node when the hub names no graph, and a status word standing in for it bare', () => {
    expect(namePartsText(boardCardView(RUNNING).step)).toBe('build');
    expect(namePartsText(boardCardView({ ...RUNNING, status: 'stopped', laneStatus: 'stopped', terminal: true, graphName: 'adv-dwf' }).step)).toBe('stopped');
  });

  it('writes the step once on the card, the holder never repeated ahead of it', async () => {
    expect((await render(HELD)).querySelector('[data-testid="chunk-node"]')?.textContent?.trim()).toBe('adv-dwf/build · xps/r-claude');
  });

  const one = (id: string, emoji: string) => new Map([[id, { emoji, iconUrl: null }]]);
  const MARKS: FleetMarks = { ...NO_FLEET_MARKS, graph: one('gr_1', '📦'), node: one('nd_build', '🔨'), runnerHost: one('rn_1', '🏠'), runner: one('rn_1', '🤖') };

  it.each([
    [NO_FLEET_MARKS, 'release/stopped'],
    [MARKS, '📦/🔨'],
    [{ ...MARKS, stopped: one('gr_1', '🛑') }, '📦/🛑'],
  ] as const)('prefers the end mark over the same-named stopped node when available (%#)', async (marks, expected) => {
    TestBed.overrideProvider(FLEET_MARKS, { useValue: signal(marks) });
    const el = await render({
      ...BASE, status: 'stopped', laneStatus: 'stopped', graphName: 'release', graphId: 'gr_1', node: 'stopped', nodeId: 'nd_build',
    });
    expect(el.querySelector('[data-testid="chunk-node"]')?.textContent?.trim()).toBe(expected);
  });

  it.each([
    ['all four', {}, '📦/🔨 · 🏠/🤖'],
    ['no graph', { graph: new Map() }, 'adv-dwf/🔨 · 🏠/🤖'],
    ['no node', { node: new Map() }, '📦/build · 🏠/🤖'],
    ['no host', { runnerHost: new Map() }, '📦/🔨 · xps/🤖'],
    ['no runner', { runner: new Map() }, '📦/🔨 · 🏠/r-claude'],
  ])('draws the marks in the names\' places with %s marked, the hover text spelling every name out', async (_, missing, line) => {
    TestBed.overrideProvider(FLEET_MARKS, { useValue: signal({ ...MARKS, ...missing }) });
    const node = (await render(HELD)).querySelector('[data-testid="chunk-node"]');
    expect(node?.textContent?.trim()).toBe(line);
    expect(node?.getAttribute('title')).toBe('adv-dwf/build · xps/r-claude (nd_build)');
  });
});

describe('ChunkCard failed work line', () => {
  it('says the forge was not reached in the title slot, with the message as hover text', async () => {
    const el = await render({ ...BASE, workLines: [{ label: 'hub#1', title: null, failure: 'rate limited' }] });
    const title = el.querySelector('[data-testid="chunk-title"]');

    expect(title?.textContent?.trim()).toBe('Failed to reach the forge');
    expect(title?.getAttribute('title')).toBe('rate limited');
  });
});

describe('ChunkCard partly landed', () => {
  const DELIVERING: BoardCard = { ...BASE, status: 'delivering', laneStatus: 'delivering', terminal: false, node: 'land', completedAt: null };
  const awaiting = { flowId: 'fl_c', text: 'awaiting merge on blizzard-mock/master', tone: 'idle' as const };

  it('counts the landed repos and names an awaited merge only on the repo still to land', async () => {
    const el = await render({ ...DELIVERING, landing: { landed: 2, total: 3 }, flowPlaces: [awaiting] });
    expect(el.querySelector('[data-testid="card-landing"]')?.textContent?.trim()).toBe('landed 2 of 3');
    expect([...el.querySelectorAll('[data-testid="card-flow-place"]')].map((place) => place.textContent?.trim())).toEqual(['awaiting merge on blizzard-mock/master']);
  });

  it.each(['done', 'stopped'] as const)('counts the landed repos of a chunk that ended %s partly landed', async (status) => {
    const el = await render({ ...BASE, status, laneStatus: status, terminal: true, landing: { landed: 1, total: 2 } });
    expect(el.querySelector('[data-testid="card-landing"]')?.textContent?.trim()).toBe('landed 1 of 2');
  });

  it('asks for no merge on a chunk that ended partly landed, keeping its count and PR link', async () => {
    const PR = { repo: 'widget', number: 42, url: 'https://forge.example/widget/pull/42' };
    const el = await render({ ...BASE, status: 'stopped', laneStatus: 'stopped', terminal: true, landing: { landed: 1, total: 2 }, awaitingExternalMerge: true, openPrs: [PR] });
    expect(el.querySelector('[data-testid="card-merge-wait"]')).toBeNull();
    expect(el.querySelector('[data-testid="card-landing"]')?.textContent?.trim()).toBe('landed 1 of 2');
    expect(el.querySelectorAll('[data-testid="card-pr-link"]')).toHaveLength(1);
  });

  it('draws no count for a chunk with no partial landing', async () => {
    const el = await render({ ...DELIVERING, landing: null, flowPlaces: [awaiting] });
    expect(el.querySelector('[data-testid="card-landing"]')).toBeNull();
  });
});

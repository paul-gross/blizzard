import { boardChunk, boardCounts } from '../board.fixture';
import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';


import { BoardShell } from './board-shell';

const CHUNKS = [
  boardChunk({ chunk_id: 'ch_wait1', graph_id: 'gr_1', status: 'waiting_on_human', laneStatus: 'waiting_on_human' }),
  boardChunk({ chunk_id: 'ch_need1', graph_id: 'gr_1', status: 'needs_human', laneStatus: 'needs_human' }),
  boardChunk({ chunk_id: 'ch_pause', graph_id: 'gr_1', status: 'paused', laneStatus: 'paused' }),
  boardChunk({ chunk_id: 'ch_need2', graph_id: 'gr_1', status: 'needs_human', laneStatus: 'needs_human' }),
  boardChunk({ chunk_id: 'ch_wait2', graph_id: 'gr_1', status: 'waiting_on_human', laneStatus: 'waiting_on_human' }),
];

describe('BoardShell human attention', () => {
  const render = async () => {
    await TestBed.configureTestingModule({
      imports: [BoardShell],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
    const fixture = TestBed.createComponent(BoardShell);
    fixture.componentRef.setInput('chunks', CHUNKS);
    fixture.componentRef.setInput('state', 'ready');
    await fixture.whenStable();
    return fixture;
  };

  it('combines waiting and paused cards after escalations, preserving order within each lane', async () => {
    const fixture = await render();
    const el = fixture.nativeElement as HTMLElement;
    const cards = [...el.querySelectorAll('[data-col="needs"] [data-testid="chunk-card"]')];
    expect(cards.map((card) => card.getAttribute('data-chunk'))).toEqual([
      'ch_need1', 'ch_need2', 'ch_wait1', 'ch_pause', 'ch_wait2',
    ]);
    expect(cards.map((card) => card.getAttribute('data-status'))).toEqual([
      'needs_human', 'needs_human', 'waiting_on_human', 'paused', 'waiting_on_human',
    ]);
    expect(el.querySelectorAll('[data-testid="chunk-card"]')).toHaveLength(CHUNKS.length);
    expect(el.querySelector('[data-col="waiting"]')).toBeNull();
  });

  it('sums the hub counts for needs, waiting and paused rather than counting visible cards', async () => {
    const fixture = await render();
    const el = fixture.nativeElement as HTMLElement;
    const count = () => el.querySelector('[data-col="needs"] [data-testid="lane-count"]')?.textContent?.trim();
    expect(count()).toBe('');

    fixture.componentRef.setInput('counts', boardCounts({ needs_human: 7, waiting_on_human: 4, paused: 2 }));
    await fixture.whenStable();
    expect(count()).toBe('13');

    fixture.componentRef.setInput('counts', boardCounts({ needs_human: 0, waiting_on_human: 0, paused: 0 }));
    await fixture.whenStable();
    expect(count()).toBe('0');
  });

  it('keeps distinct lane and paused status glyphs in List and restores the combined column when switching back', async () => {
    const fixture = await render();
    fixture.componentRef.setInput('layout', 'list');
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;
    const rows = [...el.querySelectorAll('[data-testid="list-row"]')];
    expect(rows.map((row) => row.getAttribute('data-chunk'))).toEqual([
      'ch_need1', 'ch_need2', 'ch_wait1', 'ch_pause', 'ch_wait2',
    ]);
    expect(rows.map((row) => row.querySelector('[data-testid="list-row-lane"]')?.getAttribute('data-glyph'))).toEqual([
      'needs', 'needs', 'waiting', 'paused', 'waiting',
    ]);

    fixture.componentRef.setInput('layout', 'board');
    await fixture.whenStable();
    expect(el.querySelectorAll('[data-col]')).toHaveLength(5);
    expect(el.querySelectorAll('[data-col="needs"] [data-testid="chunk-card"]')).toHaveLength(5);
    expect(el.querySelector('[data-testid="board-list"]')).toBeNull();
  });

  it('leads with the layout tabs and gives the panel no header', async () => {
    const fixture = await render();
    const el = fixture.nativeElement as HTMLElement;
    const shell = el.querySelector<HTMLElement>('[data-testid="board-shell"]')!;
    expect(shell.firstElementChild?.classList.contains('layout-tabs')).toBe(true);
    expect(shell.querySelector('fleet-kit-panel .hdr')).toBeNull();
    expect(el.textContent).not.toContain('Chunk board');
    for (const layout of ['board', 'list', 'tracks'])
      expect(el.querySelector(`[data-testid="board-layout-${layout}"]`)).not.toBeNull();
  });
});

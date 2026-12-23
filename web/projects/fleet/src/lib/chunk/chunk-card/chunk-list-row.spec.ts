import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import type { ChunkCardView } from './chunk-card.model';
import { ChunkListRow } from './chunk-list-row';

const CARD: ChunkCardView = {
  chunkId: 'ch_01row0000000000000000000000',
  shortId: 'C-0001',
  status: 'running',
  tone: 'running',
  statusWord: null,
  step: 'build',
  stepTitle: null,
  workLines: [{ label: 'hub#1', title: 'Fix the lease' }],
  itemsRead: true,
  projectName: 'Blizzard',
};

describe('ChunkListRow', () => {
  beforeEach(() => TestBed.configureTestingModule({ imports: [ChunkListRow], providers: [provideZonelessChangeDetection()] }));

  async function render(card: ChunkCardView) {
    const fixture = TestBed.createComponent(ChunkListRow);
    fixture.componentRef.setInput('card', card);
    await fixture.whenStable();
    return (fixture.nativeElement as HTMLElement).querySelector('[data-testid="list-row"]')!;
  }

  it("names its project as the row's hover text", async () => {
    expect((await render(CARD)).getAttribute('title')).toBe('Blizzard');
  });

  it("puts a failed line's message on the row and the line", async () => {
    const row = await render({ ...CARD, workLines: [{ label: 'hub#1', title: null, failure: 'rate limited' }] });
    const title = row.querySelector('[data-testid="list-row-title"]');

    expect(title?.textContent?.trim()).toBe('Failed to reach the forge');
    expect(title?.getAttribute('title')).toBe('rate limited');
    expect(row.getAttribute('title')).toBe('rate limited');
  });

  it('counts a partly landed chunk among its delivery links', async () => {
    const row = await render({ ...CARD, landing: { landed: 2, total: 3 }, awaitingExternalMerge: true });
    expect(row.querySelector('[data-testid="list-row-landing"]')?.textContent?.trim()).toBe('landed 2 of 3');
  });

  it('draws no count without a partial landing', async () => {
    expect((await render({ ...CARD, awaitingExternalMerge: true })).querySelector('[data-testid="list-row-landing"]')).toBeNull();
  });
});

import { provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { hiddenAtContainerWidth } from 'fleet/testing';

import { LANES, type LaneCounts, type KnownLaneStatus } from '../../core/chunk-lanes';
import { STATUS_LANE } from '../../core/chunk-lanes';
import { BoardHeader } from './board-header';
import { headerSpend } from './board-header.builders';

interface TestChunk { readonly status: KnownLaneStatus; readonly terminal: boolean }
const chunk = (_id: string, status: KnownLaneStatus): TestChunk => ({
  status, terminal: status === 'done' || status === 'stopped',
});

const ZERO_STATUSES = {
  not_ready: 0, ready: 0, running: 0, delivering: 0,
  waiting_on_human: 0, needs_human: 0, paused: 0, stopped: 0, done: 0,
};

const tally = (chunks: readonly TestChunk[]): LaneCounts => {
  const statuses = { ...ZERO_STATUSES };
  let terminal = 0;
  for (const c of chunks) {
    statuses[c.status] += 1;
    if (c.terminal) terminal += 1;
  }
  return { statuses, terminal, total: chunks.length };
};

describe('BoardHeader', () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [BoardHeader],
      providers: [provideZonelessChangeDetection()],
    }).compileComponents();
  });

  const render = async (chunks: TestChunk[], connection = 'ok') => {
    const fixture = TestBed.createComponent(BoardHeader);
    fixture.componentRef.setInput('counts', tally(chunks));
    fixture.componentRef.setInput('connection', connection);
    await fixture.whenStable();
    return fixture.nativeElement as HTMLElement;
  };

  it('renders the all-time totals from the counts read, not from any chunk list', async () => {
    const fixture = TestBed.createComponent(BoardHeader);
    fixture.componentRef.setInput('counts', { statuses: { ...ZERO_STATUSES, done: 480, stopped: 3, running: 2 }, total: 500, terminal: 483 });
    await fixture.whenStable();
    const stat = (key: string) =>
      (fixture.nativeElement as HTMLElement).querySelector(`[data-testid="stat-${key}"]`)?.textContent?.trim();
    expect(stat('total')).toBe('500');
    expect(stat('done')).toBe('483');
  });

  it('withholds its stat cells while the counts read is pending', async () => {
    const fixture = TestBed.createComponent(BoardHeader);
    await fixture.whenStable();
    expect((fixture.nativeElement as HTMLElement).querySelector('[data-testid="stat-total"]')).toBeNull();
  });

  it('reflects the connection input', async () => {
    const el = await render([], 'reconnecting…');
    expect(el.querySelector('[data-testid="conn"]')?.textContent).toContain('reconnecting…');
  });

  it('counts the fleet into its lanes, folding the transient and terminal states in', async () => {
    // `delivering` is a running chunk mid-hand-off and `stopped` a terminal one — the
    // board shows each under RUNNING and DONE, and the header must agree with the board
    // rather than invent two more lanes for states an operator does not act on.
    const el = await render([
      chunk('ch_1', 'ready'),
      chunk('ch_2', 'running'),
      chunk('ch_3', 'delivering'),
      chunk('ch_4', 'waiting_on_human'),
      chunk('ch_5', 'needs_human'),
      chunk('ch_6', 'done'),
      chunk('ch_7', 'stopped'),
      chunk('ch_8', 'not_ready'),
      chunk('ch_9', 'paused'),
    ]);

    const stat = (key: string) => el.querySelector(`[data-testid="stat-${key}"]`)?.textContent?.trim();
    expect(stat('total')).toBe('9');
    expect(stat('ready')).toBe('1');
    expect(stat('notready')).toBe('1');
    expect(stat('running')).toBe('2');
    expect(stat('waiting')).toBeUndefined();
    expect(stat('needs')).toBe('3');
    expect(el.querySelector('[data-stat="needs"]')?.textContent).toContain('Human');
    expect(stat('done')).toBe('2');
  });

  it("counts DONE off the hub's terminal count, not the done and stopped statuses", async () => {
    const fixture = TestBed.createComponent(BoardHeader);
    fixture.componentRef.setInput('counts', { statuses: { ...ZERO_STATUSES, done: 1, stopped: 1 }, total: 3, terminal: 3 });
    fixture.componentRef.setInput('connection', 'ok');
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="stat-done"]')?.textContent?.trim()).toBe('3');
  });

  it('shows board lanes in order, combining the two human-attention lanes', async () => {
    // The header is grouped through the same LANES the board columns are built from,
    // so the two cannot drift apart; a lane added there appears in both or neither.
    const el = await render([]);
    const cells = [...el.querySelectorAll('[data-stat]')].map((c) => c.getAttribute('data-stat'));
    // Ready is one of those lane cells, not a cell of its own ahead of them.
    expect(cells).toEqual(['total', ...LANES.filter((l) => l.key !== 'waiting').map((l) => l.key)]);
  });

  it('counts every status into some cell, so none can go silently missing', async () => {
    // The exhaustive Record in chunk-lanes makes a new status a compile error there;
    // this asserts the consequence — the lanes account for the whole fleet, so
    // total always equals the sum of the cells beside it.
    const everyStatus = STATUS_LANE.keys;
    const el = await render(everyStatus.map((s, i) => chunk(`ch_${i}`, s)));

    const value = (key: string) =>
      Number(el.querySelector(`[data-testid="stat-${key}"]`)?.textContent?.trim() ?? '0');
    expect(LANES.reduce((sum, lane) => sum + value(lane.key), 0)).toBe(everyStatus.length);
    expect(value('total')).toBe(everyStatus.length);
  });

  it('rests at zero for an idle fleet', async () => {
    const el = await render([]);
    expect(el.querySelector('[data-testid="stat-total"]')?.textContent?.trim()).toBe('0');
    expect(el.querySelector('[data-testid="stat-needs"]')?.textContent?.trim()).toBe('0');
  });

  it('shows no spend-today cell before the fleet-spend read resolves (issue #60)', async () => {
    const el = await render([]);
    expect(el.querySelector('[data-testid="spend-today"]')).toBeNull();
  });

  it("renders the fleet's spend-today figure once the read resolves (issue #60)", async () => {
    const fixture = TestBed.createComponent(BoardHeader);
    fixture.componentRef.setInput('counts', tally([]));
    fixture.componentRef.setInput('spendToday', {
      since: '2026-07-17T00:00:00Z',
      input_tokens: 100,
      output_tokens: 50,
      cache_read_tokens: 0,
      cache_create_tokens: 0,
      cost_usd: 3.5,
      cost_partial: false,
    });
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="spend-today-value"]')?.textContent).toContain('$3.50');
  });

  it('renders an entirely estimated spend-today figure as the estimate alone, marked ~', async () => {
    const fixture = TestBed.createComponent(BoardHeader);
    fixture.componentRef.setInput('counts', tally([]));
    fixture.componentRef.setInput('spendToday', {
      since: '2026-07-17T00:00:00Z',
      input_tokens: 100,
      output_tokens: 50,
      cache_read_tokens: 0,
      cache_create_tokens: 0,
      cost_usd: 0,
      cost_partial: false,
      estimated_cost_usd: 0.07,
    });
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="spend-today-value"]')?.textContent?.trim()).toBe('~$0.07');
  });

  it('renders no ~ marker on the spend-today figure when the fleet spend read carries no estimate', async () => {
    const fixture = TestBed.createComponent(BoardHeader);
    fixture.componentRef.setInput('counts', tally([]));
    fixture.componentRef.setInput('spendToday', {
      since: '2026-07-17T00:00:00Z',
      input_tokens: 100,
      output_tokens: 50,
      cache_read_tokens: 0,
      cache_create_tokens: 0,
      cost_usd: 3.5,
      cost_partial: false,
    });
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="spend-today-value"]')?.textContent?.trim()).toBe('$3.50');
  });

  it('renders explicit stat cells in place of the chunk-derived ones, as a capacity fraction (issue #131)', async () => {
    const fixture = TestBed.createComponent(BoardHeader);
    fixture.componentRef.setInput('counts', tally([chunk('ch_1', 'ready')]));
    fixture.componentRef.setInput('stats', [
      { key: 'envs', label: 'Envs', value: 2, capacity: 4 },
      { key: 'agents', label: 'Agents', value: 1, capacity: 2 },
    ]);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="stat-envs"]')?.textContent?.trim()).toBe('2/4');
    expect(el.querySelector('[data-testid="stat-agents"]')?.textContent?.trim()).toBe('1/2');
    // The chunk-derived lane cells (e.g. `total`) do not also render — `stats`
    // replaces them entirely rather than appending to them.
    expect(el.querySelector('[data-testid="stat-total"]')).toBeNull();
  });

  it('reflects connectionLabel and tagline overrides, defaulting to the hub\'s own text', async () => {
    const defaultEl = await render([]);
    expect(defaultEl.querySelector('[data-testid="conn"]')?.textContent).toContain('Hub');
    expect(defaultEl.querySelector('.brand-text')?.textContent).toContain('fleet hub · mission control');

    const fixture = TestBed.createComponent(BoardHeader);
    fixture.componentRef.setInput('connectionLabel', 'Runner');
    fixture.componentRef.setInput('tagline', 'runner · machine panel');
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="conn"]')?.textContent).toContain('Runner');
    expect(el.querySelector('.brand-text')?.textContent).toContain('runner · machine panel');
  });

  it('carries the whole tagline on hover, so a long one the brand truncates stays readable', async () => {
    const name = 'A tenant whose name runs well past the room the brand block keeps for it';
    const fixture = TestBed.createComponent(BoardHeader);
    fixture.componentRef.setInput('tagline', name);
    await fixture.whenStable();
    const tagline = (fixture.nativeElement as HTMLElement).querySelector('[data-testid="board-header-tagline"]');

    expect(tagline?.textContent?.trim()).toBe(name);
    expect(tagline?.getAttribute('title')).toBe(name);
  });

  it('shows no spend-yesterday cell before its own read resolves, independent of today (issue #183)', async () => {
    const fixture = TestBed.createComponent(BoardHeader);
    fixture.componentRef.setInput('counts', tally([]));
    fixture.componentRef.setInput('spendToday', {
      since: '2026-07-17T00:00:00Z',
      input_tokens: 100,
      output_tokens: 50,
      cache_read_tokens: 0,
      cache_create_tokens: 0,
      cost_usd: 3.5,
      cost_partial: false,
    });
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    // Today's cell is up; yesterday's own read has not resolved, so it stays withheld.
    expect(el.querySelector('[data-testid="spend-today"]')).not.toBeNull();
    expect(el.querySelector('[data-testid="spend-yesterday"]')).toBeNull();
  });

  it('shows two spend cells labeled TODAY and YESTERDAY, each its own value handle (issue #183)', async () => {
    const fixture = TestBed.createComponent(BoardHeader);
    fixture.componentRef.setInput('counts', tally([]));
    fixture.componentRef.setInput('spendToday', {
      since: '2026-07-17T00:00:00Z',
      input_tokens: 100,
      output_tokens: 50,
      cache_read_tokens: 0,
      cache_create_tokens: 0,
      cost_usd: 3.5,
      cost_partial: false,
    });
    fixture.componentRef.setInput('spendYesterday', {
      since: '2026-07-16T00:00:00Z',
      until: '2026-07-17T00:00:00Z',
      input_tokens: 80,
      output_tokens: 40,
      cache_read_tokens: 0,
      cache_create_tokens: 0,
      cost_usd: 1.25,
      cost_partial: false,
    });
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="spend-today"] .stat-lbl')?.textContent?.trim()).toBe('TODAY');
    expect(el.querySelector('[data-testid="spend-yesterday"] .stat-lbl')?.textContent?.trim()).toBe('YESTERDAY');
    expect(el.querySelector('[data-testid="spend-today-value"]')?.textContent).toContain('$3.50');
    expect(el.querySelector('[data-testid="spend-yesterday-value"]')?.textContent).toContain('$1.25');
  });

  it('marks the spend-today figure with the lower-bound suffix when PARTIAL (issue #60)', async () => {
    const fixture = TestBed.createComponent(BoardHeader);
    fixture.componentRef.setInput('counts', tally([]));
    fixture.componentRef.setInput('spendToday', {
      since: '2026-07-17T00:00:00Z',
      input_tokens: 100,
      output_tokens: 50,
      cache_read_tokens: 0,
      cache_create_tokens: 0,
      cost_usd: 0.1,
      cost_partial: true,
    });
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="spend-today-value"]')?.textContent).toContain('$0.10+');
  });

  /*
   * The tiered collapse. jsdom parses `@container` rules but never
   * evaluates them, so these resolve the component's own shipped rules at a
   * given container width through `resolveContainerStyle` rather than trusting
   * `getComputedStyle`, which would report the wide-tier value at every width.
   */
  describe('responsive collapse (issue #163)', () => {
    const at = (el: HTMLElement, selector: string, width: number) =>
      hiddenAtContainerWidth(el.querySelector(selector)!, { containerName: 'board-header', width });

    const spendRender = async () => {
      const fixture = TestBed.createComponent(BoardHeader);
      fixture.componentRef.setInput('counts', tally([chunk('ch_1', 'ready')]));
      fixture.componentRef.setInput('spendToday', {
        since: '2026-07-17T00:00:00Z',
        input_tokens: 100,
        output_tokens: 50,
        cache_read_tokens: 0,
        cache_create_tokens: 0,
        cost_usd: 3.5,
        cost_partial: false,
      });
      fixture.componentRef.setInput('spendYesterday', {
        since: '2026-07-16T00:00:00Z',
        until: '2026-07-17T00:00:00Z',
        input_tokens: 80,
        output_tokens: 40,
        cache_read_tokens: 0,
        cache_create_tokens: 0,
        cost_usd: 1.25,
        cost_partial: false,
      });
      await fixture.whenStable();
      return fixture.nativeElement as HTMLElement;
    };

    it('queries its own header width, not the viewport — so the two shells collapse independently', async () => {
      const el = await render([]);
      const header = el.querySelector<HTMLElement>('.mc-header')!;
      expect(getComputedStyle(header).containerName).toBe('board-header');
      expect(getComputedStyle(header).containerType).toBe('inline-size');
    });

    it('shows every region at the full tier', async () => {
      const el = await spendRender();
      expect(at(el, '[data-testid="board-header-stats"]', 1200)).toBe(false);
      expect(at(el, '[data-testid="spend-today"]', 1200)).toBe(false);
      expect(at(el, '[data-testid="spend-yesterday"]', 1200)).toBe(false);
      expect(at(el, '.brand-text', 1200)).toBe(false);
      expect(at(el, '[data-testid="conn"]', 1200)).toBe(false);
      expect(at(el, '.trailing', 1200)).toBe(false);
    });

    it('drops the stat strip at the mid tier, keeping spend, brand, connection, and the menu slot', async () => {
      const el = await spendRender();
      expect(at(el, '[data-testid="board-header-stats"]', 1000)).toBe(true);
      expect(at(el, '[data-testid="spend-today"]', 1000)).toBe(false);
      expect(at(el, '.brand-text', 1000)).toBe(false);
      expect(at(el, '[data-testid="conn"]', 1000)).toBe(false);
      expect(at(el, '.trailing', 1000)).toBe(false);
    });

    it('drops yesterday one tier earlier than today — a comparison figure yielding before the primary one (issue #183)', async () => {
      const el = await spendRender();
      // At the mid tier (stat strip already gone) today's spend is still up, but
      // yesterday's — the secondary, comparison figure — has already dropped.
      expect(at(el, '[data-testid="spend-today"]', 1000)).toBe(false);
      expect(at(el, '[data-testid="spend-yesterday"]', 1000)).toBe(true);
    });

    it('drops spend and the whole brand text at the narrow tier — never the mark, connection cell, or menu slot', async () => {
      const el = await spendRender();
      expect(at(el, '[data-testid="board-header-stats"]', 420)).toBe(true);
      expect(at(el, '[data-testid="spend-today"]', 420)).toBe(true);
      expect(at(el, '[data-testid="spend-yesterday"]', 420)).toBe(true);
      // The whole text block, tagline included — the tagline goes with its
      // parent rather than by a rule of its own, which is why this asserts the
      // block: `hiddenAtContainerWidth` answers for one element's own resolved
      // display, not for ancestors collapsing above it.
      expect(at(el, '.brand-text', 420)).toBe(true);
      // The one guarantee the whole tiering exists for: on a phone forced into
      // desktop mode, the profile menu behind this slot is the only way back.
      expect(at(el, '[data-testid="conn"]', 420)).toBe(false);
      expect(at(el, '.trailing', 420)).toBe(false);
      expect(at(el, 'fleet-brand-mark', 420)).toBe(false);
    });

    it('lets the stat strip clip rather than force the row wider than its shell', async () => {
      const el = await render([]);
      const strip = el.querySelector<HTMLElement>('[data-testid="board-header-stats"]')!;
      // `min-width: 0` + `overflow: hidden` is what lets the strip clip instead
      // of forcing the row wider than the viewport-locked shell. The outsized
      // `flexShrink` makes the strip absorb the *entire* deficit against
      // `.trailing`: at equal shrink factors the two split it in proportion to
      // their own widths, and `.trailing`'s share has nowhere to clip to.
      expect(getComputedStyle(strip).minWidth).toBe('0px');
      expect(getComputedStyle(strip).overflow).toBe('hidden');
      expect(getComputedStyle(strip).flexShrink).toBe('999');

      // The brand and the connection cell are fixed-width chrome and never give.
      for (const selector of ['.brand', '[data-testid="conn"]']) {
        expect(getComputedStyle(el.querySelector<HTMLElement>(selector)!).flexShrink).toBe('0');
      }
    });

    it('lets the trailing cluster shrink, so a consumer can truncate content-sized controls', async () => {
      const el = await render([]);
      const trailing = el.querySelector<HTMLElement>('.trailing')!;

      // Pinning this `flex: none` would size it to max-content, and a consumer
      // projecting something content-sized would then push its own menu off the clipped right edge no matter how
      // narrow the header got — a hard breakpoint cannot cover a width that
      // depends on the data. Shrinkable here, with each projected control
      // deciding for itself whether it gives way (`app-panel-layout.ts`).
      expect(getComputedStyle(trailing).minWidth).toBe('0px');
      expect(getComputedStyle(trailing).flexShrink).toBe('1');
    });
  });

  describe('the bar variant', () => {
    const at = (el: HTMLElement, selector: string, width: number) =>
      hiddenAtContainerWidth(el.querySelector(selector)!, { containerName: 'board-header', width });

    const renderBar = async () => {
      const fixture = TestBed.createComponent(BoardHeader);
      fixture.componentRef.setInput('variant', 'bar');
      fixture.componentRef.setInput('counts', tally([chunk('ch_1', 'ready')]));
      fixture.componentRef.setInput('spendToday', headerSpend({ cost_usd: 3.5 }));
      fixture.componentRef.setInput('spendYesterday', headerSpend({ cost_usd: 1.25 }));
      await fixture.whenStable();
      return fixture.nativeElement as HTMLElement;
    };

    it('drops the brand block, keeping the stats, spend, connection and menu slot', async () => {
      const el = await renderBar();
      expect(el.querySelector('.brand')).toBeNull();
      expect(el.querySelector('fleet-brand-mark')).toBeNull();
      expect(el.querySelector('[data-testid="board-header-tagline"]')).toBeNull();
      expect(el.querySelector('[data-testid="board-header-stats"]')).not.toBeNull();
      expect(el.querySelector('[data-testid="conn"]')).not.toBeNull();
      expect(el.querySelector('.trailing')).not.toBeNull();
    });

    it("keeps the default tiers off: at the default's narrow width everything a bar still has room for stays", async () => {
      const el = await renderBar();
      // 1000px and 680px are inside the default's mid and narrow tiers; the bar keeps its stat strip and spend there.
      expect(at(el, '[data-testid="board-header-stats"]', 1000)).toBe(false);
      expect(at(el, '[data-testid="spend-yesterday"]', 1000)).toBe(false);
      expect(at(el, '[data-testid="spend-today"]', 680)).toBe(false);
    });

    it('collapses on its own tiers: yesterday, then the stat strip, then today — never the connection or menu', async () => {
      const el = await renderBar();
      expect(at(el, '[data-testid="spend-yesterday"]', 860)).toBe(true);
      expect(at(el, '[data-testid="board-header-stats"]', 860)).toBe(false);
      expect(at(el, '[data-testid="board-header-stats"]', 750)).toBe(true);
      expect(at(el, '[data-testid="spend-today"]', 750)).toBe(false);
      expect(at(el, '[data-testid="spend-today"]', 200)).toBe(true);
      expect(at(el, '[data-testid="conn"]', 200)).toBe(false);
      expect(at(el, '.trailing', 200)).toBe(false);
    });
  });

  describe('the overridden-flags marker', () => {
    it('shows in the connection cell, naming the flags, while any are overridden', async () => {
      const fixture = TestBed.createComponent(BoardHeader);
      fixture.componentRef.setInput('overridden', ['alpha', 'beta']);
      await fixture.whenStable();
      const marker = (fixture.nativeElement as HTMLElement).querySelector('[data-testid="conn"] [data-testid="flags-overridden"]');

      expect(marker).not.toBeNull();
      expect(marker?.getAttribute('title')).toContain('alpha, beta');
    });

    it('is absent while none are overridden', async () => {
      const el = await render([]);

      expect(el.querySelector('[data-testid="flags-overridden"]')).toBeNull();
    });
  });
});

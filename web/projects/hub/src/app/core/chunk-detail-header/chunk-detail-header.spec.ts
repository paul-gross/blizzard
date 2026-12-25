import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { FLEET_MARKS, NO_FLEET_MARKS } from 'fleet/core';

import type { ChunkDetailAggregate as ChunkDetail } from 'fleet/chunk-page';
import { chunkControlStub, domainChunkDetail as chunkDetail } from 'fleet/testing';
import { ChunkDetailHeader } from './chunk-detail-header';

const ISSUE_DETAIL: ChunkDetail = chunkDetail({
  graph_name: null,
  current_node_name: null,
  chunk_id: 'ch_01issue00000000000000000000',
  graph_id: 'gr_1',
  status: 'running',
  pausable: true,
  completable: true,
  current_node_id: 'nd_build',
  latest_epoch: 1,
  work_refs: [
    {
      source: 'widget',
      ref: '42',
      label: 'widget#42',
      web_url: 'https://github.com/acme/widget/issues/42',
    },
  ],
  history: [],
  artifacts: [],
});

const ROUTED_DETAIL: ChunkDetail = chunkDetail({
  graph_name: null,
  current_node_name: null,
  chunk_id: 'ch_01routed000000000000000000',
  graph_id: 'gr_1',
  status: 'running',
  pausable: true,
  completable: true,
  current_node_id: 'nd_build',
  latest_epoch: 1,
  work_refs: [],
  history: [],
  artifacts: [],
  route: {
    runner_id: 'rn_01',
    runner_name: 'r-claude',
    workspace_id: 'ws_01',
    environment_ids: ['env_01'],
  },
});

/** A chunk carrying an open pause fact, whatever its derived status reads. */
function pausedDetail(
  status: ChunkDetail['status'],
  extra: Partial<ChunkDetail> = {},
): ChunkDetail {
  return {
    ...ROUTED_DETAIL,
    status,
    pause: { by: 'operator', set_at: '2026-07-16T00:00:00Z' },
    ...extra,
  };
}

/** The CDK renders the actions menu into an overlay attached to `document.body`, not inside the fixture's own
 * element — so its items are queried there (`kit-menu.spec.ts`'s own convention). The menu's own
 * gating and confirmations are `chunk-actions-menu.spec.ts`'s; this header pins only that it hosts it. */
const inOverlay = (selector: string) =>
  document.body.querySelector<HTMLElement>(selector);

/** Open the header's ⋮ actions menu. */
async function openMenu(
  fixture: ReturnType<typeof TestBed.createComponent<ChunkDetailHeader>>,
): Promise<void> {
  (fixture.nativeElement as HTMLElement)
    .querySelector<HTMLElement>('[data-testid="chunk-actions-menu"]')
    ?.click();
  await fixture.whenStable();
}

describe('ChunkDetailHeader', () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [ChunkDetailHeader],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
  });

  it('names the chunk and its work item the way the board card does', async () => {
    const fixture = TestBed.createComponent(ChunkDetailHeader);
    fixture.componentRef.setInput('detail', ISSUE_DETAIL);
    fixture.componentRef.setInput('renderedStatus', ISSUE_DETAIL.status as string);
    fixture.componentRef.setInput('control', chunkControlStub());
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    const idLink = el.querySelector<HTMLAnchorElement>(
      '[data-testid="detail-id"]',
    );
    expect(idLink?.textContent?.trim()).toBe(ISSUE_DETAIL.chunk_id);
    // At narrow widths the id truncates with an ellipsis (styles), so the full id
    // stays recoverable through the title attribute rather than the rendered text.
    expect(idLink?.getAttribute('title')).toBe(ISSUE_DETAIL.chunk_id);
    // The chunk longname links out to its dedicated page.
    expect(idLink?.getAttribute('href')).toBe(
      `/board/chunk/${ISSUE_DETAIL.chunk_id}`,
    );
    const pointer = el.querySelector<HTMLAnchorElement>(
      'a[data-testid="detail-pointer"]',
    );
    expect(pointer?.textContent?.trim()).toBe('widget#42');
    expect(pointer?.getAttribute('href')).toBe(
      'https://github.com/acme/widget/issues/42',
    );
    expect(
      el.querySelector('[data-testid="detail-status"]')?.textContent,
    ).toContain('running');
  });

  it('surfaces who paused a chunk in the header', async () => {
    const fixture = TestBed.createComponent(ChunkDetailHeader);
    const detail = pausedDetail('paused');
    fixture.componentRef.setInput('detail', detail);
    fixture.componentRef.setInput('renderedStatus', detail.status);
    fixture.componentRef.setInput('control', chunkControlStub());
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(
      el.querySelector('[data-testid="chunk-pause-by"]')?.textContent,
    ).toContain('operator');
  });

  it('shows no chunk-pause-by when the chunk carries no open pause fact', async () => {
    const fixture = TestBed.createComponent(ChunkDetailHeader);
    fixture.componentRef.setInput('detail', ISSUE_DETAIL);
    fixture.componentRef.setInput('renderedStatus', ISSUE_DETAIL.status as string);
    fixture.componentRef.setInput('control', chunkControlStub());
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="chunk-pause-by"]')).toBeNull();
  });

  it('emits dismiss when the close button is activated', async () => {
    const fixture = TestBed.createComponent(ChunkDetailHeader);
    fixture.componentRef.setInput('detail', ISSUE_DETAIL);
    fixture.componentRef.setInput('renderedStatus', ISSUE_DETAIL.status as string);
    fixture.componentRef.setInput('control', chunkControlStub());
    let closed = false;
    fixture.componentInstance.dismiss.subscribe(() => (closed = true));
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    el.querySelector<HTMLButtonElement>(
      '[data-testid="detail-close"]',
    )?.click();
    expect(closed).toBe(true);
  });

  it('draws the close and actions controls as glyphs, not text', async () => {
    const fixture = TestBed.createComponent(ChunkDetailHeader);
    fixture.componentRef.setInput('detail', ISSUE_DETAIL);
    fixture.componentRef.setInput('renderedStatus', ISSUE_DETAIL.status as string);
    fixture.componentRef.setInput('control', chunkControlStub());
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    const close = el.querySelector('fleet-kit-close-button [data-testid="detail-close"]');
    expect(close?.querySelector('svg[aria-hidden="true"]')).not.toBeNull();
    expect(close?.textContent?.trim()).toBe('');
    expect(
      close?.getAttribute('aria-label') ??
        close?.querySelector('[aria-label]')?.getAttribute('aria-label'),
    ).toBe('Close');
    expect(el.querySelector('[data-testid="chunk-actions-menu"] svg.glyph--dots')).not.toBeNull();
  });

  it('draws no ⋮ actions menu without a control port', async () => {
    const fixture = TestBed.createComponent(ChunkDetailHeader);
    fixture.componentRef.setInput('detail', ROUTED_DETAIL);
    fixture.componentRef.setInput('renderedStatus', ROUTED_DETAIL.status as string);
    await fixture.whenStable();

    expect(
      (fixture.nativeElement as HTMLElement).querySelector(
        '[data-testid="chunk-actions-menu"]',
      ),
    ).toBeNull();
  });

  it('draws no close button when not closable', async () => {
    const fixture = TestBed.createComponent(ChunkDetailHeader);
    fixture.componentRef.setInput('detail', ISSUE_DETAIL);
    fixture.componentRef.setInput('renderedStatus', ISSUE_DETAIL.status as string);
    fixture.componentRef.setInput('closable', false);
    await fixture.whenStable();

    expect(
      (fixture.nativeElement as HTMLElement).querySelector(
        '[data-testid="detail-close"]',
      ),
    ).toBeNull();
  });

  // --- The claiming runner -----------------------------------

  it('names no runner for a chunk with no live route', async () => {
    const fixture = TestBed.createComponent(ChunkDetailHeader);
    fixture.componentRef.setInput('detail', ISSUE_DETAIL);
    fixture.componentRef.setInput('renderedStatus', ISSUE_DETAIL.status as string);
    fixture.componentRef.setInput('control', chunkControlStub());
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="route-info"]')).toBeNull();
  });

  it('names the routed runner as a plain fact on the identity line, no label', async () => {
    const fixture = TestBed.createComponent(ChunkDetailHeader);
    fixture.componentRef.setInput('detail', ROUTED_DETAIL);
    fixture.componentRef.setInput('renderedStatus', ROUTED_DETAIL.status as string);
    fixture.componentRef.setInput('control', chunkControlStub());
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    const runner = el.querySelector('[data-testid="route-info"]');
    expect(runner?.textContent?.trim()).toBe('R-01.r-claude');
    expect(runner?.closest('.d-sub')).not.toBeNull();
  });

  it('titles the runner with the whole display name and the full runner id', async () => {
    const fixture = TestBed.createComponent(ChunkDetailHeader);
    fixture.componentRef.setInput('detail', ROUTED_DETAIL);
    fixture.componentRef.setInput('renderedStatus', ROUTED_DETAIL.status as string);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    // The line may clip a long name, so its tooltip carries what the clip hides.
    expect(
      el.querySelector('[data-testid="route-info"]')?.getAttribute('title'),
    ).toBe('R-01.r-claude · rn_01');
  });

  // --- Pending status override (`bzh:frontend-pending-override`) -----------
  //
  // The merge itself (`renderedStatus` vs. the real `detail().status`) is the
  // container's, not this presentational component's — this header only renders
  // whatever the container already resolved (`chunk-detail.ts`'s `overrideStatus`/
  // `renderedStatus` own that merge and its own coverage). What this header still
  // owns: the chip tracks `renderedStatus` even where it disagrees with the real
  // `detail().status`.

  it('renders whatever renderedStatus names, even where it disagrees with the real status', async () => {
    const fixture = TestBed.createComponent(ChunkDetailHeader);
    fixture.componentRef.setInput('detail', ROUTED_DETAIL);
    fixture.componentRef.setInput('renderedStatus', 'paused');
    fixture.componentRef.setInput('control', chunkControlStub());
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(
      el.querySelector('[data-testid="detail-status"]')?.textContent?.trim(),
    ).toBe('paused');
  });

  it('re-renders the chip when renderedStatus changes', async () => {
    const fixture = TestBed.createComponent(ChunkDetailHeader);
    fixture.componentRef.setInput('detail', ROUTED_DETAIL);
    fixture.componentRef.setInput('renderedStatus', 'paused');
    fixture.componentRef.setInput('control', chunkControlStub());
    await fixture.whenStable();

    fixture.componentRef.setInput('renderedStatus', ROUTED_DETAIL.status as string);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(
      el.querySelector('[data-testid="detail-status"]')?.textContent?.trim(),
    ).toBe(ROUTED_DETAIL.status as string);
  });

  it('names no dependency edge on the identity line — the Work item box owns them', async () => {
    const fixture = TestBed.createComponent(ChunkDetailHeader);
    fixture.componentRef.setInput('detail', {
      ...ISSUE_DETAIL,
      neighborhood: {
        prerequisites: [
          {
            chunk_id: 'ch_01prereq00000000000000aaa',
            laneStatus: 'ready',
            satisfied: false,
          },
        ],
        dependents: [
          {
            chunk_id: 'ch_01dependent0000000000ccc',
            laneStatus: 'not_ready',
            satisfied: false,
          },
        ],
      },
    });
    fixture.componentRef.setInput('renderedStatus', ISSUE_DETAIL.status as string);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="detail-blocked-by"]')).toBeNull();
    expect(el.querySelector('[data-testid="detail-blocking"]')).toBeNull();
    // One pointer, the status, the node — two gaps between the three, so two dots.
    expect(el.querySelectorAll('[data-testid="detail-pointer"]')).toHaveLength(
      1,
    );
    expect(el.querySelectorAll('.d-sub .dot')).toHaveLength(2);
  });

  it.each([
    [{ id: 'urgent', slug: 'urgent' }, 'urgent', 2],
    [null, undefined, 1],
  ])('joins the urgency to the line only where the chunk has one: %j', async (urgency, shown, dots) => {
    const fixture = TestBed.createComponent(ChunkDetailHeader);
    fixture.componentRef.setInput('detail', { ...ISSUE_DETAIL, work_refs: [], route: null, project_name: null, urgency });
    fixture.componentRef.setInput('renderedStatus', ISSUE_DETAIL.status as string);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="chunk-urgency"]')?.textContent).toBe(shown);
    expect(el.querySelectorAll('.d-sub .dot')).toHaveLength(dots);
  });

  // --- Project and host ---------------------------------------

  it('leads the identity line with the project, its swatch beside its name when a color is known', async () => {
    const fixture = TestBed.createComponent(ChunkDetailHeader);
    fixture.componentRef.setInput('detail', {
      ...ISSUE_DETAIL,
      project_name: 'blizzard',
    });
    fixture.componentRef.setInput('renderedStatus', ISSUE_DETAIL.status as string);
    fixture.componentRef.setInput('projectColor', 'teal');
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    const project = el.querySelector('[data-testid="detail-project"]');
    expect(project?.textContent?.trim()).toBe('blizzard');
    expect(project?.querySelector('fleet-kit-swatch')).not.toBeNull();
    expect(el.querySelector('.d-sub')?.firstElementChild?.contains(project)).toBe(true);

    fixture.componentRef.setInput('projectColor', null);
    await fixture.whenStable();
    expect(
      el.querySelector('[data-testid="detail-project"] fleet-kit-swatch'),
    ).toBeNull();
  });

  it('names no project for a chunk carrying none', async () => {
    const fixture = TestBed.createComponent(ChunkDetailHeader);
    fixture.componentRef.setInput('detail', ISSUE_DETAIL);
    fixture.componentRef.setInput('renderedStatus', ISSUE_DETAIL.status as string);
    await fixture.whenStable();

    expect(
      (fixture.nativeElement as HTMLElement).querySelector(
        '[data-testid="detail-project"]',
      ),
    ).toBeNull();
  });

  it('names the runner host/runner where the app knows its host, in the fact and the action copy', async () => {
    const fixture = TestBed.createComponent(ChunkDetailHeader);
    fixture.componentRef.setInput('detail', ROUTED_DETAIL);
    fixture.componentRef.setInput('renderedStatus', ROUTED_DETAIL.status as string);
    fixture.componentRef.setInput('control', chunkControlStub());
    fixture.componentRef.setInput('runnerHosts', new Map([['rn_01', 'atlas']]));
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(
      el.querySelector('[data-testid="route-info"]')?.textContent?.trim(),
    ).toBe('atlas/r-claude');
    expect(
      el.querySelector('[data-testid="route-info"]')?.getAttribute('title'),
    ).toBe('atlas/r-claude · rn_01');
    await openMenu(fixture);
    expect(inOverlay('[data-testid="detach-chunk"]')?.textContent).toContain(
      'Detach from atlas/r-claude',
    );
  });

  it.each([
    ['done', 'detail-node', '🏁done'],
    ['done', 'detail-status', '🏁done'],
    ['stopped', 'detail-status', '🛑stopped'],
  ] as const)('marks the %s label from the chunk’s graph mint', async (status, label, expected) => {
    TestBed.overrideProvider(FLEET_MARKS, {
      useValue: signal({
        ...NO_FLEET_MARKS,
        done: new Map([['gr_1', { emoji: '🏁', iconUrl: null }]]),
        stopped: new Map([['gr_1', { emoji: '🛑', iconUrl: null }]]),
      }),
    });
    const fixture = TestBed.createComponent(ChunkDetailHeader);
    fixture.componentRef.setInput('detail', {
      ...ISSUE_DETAIL, status, terminal: true,
      current_node_id: label === 'detail-node' ? 'done' : 'nd_build',
    });
    fixture.componentRef.setInput('renderedStatus', status);
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector(`[data-testid="${label}"]`)?.textContent?.trim()).toBe(expected);
  });

  it('draws the marks of the holding runner, its host and the current node beside their names', async () => {
    TestBed.overrideProvider(FLEET_MARKS, {
      useValue: signal({
        ...NO_FLEET_MARKS,
        runner: new Map([['rn_01', { emoji: '🤖', iconUrl: null }]]),
        runnerHost: new Map([['rn_01', { emoji: '🏠', iconUrl: null }]]),
        node: new Map([['nd_build', { emoji: '🔨', iconUrl: null }]]),
      }),
    });
    const fixture = TestBed.createComponent(ChunkDetailHeader);
    fixture.componentRef.setInput('detail', { ...ROUTED_DETAIL, current_node_name: 'build' });
    fixture.componentRef.setInput('renderedStatus', ROUTED_DETAIL.status as string);
    fixture.componentRef.setInput('runnerHosts', new Map([['rn_01', 'atlas']]));
    await fixture.whenStable();
    const el = fixture.nativeElement as HTMLElement;

    expect(el.querySelector('[data-testid="route-info"]')?.textContent).toBe('🏠atlas/🤖r-claude');
    expect(el.querySelector('[data-testid="detail-node"]')?.textContent).toBe('🔨build');
  });
});

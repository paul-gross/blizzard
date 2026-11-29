import {
  ChangeDetectionStrategy,
  Component,
  provideZonelessChangeDetection,
  signal,
} from '@angular/core';
import { type ComponentFixture, TestBed } from '@angular/core/testing';
import {
  QueryClient,
  provideTanStackQuery,
} from '@tanstack/angular-query-experimental';

import { fromWorkItemsView } from 'fleet/chunk-page';
import { FLEET_CLOCK } from 'fleet/core';
import { type ChunkWorkItemsView, type WorkItemsView } from 'fleet/hub-api';
import {
  type RequestClientStub,
  stubError,
  stubHubClient,
  workItemEntry,
} from 'fleet/testing';
import {
  BOARD_WORK_ITEMS_RANDOM,
  injectBoardWorkItemDomainsQuery,
  injectBoardWorkItemsQuery,
  type WorkItemsChunk,
} from './board-work-items.query';
import { hubBoardChunkWorkItemsKey, hubChunkWorkItemsKey } from '../query-keys';

@Component({
  selector: 'app-test-board-work-items-host',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: '',
})
class TestHost {
  readonly chunkIds = signal<readonly string[]>([]);
  readonly chunks = signal<readonly WorkItemsChunk[]>([]);
  readonly workItems = injectBoardWorkItemsQuery(() => this.chunkIds(), () => this.chunks());
  readonly workItemDomains = injectBoardWorkItemDomainsQuery(() => this.chunkIds(), () => this.chunks());
}

const NOW = 10_000_000;
const MINUTE = 60_000;
const ids = (n: number) =>
  Array.from({ length: n }, (_, i) => `ch_${String(i).padStart(4, '0')}`);

/** The chunk ids a bulk `/api/work-items` request names. */
const idsOf = (search: string) =>
  new URLSearchParams(search).getAll('chunk_id');

const entry = (chunkId: string, title: string | null = chunkId, error: string | null = null) =>
  workItemEntry({
    source: 'hub',
    ref: chunkId,
    title,
    error,
    fetched_at: 't',
    label: null,
    body: null,
    web_url: null,
  });

const titled = (chunkId: string): WorkItemsView => ({ items: [entry(chunkId)] });

/** The bulk answer for the chunks a request names, omitting any in `omit`. */
const bulkAnswer = (
  search: string,
  omit: readonly string[] = [],
): ChunkWorkItemsView => ({
  chunks: Object.fromEntries(
    idsOf(search)
      .filter((id) => !omit.includes(id))
      .map((id) => [id, titled(id).items]),
  ),
});

/** A chunk's held record as the board writes it, expiring at `expiresAt`. */
const record = (chunkId: string, expiresAt: number) => ({ view: titled(chunkId), failure: null, readAt: NOW - MINUTE, expiresAt, refs: undefined });

/** A chunk pointing at `refs`. */
const pointing = (chunkId: string, ...refs: string[]): WorkItemsChunk => ({
  chunk_id: chunkId,
  work_refs: refs.map((ref) => ({ source: 'hub', ref })),
});

const refused = (detail: string) => stubError(502, { detail });

interface Held {
  readonly view: WorkItemsView;
  readonly failure: string | null;
  readonly expiresAt: number;
}

describe('injectBoardWorkItemsQuery', () => {
  let stub: RequestClientStub;
  let queryClient: QueryClient;
  let fixture: ComponentFixture<TestHost>;
  let now: number;
  let draws: number[];

  beforeEach(() => {
    vi.useFakeTimers();
    now = NOW;
    draws = [];
  });
  afterEach(() => {
    stub?.restore();
    queryClient?.clear();
    vi.useRealTimers();
  });

  const mount = (seed?: (client: QueryClient) => void) => {
    queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    seed?.(queryClient);
    TestBed.configureTestingModule({
      imports: [TestHost],
      providers: [
        provideZonelessChangeDetection(),
        provideTanStackQuery(queryClient),
        { provide: FLEET_CLOCK, useValue: () => now },
        { provide: BOARD_WORK_ITEMS_RANDOM, useValue: () => draws.shift() ?? 0.5 },
      ],
    });
    fixture = TestBed.createComponent(TestHost);
    return fixture;
  };

  const flush = async () => {
    for (let i = 0; i < 10; i += 1) {
      fixture.detectChanges();
      await vi.advanceTimersByTimeAsync(1);
    }
    fixture.detectChanges();
  };

  const show = async (chunkIds: readonly string[]) => {
    fixture.componentInstance.chunkIds.set(chunkIds);
    await flush();
    return fixture.componentInstance.workItems();
  };

  const readAll = async (chunkIds: readonly string[], seed?: (client: QueryClient) => void) => {
    mount(seed);
    return show(chunkIds);
  };

  /** Runs the clock and the recheck interval forward by `ms`. */
  const elapse = async (ms: number) => {
    now += ms;
    await vi.advanceTimersByTimeAsync(MINUTE);
    await flush();
  };

  const held = (chunkId: string) => queryClient.getQueryData<Held>(hubBoardChunkWorkItemsKey(chunkId));
  const requested = () => stub.requests.map((request) => idsOf(request.search));
  const answering = () => stubHubClient({ 'GET /api/work-items': ({ search }) => bulkAnswer(search) });

  /** A handler that answers only once released. */
  const gated = (answer: (search: string) => ChunkWorkItemsView | ReturnType<typeof refused> = bulkAnswer) => {
    let release!: () => void;
    let gate = Promise.resolve();
    const hold = () => {
      gate = new Promise<void>((resolve) => (release = resolve));
    };
    return {
      hold,
      release: () => release(),
      stub: stubHubClient({
        'GET /api/work-items': async ({ search }) => {
          await gate;
          return answer(search);
        },
      }),
    };
  };

  it('reads a board in sorted batches of at most 16, 150 chunks in ten requests', async () => {
    stub = answering();
    const all = ids(150);
    const found = await readAll([...all].reverse());

    expect(found.size).toBe(150);
    expect(found.get('ch_0149')?.items[0].title).toBe('ch_0149');
    expect(stub.requests).toHaveLength(10);
    expect(requested().every((batch) => batch.length <= 16)).toBe(true);
    expect(requested().flat().sort()).toEqual(all);
    for (const batch of requested()) expect(batch).toEqual([...batch].sort());
  });

  it('projects the same batches as translated domain items', async () => {
    stub = answering();
    await readAll(['ch_a', 'ch_b']);
    const domains = fixture.componentInstance.workItemDomains();

    expect(domains.size).toBe(2);
    expect(domains.get('ch_b')).toEqual({ ...fromWorkItemsView(titled('ch_b')), failure: null });
    expect(stub.requests).toHaveLength(1);
  });

  it('holds each success for its own draw between 45 and 75 minutes, never writing the dock entry', async () => {
    stub = answering();
    draws = [0, 0.999999];
    await readAll(['ch_a', 'ch_b']);

    expect(held('ch_a')!.expiresAt - NOW).toBe(45 * MINUTE);
    expect(held('ch_b')!.expiresAt - NOW).toBeGreaterThan(74 * MINUTE);
    expect(held('ch_b')!.expiresAt - NOW).toBeLessThanOrEqual(75 * MINUTE);
    expect(held('ch_a')!.view).toEqual(titled('ch_a'));
    expect(queryClient.getQueryData(hubChunkWorkItemsKey('ch_a'))).toBeUndefined();
  });

  it('keeps a held entry past five minutes unobserved', async () => {
    stub = answering();
    await readAll(['ch_a']);
    fixture.destroy();

    await vi.advanceTimersByTimeAsync(74 * MINUTE);

    expect(held('ch_a')).toBeDefined();
  });

  it('answers a chunk within its hold without a request, and re-reads one past it', async () => {
    stub = answering();
    const found = await readAll(['ch_live', 'ch_spent'], (client) => {
      client.setQueryData(hubBoardChunkWorkItemsKey('ch_live'), record('ch_live', NOW + 1));
      client.setQueryData(hubBoardChunkWorkItemsKey('ch_spent'), record('ch_spent', NOW));
    });

    expect(requested()).toEqual([['ch_spent']]);
    expect(found.get('ch_live')?.items[0].title).toBe('ch_live');
  });

  it("reuses the dock's recent read, even once invalidated, without writing it", async () => {
    stub = answering();
    const found = await readAll(['ch_dock', 'ch_new'], (client) => {
      client.setQueryData(hubChunkWorkItemsKey('ch_dock'), titled('ch_dock'), { updatedAt: NOW - 59 * MINUTE });
      void client.invalidateQueries({ queryKey: hubChunkWorkItemsKey('ch_dock') });
    });

    expect(requested()).toEqual([['ch_new']]);
    expect(found.get('ch_dock')?.items[0].title).toBe('ch_dock');
  });

  it("passes over a dock read past the hold, or one with a failed item", async () => {
    stub = answering();
    await readAll(['ch_failed', 'ch_old'], (client) => {
      client.setQueryData(hubChunkWorkItemsKey('ch_old'), titled('ch_old'), { updatedAt: NOW - 60 * MINUTE });
      client.setQueryData(
        hubChunkWorkItemsKey('ch_failed'),
        { items: [entry('ch_failed', null, 'forge said no')] },
        { updatedAt: NOW - MINUTE },
      );
    });

    expect(requested()).toEqual([['ch_failed', 'ch_old']]);
  });

  it('answers a chunk the bulk answer omits as carrying no items, without holding it', async () => {
    stub = stubHubClient({
      'GET /api/work-items': ({ search }) => bulkAnswer(search, ['ch_gone']),
    });
    const found = await readAll(['ch_gone', 'ch_ok']);

    expect(found.get('ch_gone')).toEqual({ items: [], failure: null });
    expect(found.get('ch_ok')?.items.length).toBe(1);
    expect(held('ch_gone')).toBeUndefined();
  });

  it('holds a failed bulk request for two minutes in place of the earlier answer', async () => {
    stub = stubHubClient({
      'GET /api/work-items': () => stubError(502, { detail: 'hub down' }),
    });
    const found = await readAll(['ch_a', 'ch_b'], (client) => {
      client.setQueryData(hubBoardChunkWorkItemsKey('ch_a'), record('ch_a', NOW - 1));
    });

    expect(found.get('ch_a')).toEqual({ items: [], failure: 'hub down' });
    expect(found.get('ch_b')?.failure).toBe('hub down');
    expect(held('ch_a')).toEqual({ view: { items: [] }, failure: 'hub down', readAt: NOW, expiresAt: NOW + 2 * MINUTE });
    expect(fixture.componentInstance.workItemDomains().get('ch_a')?.failure).toBe('hub down');
  });

  it('names a failure by its status where the answer carries no message', async () => {
    stub = stubHubClient({ 'GET /api/work-items': () => stubError(503, { detail: '' }) });
    const found = await readAll(['ch_a']);

    expect(found.get('ch_a')?.failure).toBe('HTTP 503');
  });

  it("holds a chunk with a per-pointer error for two minutes, carrying the item's message", async () => {
    stub = stubHubClient({
      'GET /api/work-items': () => ({ chunks: { ch_a: [entry('ch_a', null, 'forge said no')] } }),
    });
    const found = await readAll(['ch_a'], (client) => {
      client.setQueryData(hubBoardChunkWorkItemsKey('ch_a'), record('ch_a', NOW - 1));
    });

    expect(found.get('ch_a')?.items[0].error).toBe('forge said no');
    expect(held('ch_a')!.expiresAt).toBe(NOW + 2 * MINUTE);
  });

  it('re-reads only an expired chunk on the recheck, keeping what the card showed meanwhile', async () => {
    const forge = gated();
    stub = forge.stub;
    draws = [0, 1];
    await readAll(['ch_a', 'ch_b']);

    await elapse(10 * MINUTE);
    expect(stub.requests).toHaveLength(1);

    forge.hold();
    await elapse(36 * MINUTE);
    expect(requested()[1]).toEqual(['ch_a']);
    expect(stub.requests).toHaveLength(2);
    expect(fixture.componentInstance.workItems().get('ch_a')?.items[0].title).toBe('ch_a');
    expect(fixture.componentInstance.workItems().size).toBe(2);

    forge.release();
    await flush();
    expect(held('ch_a')!.expiresAt).toBeGreaterThan(now);
  });

  it('keeps each object, and the map, while a re-read changes nothing', async () => {
    stub = answering();
    await readAll(['ch_a', 'ch_b']);
    const before = fixture.componentInstance.workItems();
    const a = before.get('ch_a');

    await elapse(80 * MINUTE);

    expect(stub.requests).toHaveLength(2);
    expect(fixture.componentInstance.workItems()).toBe(before);
    expect(fixture.componentInstance.workItems().get('ch_a')).toBe(a);
  });

  it('keeps every remaining chunk while a reshuffled batch is pending', async () => {
    const forge = gated();
    stub = forge.stub;
    const all = ids(17);
    await readAll(all);
    const kept = fixture.componentInstance.workItems().get(all[16]);
    expect(fixture.componentInstance.workItemDomains().size).toBe(17);

    forge.hold();
    // Dropping the first id moves the last from the second batch into the first; the new batch re-reads one chunk
    // whose hold has run out.
    queryClient.removeQueries({ queryKey: hubBoardChunkWorkItemsKey(all[1]) });
    const found = await show(all.slice(1));

    expect(found.size).toBe(16);
    expect(found.get(all[16])).toBe(kept);
    expect(fixture.componentInstance.workItemDomains().size).toBe(16);
    forge.release();
  });

  // A board's list arrives in steps, and each change of ids leaves an earlier subscription behind in `injectQueries`.
  it.each([
    ['two steps', [(all: string[]) => all.slice(30)]],
    ['three steps', [(all: string[]) => all.slice(0, 5), (all: string[]) => all.slice(0, 20)]],
  ])('keeps every held chunk and its object through a reshuffle of a board that arrived in %s', async (_name, steps) => {
    stub = answering();
    const all = ids(40);
    mount();
    for (const step of steps) {
      await show(step(all));
      fixture.componentInstance.workItemDomains();
    }
    const before = new Map(await show(all));
    expect(fixture.componentInstance.workItemDomains().size).toBe(40);
    const sent = stub.requests.length;

    const found = await show(all.slice(1));

    expect(found.size).toBe(39);
    expect(all.slice(1).every((id) => found.get(id) === before.get(id))).toBe(true);
    expect(fixture.componentInstance.workItemDomains().size).toBe(39);
    expect(stub.requests).toHaveLength(sent);
  });

  it('reads a held chunk again once it points at other work items, as after a grouping', async () => {
    stub = stubHubClient({
      'GET /api/work-items': () => ({ chunks: { ch_a: [entry('1'), ...(fixture.componentInstance.chunks()[0].work_refs!.length > 1 ? [entry('2')] : [])] } }),
    });
    mount();
    fixture.componentInstance.chunks.set([pointing('ch_a', '1')]);
    await show(['ch_a']);
    await elapse(MINUTE);
    expect(stub.requests).toHaveLength(1);

    fixture.componentInstance.chunks.set([pointing('ch_a', '1', '2')]);
    await flush();
    await elapse(MINUTE);

    expect(stub.requests).toHaveLength(2);
    expect(fixture.componentInstance.workItems().get('ch_a')?.items.map((item) => item.ref)).toEqual(['1', '2']);

    await elapse(MINUTE);
    expect(stub.requests).toHaveLength(2);
  });

  it("passes over a dock read that does not name the chunk's work items", async () => {
    stub = answering();
    mount((client) => client.setQueryData(hubChunkWorkItemsKey('ch_a'), titled('ch_a'), { updatedAt: NOW - MINUTE }));
    fixture.componentInstance.chunks.set([pointing('ch_a', 'ch_a', 'absorbed')]);
    await show(['ch_a']);

    expect(requested()).toEqual([['ch_a']]);
  });

  // A project-lens switch hands the board an empty id list on the way to the next one.
  it.each([
    ['directly', false],
    ['through an empty list', true],
  ])("does not bring an older cached batch's answer back over a later read, switching %s", async (_, emptied) => {
    let title = 'v1';
    stub = stubHubClient({
      'GET /api/work-items': ({ search }) => ({ chunks: Object.fromEntries(idsOf(search).map((id) => [id, [entry(id, title)]])) }),
    });
    await readAll(['ch_a', 'ch_b']);
    title = 'v2';
    now += 80 * MINUTE;
    await show(['ch_a']);
    expect(fixture.componentInstance.workItems().get('ch_a')?.items[0].title).toBe('v2');
    if (emptied) await show([]);

    const titles: (string | null | undefined)[] = [];
    fixture.componentInstance.chunkIds.set(['ch_a', 'ch_b']);
    for (let i = 0; i < 10; i += 1) {
      titles.push(fixture.componentInstance.workItems().get('ch_a')?.items[0].title);
      fixture.detectChanges();
      await vi.advanceTimersByTimeAsync(1);
    }

    expect(new Set(titles)).toEqual(new Set(['v2']));
  });

  it("does not bring an older cached batch's answer back over a later read in a view mounted afresh", async () => {
    let title = 'v1';
    stub = stubHubClient({
      'GET /api/work-items': ({ search }) => ({ chunks: Object.fromEntries(idsOf(search).map((id) => [id, [entry(id, title)]])) }),
    });
    await readAll(['ch_a', 'ch_b']);
    title = 'v2';
    now += 80 * MINUTE;
    await show(['ch_a']);
    fixture.destroy();

    fixture = TestBed.createComponent(TestHost);
    fixture.componentInstance.chunkIds.set(['ch_a', 'ch_b']);
    fixture.detectChanges();

    expect(fixture.componentInstance.workItems().get('ch_a')?.items[0].title).toBe('v2');
  });

  it("does not bring an older cached batch's answer back over a later dock read", async () => {
    stub = stubHubClient({
      'GET /api/work-items': ({ search }) => ({ chunks: Object.fromEntries(idsOf(search).map((id) => [id, [entry(id, 'v1')]])) }),
    });
    await readAll(['ch_a', 'ch_b']);
    now += 80 * MINUTE;
    queryClient.setQueryData(hubChunkWorkItemsKey('ch_a'), { items: [entry('ch_a', 'v2')] }, { updatedAt: now });
    await show(['ch_a']);
    await show([]);

    fixture.componentInstance.chunkIds.set(['ch_a', 'ch_b']);
    fixture.detectChanges();

    expect(fixture.componentInstance.workItems().get('ch_a')?.items[0].title).toBe('v2');
  });

  it('writes nothing for an aborted read', async () => {
    const forge = gated(() => refused('aborted'));
    stub = forge.stub;
    const seeded = record('ch_a', NOW - 1);
    forge.hold();
    await readAll(['ch_a'], (client) => client.setQueryData(hubBoardChunkWorkItemsKey('ch_a'), seeded));

    await show([]);
    forge.release();
    await flush();

    expect(held('ch_a')).toEqual(seeded);
  });

  it("shows a batch's titles as soon as it answers, while a later batch still reads", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    const all = ids(17);
    stub = stubHubClient({
      'GET /api/work-items': async ({ search }) => {
        if (idsOf(search).includes(all[16])) await gate;
        return bulkAnswer(search);
      },
    });
    await readAll(all);

    expect(fixture.componentInstance.workItems().size).toBe(16);
    expect(fixture.componentInstance.workItems().has(all[16])).toBe(false);

    release();
    await flush();
    expect(fixture.componentInstance.workItems().has(all[16])).toBe(true);
  });
});

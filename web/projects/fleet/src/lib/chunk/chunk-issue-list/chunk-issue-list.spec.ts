import { provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter, Router } from '@angular/router';
import { FLEET_MARKS, NO_FLEET_MARKS } from '../../core/marks/fleet-marks';

import { APP_SCOPE, type InAppLink } from '../../core/app-scope';
import type { WorkItemAuthor as WorkItemAuthorView, WorkItem as WorkItemEntry } from '../chunk-detail/work-item.model';
import { workItem } from '../../testing/builders/chunk';
import { ChunkIssueList } from './chunk-issue-list';

describe('ChunkIssueList', () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [ChunkIssueList],
      providers: [provideZonelessChangeDetection(), provideRouter([])],
    }).compileComponents();
  });

  function item(overrides: Partial<WorkItemEntry> & Pick<WorkItemEntry, 'source' | 'ref'>): WorkItemEntry {
    return workItem({
      label: `${overrides.source}#${overrides.ref}`,
      web_url: `https://forge.example/${overrides.source}/issues/${overrides.ref}`,
      fetched_at: '2026-08-20T00:00:00Z',
      title: 'A ticket',
      body: 'the body',
      comments: [],
      error: null,
      author: null,
      stated_priority: null,
      ...overrides,
    });
  }

  function hubItem(overrides: Partial<WorkItemEntry> & { ref: string; author: WorkItemAuthorView }): WorkItemEntry {
    return item({
      source: 'hub',
      hub_source: true,
      web_url: `/board/chunk/ch_${overrides.ref}`,
      body: '# heading\n\nplain body',
      ...overrides,
    });
  }

  const USER_AUTHOR: WorkItemAuthorView = {
    kind: 'user',
    user_id: 'usr_1',
    login: 'alice',
    runner_id: null,
    runner_name: null,
    chunk_id: null,
    node_name: null,
  };

  const FLEET_AUTHOR: WorkItemAuthorView = {
    kind: 'fleet',
    user_id: null,
    login: null,
    runner_id: 'rn_01KXKVVF1J3D6H6VYZ3XYNABF3',
    runner_name: 'r-claude',
    chunk_id: 'ch_proposer',
    node_name: 'triage',
  };

  async function render(items: readonly WorkItemEntry[]) {
    const fixture = TestBed.createComponent(ChunkIssueList);
    fixture.componentRef.setInput('items', items);
    await fixture.whenStable();
    return { fixture, el: fixture.nativeElement as HTMLElement };
  }

  it('renders the ticket name before the ref, the ref as a link', async () => {
    const { el } = await render([item({ source: 'widget', ref: '42', title: 'The widget flake' })]);
    const row = el.querySelector('[data-testid="issue-row"]') as HTMLElement;
    expect(row.querySelector('[data-testid="issue-name"]')?.textContent).toBe('The widget flake');
    const link = el.querySelector<HTMLAnchorElement>('[data-testid="issue-ref"]');
    expect(link?.textContent?.trim()).toBe('widget#42');
    expect(link?.getAttribute('href')).toBe('https://forge.example/widget/issues/42');
  });

  it('renders the ref link beside the accordion trigger, not nested inside its button', async () => {
    const { el } = await render([item({ source: 'widget', ref: '42' })]);
    const link = el.querySelector<HTMLAnchorElement>('[data-testid="issue-ref"]');
    expect(link?.closest('button')).toBeNull();
  });

  it('starts expanded when there is exactly one issue', async () => {
    const { el } = await render([item({ source: 'widget', ref: '42' })]);
    expect(el.querySelector('[data-testid="accordion-section-head"]')?.getAttribute('aria-expanded')).toBe('true');
    expect(el.querySelector('[data-testid="issue-body"]')).not.toBeNull();
  });

  it('starts every section collapsed when there is more than one issue', async () => {
    const { el } = await render([item({ source: 'widget', ref: '42' }), item({ source: 'widget', ref: '43' })]);
    const heads = el.querySelectorAll('[data-testid="accordion-section-head"]');
    expect(heads).toHaveLength(2);
    for (const head of Array.from(heads)) {
      expect(head.getAttribute('aria-expanded')).toBe('false');
    }
    expect(el.querySelector('[data-testid="issue-body"]')).toBeNull();
  });

  it('toggles one section without disturbing the others, and more than one can read open at once', async () => {
    const { fixture, el } = await render([
      item({ source: 'widget', ref: '42', title: 'First' }),
      item({ source: 'widget', ref: '43', title: 'Second' }),
    ]);
    const heads = el.querySelectorAll<HTMLButtonElement>('[data-testid="accordion-section-head"]');
    heads[0].click();
    await fixture.whenStable();
    heads[1].click();
    await fixture.whenStable();

    const headsAfter = el.querySelectorAll('[data-testid="accordion-section-head"]');
    expect(headsAfter[0].getAttribute('aria-expanded')).toBe('true');
    expect(headsAfter[1].getAttribute('aria-expanded')).toBe('true');
    expect(el.querySelectorAll('[data-testid="issue-body"]')).toHaveLength(2);
  });

  it('keeps the ref link independently clickable without toggling the section', async () => {
    const { fixture, el } = await render([
      item({ source: 'widget', ref: '42' }),
      item({ source: 'widget', ref: '43' }),
    ]);
    const link = el.querySelector<HTMLAnchorElement>('[data-testid="issue-ref"]');
    // jsdom-style anchor navigation throws unless prevented; the assertion that
    // matters here is the one below — the click never reached the accordion's
    // own toggle handler.
    link?.addEventListener('click', (e) => e.preventDefault());
    link?.click();
    await fixture.whenStable();

    expect(el.querySelector('[data-testid="accordion-section-head"]')?.getAttribute('aria-expanded')).toBe('false');
  });

  it('renders a sane header when the title is missing, rather than a dangling ref (toy-api-style forge failure)', async () => {
    const { el } = await render([
      item({
        source: 'toyapi',
        ref: '1',
        title: null,
        body: null,
        error: "failed to read toyapi#1: Client error '404 Not Found'",
      }),
    ]);
    expect(el.querySelector('[data-testid="issue-name"]')?.textContent).toBe('—');
    expect(el.querySelector('[data-testid="issue-ref"]')?.textContent?.trim()).toBe('toyapi#1');
    // A single issue starts expanded, so the per-item error notice is visible.
    expect(el.querySelector('[data-testid="issue-item-error"]')?.textContent).toContain('404 Not Found');
    expect(el.querySelector('[data-testid="issue-body"]')).toBeNull();
  });

  it('shows the no-messages notice for an issue with none, once expanded', async () => {
    const { el } = await render([item({ source: 'widget', ref: '42', comments: [] })]);
    expect(el.querySelector('[data-testid="issue-no-messages"]')).not.toBeNull();
    expect(el.querySelector('[data-testid="issue-messages"]')).toBeNull();
  });

  it('lists every message for an issue that has them', async () => {
    const { el } = await render([item({ source: 'widget', ref: '42', comments: ['seen it too', 'repro attached'] })]);
    const messages = [...el.querySelectorAll('[data-testid="issue-message"]')].map((m) => m.textContent?.trim());
    expect(messages).toEqual(['seen it too', 'repro attached']);
  });

  it.each([false, true])('renders a loaded description through safe Markdown (hub_source=%s)', async (hub_source) => {
    const initial = item({ source: hub_source ? 'hub' : 'github', hub_source, ref: '42', body: null, error: 'source unavailable' });
    const { fixture, el } = await render([initial]);
    expect(el.querySelector('[data-testid="issue-body"]')).toBeNull();

    fixture.componentRef.setInput('items', [{
      ...initial,
      error: null,
      body: '# Loaded description\n\n**Important** and `code`\n\n- first\n- second\n\n[Safe](https://example.test/issue) [Unsafe](javascript:alert)\n\n<img src=x onerror=alert(1)>',
    }]);
    await fixture.whenStable();

    const body = el.querySelector('[data-testid="issue-body"]')!;
    expect(el.querySelector('[data-testid="issue-item-error"]')).toBeNull();
    expect(body.tagName.toLowerCase()).toBe('fleet-kit-markdown');
    expect(body.querySelector('h1')?.textContent?.trim()).toBe('Loaded description');
    expect(body.querySelector('strong')?.textContent).toBe('Important');
    expect(body.querySelector('code')?.textContent).toBe('code');
    expect(body.querySelectorAll('li')).toHaveLength(2);
    const link = body.querySelector('a')!;
    expect(link.getAttribute('href')).toBe('https://example.test/issue');
    expect(link.getAttribute('target')).toBe('_blank');
    expect(link.getAttribute('rel')).toBe('noreferrer');
    expect(body.querySelectorAll('a')).toHaveLength(1);
    expect(body.querySelector('[data-testid="markdown-inert-link"]')?.textContent).toBe('Unsafe');
    expect(body.querySelector('img')).toBeNull();
    expect(body.textContent).toContain('<img src=x onerror=alert(1)>');
  });

  it('keeps an unavailable source error literal and hides stale description and messages', async () => {
    const error = 'source unavailable <img src=x onerror=alert(1)>';
    const { el } = await render([item({ source: 'github', ref: '42', error, body: '# Stale', comments: ['stale message'] })]);

    expect(el.querySelector('[data-testid="issue-item-error"]')?.textContent).toContain(error);
    expect(el.querySelector('img')).toBeNull();
    expect(el.querySelector('[data-testid="issue-body"]')).toBeNull();
    expect(el.querySelector('[data-testid="issue-messages"]')).toBeNull();
    expect(el.querySelector('[data-testid="issue-ref"]')?.textContent).toContain('github#42');
  });

  // --- The hub idiom ------------------------------------------

  it('a hub entry renders its markdown body, a user authorship line, stated priority, and no forge anchor', async () => {
    const { el } = await render([hubItem({ ref: '1', author: USER_AUTHOR, stated_priority: 'high' })]);

    expect(el.querySelector('[data-testid="issue-body"] h1')?.textContent?.trim()).toBe('heading');
    expect(el.querySelector('[data-testid="issue-author"]')?.textContent).toContain('alice');
    expect(el.querySelector('[data-testid="issue-priority"]')?.textContent?.trim()).toBe('high');
    const ref = el.querySelector<HTMLAnchorElement>('[data-testid="issue-ref"]');
    expect(ref?.getAttribute('target')).toBeNull();
    expect(ref?.getAttribute('rel')).toBeNull();
  });

  it('opens an absolute hub URL as an external link without routing it through the runner', async () => {
    const router = TestBed.inject(Router);
    const navigate = vi.spyOn(router, 'navigateByUrl');
    const { el } = await render([hubItem({
      ref: '1', author: USER_AUTHOR, web_url: 'http://127.0.0.1:4642/board/chunk/ch_holder',
    })]);
    const ref = el.querySelector<HTMLAnchorElement>('[data-testid="issue-ref"]')!;
    expect(ref.href).toBe('http://127.0.0.1:4642/board/chunk/ch_holder');
    expect(ref.target).toBe('_blank');
    expect(ref.rel).toBe('noreferrer');
    const event = new MouseEvent('click', { bubbles: true, cancelable: true });
    ref.addEventListener('click', (e) => e.preventDefault());
    ref.dispatchEvent(event);
    expect(navigate).not.toHaveBeenCalled();
  });

  it('does not treat a protocol-relative hub URL as an in-app route', async () => {
    const { el } = await render([hubItem({ ref: '1', author: USER_AUTHOR, web_url: '//hub.example/board/chunk/ch_1' })]);
    const ref = el.querySelector<HTMLAnchorElement>('[data-testid="issue-ref"]')!;
    expect(new URL(ref.href).host).toBe('hub.example');
    expect(ref.target).toBe('_blank');
  });

  it('keeps a relative hub URL in the scoped router and navigates on click', async () => {
    TestBed.overrideProvider(APP_SCOPE, {
      useValue: { path: (link: InAppLink) => `/p/widgets${link}`, query: () => ({}) },
    });
    const router = TestBed.inject(Router);
    const navigate = vi.spyOn(router, 'navigateByUrl').mockResolvedValue(true);
    const { fixture, el } = await render([hubItem({ ref: '1', author: USER_AUTHOR })]);
    const ref = el.querySelector<HTMLAnchorElement>('[data-testid="issue-ref"]')!;
    expect(ref.getAttribute('href')).toBe('/p/widgets/board/chunk/ch_1');
    expect(new URL(ref.href).pathname).toBe('/p/widgets/board/chunk/ch_1');
    ref.click();
    await fixture.whenStable();
    expect(navigate).toHaveBeenCalledOnce();
    expect(router.serializeUrl(navigate.mock.calls[0][0] as ReturnType<Router['parseUrl']>)).toBe('/p/widgets/board/chunk/ch_1');
  });

  it('a fleet-authored entry names the runner, chunk, and node, the chunk a routerLink through linkBase()', async () => {
    const { el } = await render([hubItem({ ref: '2', author: FLEET_AUTHOR })]);

    const author = el.querySelector('[data-testid="issue-author"]');
    expect(author?.textContent?.replace(/\s+/g, ' ')).toContain('Proposed by runner R-ABF3.r-claude, chunk');
    expect(author?.textContent).toContain('triage');
    const chunkLink = el.querySelector<HTMLAnchorElement>('[data-testid="issue-author-chunk"]');
    expect(chunkLink?.textContent?.trim()).toBe('ch_proposer');
    expect(chunkLink?.getAttribute('href')).toBe('/board/chunk/ch_proposer');
  });

  it('a fleet-authored entry whose runner carries no name names it by its compact id', async () => {
    const author: WorkItemAuthorView = { ...FLEET_AUTHOR, runner_id: 'rn_01KXKVVF1J3D6H6VYZ3XYN7Q2M', runner_name: null };
    const { el } = await render([hubItem({ ref: '2', author })]);

    expect(el.querySelector('[data-testid="issue-author"]')?.textContent?.replace(/\s+/g, ' ')).toContain(
      'Proposed by runner R-7Q2M, chunk',
    );
  });

  it('shows an unknown priority verbatim with the fallback tone', async () => {
    const { el } = await render([hubItem({ ref: '1', author: USER_AUTHOR, stated_priority: { kind: 'unknown', raw: 'future' } })]);
    expect(el.querySelector('[data-testid="issue-priority"]')?.textContent?.trim()).toBe('future');
  });

  it('a successfully fetched hub entry on a terminal chunk still renders the hub idiom — author alone is enough', async () => {
    const { el } = await render([hubItem({ ref: '4', author: USER_AUTHOR, web_url: null })]);

    expect(el.querySelector('[data-testid="issue-body"] h1')?.textContent?.trim()).toBe('heading');
    expect(el.querySelector('[data-testid="issue-author"]')?.textContent).toContain('alice');
    const ref = el.querySelector<HTMLAnchorElement>('[data-testid="issue-ref"]');
    expect(ref?.getAttribute('target')).toBeNull();
    expect(ref?.getAttribute('rel')).toBeNull();
  });

  it('an errored hub entry still routes in-app — web_url discriminates the idiom, never author alone', async () => {
    const { el } = await render([
      item({
        source: 'hub',
        hub_source: true,
        ref: '3',
        web_url: '/board/chunk/ch_3',
        error: 'no open hub:3 work item exists',
        title: null,
        body: null,
      }),
    ]);

    const ref = el.querySelector<HTMLAnchorElement>('[data-testid="issue-ref"]');
    expect(ref?.getAttribute('href')).toBe('/board/chunk/ch_3');
    expect(ref?.getAttribute('target')).toBeNull();
    expect(ref?.getAttribute('rel')).toBeNull();
  });

  it('an errored hub entry with no live chunk holder still renders the hub idiom — source discriminates, not author or web_url', async () => {
    const { el } = await render([
      item({
        source: 'hub',
        hub_source: true,
        ref: '5',
        web_url: null,
        error: 'no open hub:5 work item exists',
        title: null,
        body: null,
      }),
    ]);

    const ref = el.querySelector<HTMLAnchorElement>('[data-testid="issue-ref"]');
    expect(ref?.getAttribute('target')).toBeNull();
    expect(ref?.getAttribute('rel')).toBeNull();
  });

  it('a forge entry renders unchanged — anchor included, no author line, no priority badge', async () => {
    const { el } = await render([item({ source: 'widget', ref: '42' })]);

    expect(el.querySelector('[data-testid="issue-ref"]')?.getAttribute('target')).toBe('_blank');
    expect(el.querySelector('[data-testid="issue-body"] h1')).toBeNull();
    expect(el.querySelector('[data-testid="issue-author"]')).toBeNull();
    expect(el.querySelector('[data-testid="issue-priority"]')).toBeNull();
  });

  it('a mixed chunk renders both idioms in pointer order, one entry error suppressing neither the other nor the pane', async () => {
    const { fixture, el } = await render([
      hubItem({ ref: '3', author: USER_AUTHOR, title: 'hub-authored', error: 'no open hub:3 work item exists' }),
      item({ source: 'widget', ref: '42', title: 'forge-tracked' }),
    ]);

    const names = [...el.querySelectorAll('[data-testid="issue-name"]')].map((n) => n.textContent);
    expect(names).toEqual(['hub-authored', 'forge-tracked']);
    // Two entries: each starts collapsed, so expand both to check their bodies.
    const heads = el.querySelectorAll<HTMLButtonElement>('[data-testid="accordion-section-head"]');
    heads[0].click();
    heads[1].click();
    await fixture.whenStable();
    const errors = el.querySelectorAll('[data-testid="issue-item-error"]');
    expect(errors).toHaveLength(1);
    expect(errors[0].textContent).toContain('no open hub:3 work item exists');
    expect(el.querySelector('[data-testid="issue-body"]')?.textContent).toContain('the body');
  });

  it("draws the proposing runner's mark beside its name", async () => {
    TestBed.overrideProvider(FLEET_MARKS, { useValue: signal({ ...NO_FLEET_MARKS, runner: new Map([[FLEET_AUTHOR.runner_id!, { emoji: '🤖', iconUrl: null }]]) }) });
    const { el } = await render([hubItem({ ref: '1', author: FLEET_AUTHOR })]);
    expect(el.querySelector('[data-testid="issue-author"] fleet-marked-names')?.textContent).toMatch(/🤖.*r-claude$/u);
  });
});

import { Component, provideZonelessChangeDetection } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { Router, provideRouter } from '@angular/router';

import { AppScope } from 'fleet/shell';

import {
  ProjectLens,
  lensLink,
  lensSegmentOf,
  lensSource,
  lensedUrl,
  provideProjectLens,
  unlensedUrl,
  viewOf,
} from './project-lens';

@Component({ selector: 'app-test-lens-view', template: '' })
class TestLensView {}

describe('lensSource', () => {
  it('keeps the whole unlensed location, record, query and fragment', () => {
    expect(lensSource('/board/chunk/chk_1?layout=list#x')).toBe('/board/chunk/chk_1?layout=list#x');
    expect(lensSource('/p/a/gardening/findings/f1?r=1')).toBe('/gardening/findings/f1?r=1');
  });

  it('falls back to the board for an absent, relative, protocol-relative, root, public or picker source', () => {
    for (const from of [null, undefined, '', 'fleet', '//evil.example/x', '/', '/?a=1', '/login', '/invite/x', '/lens', '/lens?from=%2Ffleet', '/p/a/lens?from=lens', '/p/a', '/p'])
      expect(lensSource(from)).toBe('/board');
  });
});

describe('the lens in a board URL', () => {
  it('reads the project segment of a lensed URL, and none of a URL on All', () => {
    expect(lensSegmentOf('/p/blizzard/board?chunk=chk_1')).toBe('blizzard');
    expect(lensSegmentOf('/p/proj_01J/events')).toBe('proj_01J');
    expect(lensSegmentOf('/board')).toBeNull();
    expect(lensSegmentOf('/')).toBeNull();
  });

  it('removes and adds the lens prefix, keeping the view, the query and the fragment', () => {
    expect(unlensedUrl('/p/blizzard/gardening/runs?since=7d')).toBe(
      '/gardening/runs?since=7d',
    );
    expect(unlensedUrl('/p/blizzard')).toBe('/');
    expect(unlensedUrl('/events')).toBe('/events');
    expect(lensedUrl('/gardening/runs?since=7d', 'blizzard')).toBe(
      '/p/blizzard/gardening/runs?since=7d',
    );
    expect(lensedUrl('/', 'blizzard')).toBe('/p/blizzard');
    expect(lensedUrl('/board', null)).toBe('/board');
  });

  it('never lenses a public page', () => {
    expect(lensedUrl('/login', 'blizzard')).toBe('/login');
    expect(lensedUrl('/invite/tok_1', 'blizzard')).toBe('/invite/tok_1');
  });

  it('keeps a link to a view under the lens, and leaves relative, public and already-lensed links alone', () => {
    expect(lensLink('/board', 'blizzard')).toBe('/p/blizzard/board');
    expect(lensLink(['/board', 'chunk', 'chk_1'], 'blizzard')).toEqual([
      '/p',
      'blizzard',
      'board',
      'chunk',
      'chk_1',
    ]);
    expect(lensLink(['/board/chunk', 'chk_1'], 'blizzard')).toEqual([
      '/p',
      'blizzard',
      'board',
      'chunk',
      'chk_1',
    ]);
    expect(lensLink(['chk_1'], 'blizzard')).toEqual(['chk_1']);
    expect(lensLink(['/login'], 'blizzard')).toEqual(['/login']);
    expect(lensLink(['/p', 'other', 'board'], 'blizzard')).toEqual([
      '/p',
      'other',
      'board',
    ]);
    expect(lensLink(['/board'], null)).toEqual(['/board']);
  });

  it('keeps the view and its tab across a lens change, and drops the record', () => {
    expect(viewOf('/p/blizzard/board/chunk/chk_1?tab=general')).toBe('/board');
    expect(viewOf('/gardening/scopes/web-ui?q=x')).toBe('/gardening/scopes');
    expect(viewOf('/setup/work-sources/github')).toBe('/setup/work-sources');
    expect(viewOf('/p/blizzard/settings/members?q=x')).toBe('/settings/members');
    expect(viewOf('/admin/work-sources/github')).toBe('/admin');
    expect(viewOf('/p/blizzard')).toBe('/board');
  });
});

describe('ProjectLens', () => {
  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        provideZonelessChangeDetection(),
        provideRouter([
          {
            path: 'p/:projectSlug',
            children: [{ path: '**', component: TestLensView }],
          },
          { path: '**', component: TestLensView },
        ]),
      ],
    });
  });

  it('follows the URL: a link keeps the lens the board is on', async () => {
    const lens = TestBed.inject(ProjectLens);
    const router = TestBed.inject(Router);

    await router.navigateByUrl('/p/blizzard/events');
    expect(lens.slug()).toBe('blizzard');
    expect(lens.link(['/board', 'chunk', 'chk_1'])).toEqual([
      '/p',
      'blizzard',
      'board',
      'chunk',
      'chk_1',
    ]);

    await router.navigateByUrl('/events');
    expect(lens.slug()).toBeNull();
    expect(lens.link(['/board'])).toEqual(['/board']);
  });

  it('switches the lens and keeps the view the board is on', async () => {
    const lens = TestBed.inject(ProjectLens);
    const router = TestBed.inject(Router);

    await router.navigateByUrl('/gardening/findings/fnd_1?routine=r');
    await lens.switchTo('blizzard');
    expect(router.url).toBe('/p/blizzard/gardening/findings');

    await lens.switchTo('celestial');
    expect(router.url).toBe('/p/celestial/gardening/findings');

    await lens.switchTo(null);
    expect(router.url).toBe('/gardening/findings');
  });

  it('switches from an explicit source, keeping layout or tab but dropping record state', async () => {
    const lens = TestBed.inject(ProjectLens);
    const router = TestBed.inject(Router);

    await router.navigateByUrl('/p/a/lens?from=x');
    await lens.switchTo('b', '/board/chunk/chk_1?layout=list#x');
    expect(router.url).toBe('/p/b/board?layout=list');
    await lens.switchTo(null, '/gardening/findings/f1');
    expect(router.url).toBe('/gardening/findings');
    await lens.switchTo('a', '/setup/projects/p1?q=1');
    expect(router.url).toBe('/p/a/setup/projects');
    await lens.switchTo('b', '/settings/members?q=1');
    expect(router.url).toBe('/p/b/settings/members');
    await lens.switchTo(null, null);
    expect(router.url).toBe('/settings/members');
  });

  it.each(['board', 'list', 'tracks'])('keeps the %s layout across All and project lens switches', async (layout) => {
    const lens = TestBed.inject(ProjectLens);
    const router = TestBed.inject(Router);
    await router.navigateByUrl(`/board/chunk/c1?layout=${layout}&tab=work&question=q1#details`);

    for (const [slug, path] of [['a', '/p/a/board'], ['b', '/p/b/board'], [null, '/board']] as const) {
      await lens.switchTo(slug);
      expect(router.url).toBe(`${path}?layout=${layout}`);
    }
  });

  it.each(['board', 'list', 'tracks'])('keeps %s from explicit picker sources on All or a project', async (layout) => {
    const lens = TestBed.inject(ProjectLens);
    const router = TestBed.inject(Router);
    for (const source of ['/board', '/p/a/board']) {
      for (const [slug, path] of [['b', '/p/b/board'], [null, '/board']] as const) {
        await router.navigateByUrl('/lens?from=ignored');
        await lens.switchTo(slug, `${source}/chunk/c1?layout=${layout}&gate=g1&tab=general#details`);
        expect(router.url).toBe(`${path}?layout=${layout}`);
      }
    }
  });

  it('does not carry an invalid, absent or non-board layout into the next lens', async () => {
    const lens = TestBed.inject(ProjectLens);
    const router = TestBed.inject(Router);
    for (const source of ['/board?layout=grid', '/board?chunk=c1', '/board?layout=LIST']) {
      await lens.switchTo('b', source);
      expect(router.url).toBe('/p/b/board');
    }
    await lens.switchTo(null, '/p/a/gardening/findings/f1?layout=tracks#details');
    expect(router.url).toBe('/gardening/findings');
  });

  it('drops an unknown layout when switching the lens from the board it is on', async () => {
    const lens = TestBed.inject(ProjectLens);
    const router = TestBed.inject(Router);
    await router.navigateByUrl('/board/chunk/c1?layout=grid#details');
    await lens.switchTo('a');
    expect(router.url).toBe('/p/a/board');
    await lens.switchTo(null);
    expect(router.url).toBe('/board');
  });

  it('tracks the unlensed location the board is on as its source', async () => {
    const lens = TestBed.inject(ProjectLens);
    await TestBed.inject(Router).navigateByUrl('/p/a/board/chunk/c1?layout=list#x');
    expect(lens.source()).toBe('/board/chunk/c1?layout=list#x');
  });

  it('holds a notice until it is dismissed or the lens is switched', async () => {
    const lens = TestBed.inject(ProjectLens);
    await TestBed.inject(Router).navigateByUrl('/board');

    lens.notify('No project “gone” in this tenant. Showing all projects.');
    expect(lens.notice()).toContain('gone');
    lens.dismissNotice();
    expect(lens.notice()).toBeNull();

    lens.notify('again');
    await lens.switchTo('blizzard');
    expect(lens.notice()).toBeNull();
  });

  it('releases a resolution waiting on the shell once the shell has entered its tenant', async () => {
    const lens = TestBed.inject(ProjectLens);
    let released = false;
    void lens.whenReady().then(() => (released = true));

    lens.settle(false);
    await Promise.resolve();
    expect(released).toBe(false);

    lens.settle(true);
    await Promise.resolve();
    expect(released).toBe(true);
    await expect(lens.whenReady()).resolves.toBeUndefined();
  });
});

describe("the hub's app scope", () => {
  const setup = async (url: string) => {
    TestBed.configureTestingModule({
      providers: [
        provideZonelessChangeDetection(),
        provideRouter([
          { path: 'p/:projectSlug', children: [{ path: '**', component: TestLensView }] },
          { path: '**', component: TestLensView },
        ]),
        provideProjectLens(),
      ],
    });
    const router = TestBed.inject(Router);
    await router.navigateByUrl(url);
    const scope = TestBed.inject(AppScope);
    return (target: string | readonly unknown[], query?: Record<string, unknown>) =>
      router.serializeUrl(scope.link(target, query));
  };

  it('keeps a link under the lens, once, and adds no scope query', async () => {
    const link = await setup('/p/blizzard/events?severity=critical');

    expect(link('/board')).toBe('/p/blizzard/board');
    expect(link(['/board', 'chunk', 'chk_1'], { tab: 'general' })).toBe('/p/blizzard/board/chunk/chk_1?tab=general');
    expect(link('/board?layout=list&chunk=c')).toBe('/p/blizzard/board?layout=list&chunk=c');
    expect(link('/board/chunk/c#top')).toBe('/p/blizzard/board/chunk/c#top');
    expect(link('/p/other/board')).toBe('/p/other/board');
    expect(link(['/p', 'other', 'board'])).toBe('/p/other/board');
  });

  it('leaves public and relative links alone, and every link while the lens is on All', async () => {
    const lensed = await setup('/p/blizzard/events');

    expect(lensed('/login')).toBe('/login');
    expect(lensed(['/invite', 'tok'])).toBe('/invite/tok');
    expect(lensed(['board'])).toBe('/board');
    expect(TestBed.inject(AppScope).path(['chk_1'])).toEqual(['chk_1']);

    await TestBed.inject(Router).navigateByUrl('/events');
    expect(lensed('/board?layout=list')).toBe('/board?layout=list');
  });
});

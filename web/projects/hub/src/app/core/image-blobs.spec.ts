import { Component, provideZonelessChangeDetection, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { vi } from 'vitest';

import { objectUrls } from './image-blobs';

const A = new Blob(['a'], { type: 'image/png' });
const B = new Blob(['b'], { type: 'image/png' });

@Component({ selector: 'app-urls-host', template: '' })
class UrlsHost {
  readonly blobs = signal<readonly (readonly [string, Blob | undefined])[]>([['a', A]]);
  readonly urls = objectUrls(() => this.blobs());
}

describe('objectUrls', () => {
  afterEach(() => vi.restoreAllMocks());

  it('keeps the URL of a Blob that stays while another arrives, and revokes each once it leaves', async () => {
    let n = 0;
    vi.spyOn(URL, 'createObjectURL').mockImplementation(() => `blob:${++n}`);
    const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => undefined);
    TestBed.configureTestingModule({ providers: [provideZonelessChangeDetection()] });
    const fixture = TestBed.createComponent(UrlsHost);
    const host = fixture.componentInstance;
    await fixture.whenStable();
    host.blobs.set([['a', A], ['b', B], ['c', undefined]]);
    await fixture.whenStable();
    expect(host.urls()).toEqual({ a: 'blob:1', b: 'blob:2' });
    expect(revoke).not.toHaveBeenCalled();
    host.blobs.set([['b', B]]);
    await fixture.whenStable();
    expect(host.urls()).toEqual({ b: 'blob:2' });
    expect(revoke.mock.calls).toEqual([['blob:1']]);
    fixture.destroy();
    expect(revoke.mock.calls).toEqual([['blob:1'], ['blob:2']]);
  });
});

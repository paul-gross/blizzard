import { DestroyRef, effect, inject, signal, type Signal } from '@angular/core';

/** The image a hub route answered with, or a throw of `refusal` for an empty or non-image answer. */
export function imageBlob(data: unknown, refusal: string): Blob {
  if (!(data instanceof Blob) || data.size === 0 || !data.type.startsWith('image/')) throw new Error(refusal);
  return data;
}

/** Publishes an object URL for each Blob, by key. A Blob keeps its URL while others come and go; the URL is revoked
 * when its key's Blob changes or leaves, or the owner is destroyed. Call in an injection context. */
export function objectUrls(blobs: () => readonly (readonly [string, Blob | undefined])[]): Signal<Readonly<Record<string, string | undefined>>> {
  const urls = signal<Readonly<Record<string, string | undefined>>>({});
  let held = new Map<string, { readonly blob: Blob; readonly url: string }>();
  effect(() => {
    const next = new Map<string, { readonly blob: Blob; readonly url: string }>();
    for (const [key, blob] of blobs()) {
      if (!blob || next.has(key)) continue;
      const kept = held.get(key);
      next.set(key, kept?.blob === blob ? kept : { blob, url: URL.createObjectURL(blob) });
    }
    const gone = [...held].filter(([key, entry]) => next.get(key) !== entry);
    if (gone.length === 0 && next.size === held.size) return;
    held = next;
    urls.set(Object.fromEntries([...next].map(([key, { url }]) => [key, url])));
    for (const [, { url }] of gone) URL.revokeObjectURL(url);
  });
  inject(DestroyRef).onDestroy(() => held.forEach(({ url }) => URL.revokeObjectURL(url)));
  return urls.asReadonly();
}

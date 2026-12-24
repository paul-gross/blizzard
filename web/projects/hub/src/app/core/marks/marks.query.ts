import { inject, type Signal } from '@angular/core';
import { injectQuery } from '@tanstack/angular-query-experimental';
import { injectQueries } from '@tanstack/angular-query-experimental/inject-queries-experimental';

import {
  getMarkIconApiMarksIconsDigestGet,
  type GraphMarksView,
  listGraphMarksApiMarksGraphsGet,
  LIVE_COVERED_POLL_BACKSTOP_MS,
} from 'fleet/shell';
import { TenantContext } from '../auth/tenant-context';
import { imageBlob, objectUrls } from '../image-blobs';
import { hubGraphMarksKey, hubMarkIconKey } from '../query-keys';
import { fromGraphMarksView } from './mark.translate';

/**
 * Hub `GET /api/marks/graphs` — every marked graph and node, by id. A mint freezes its marks and no live event names
 * one, so the poll alone brings a new mint's.
 */
export function injectGraphMarksQuery() {
  return injectQuery(() => ({
    queryKey: hubGraphMarksKey,
    queryFn: async (): Promise<GraphMarksView> => {
      const { data, error } = await listGraphMarksApiMarksGraphsGet({ throwOnError: false });
      if (error) throw error;
      return data!;
    },
    refetchInterval: LIVE_COVERED_POLL_BACKSTOP_MS,
    select: fromGraphMarksView,
  }));
}

async function readMarkIcon(digest: string): Promise<Blob> {
  const { data, error } = await getMarkIconApiMarksIconsDigestGet({ path: { digest }, parseAs: 'blob', throwOnError: false });
  if (error) throw error;
  return imageBlob(data, 'Invalid mark image');
}

/** Each image's object URL by digest, absent until it is read. An image never changes under its digest, so each is
 * read once. */
export function injectMarkIconUrls(digests: () => readonly string[]): Signal<Readonly<Record<string, string | undefined>>> {
  const tenant = inject(TenantContext);
  const queries = injectQueries(() => ({
    queries: digests().map((digest) => ({
      queryKey: hubMarkIconKey(tenant.current(), digest),
      queryFn: () => readMarkIcon(digest),
      staleTime: Infinity,
    })),
  }));
  return objectUrls(() => digests().map((digest, i) => [digest, queries()[i]?.data()] as const));
}

import { openLookup } from 'fleet/core';
import type { KitTabOption } from 'fleet/kit/tabs';
import type { ConfigRecordKind, ConfigRecordRef } from '../core/config-history/config-history.domain';

import { recordCard, type RecordCardCatalogues, type RecordCardVm } from './cards/record-cards.model';
import type { ConfigLinksVm, ConfigLinkVm, ConfigRecordVm } from './config-record-panel';

/** The route each record kind's surface lives at — the fleet's records under Setup, the
 * gardening records under gardening. A kind the board has no surface for — a link kind, or one
 * the client does not know — reads `null`. */
const SURFACE_SEGMENT = openLookup<ConfigRecordKind, readonly string[] | null>(
  {
    work_source: ['/setup', 'work-sources'],
    repository: ['/setup', 'repositories'],
    forge: ['/setup', 'forges'],
    credential: ['/setup', 'credentials'],
    secret: ['/setup', 'secrets'],
    project: ['/setup', 'projects'],
    scope: ['/gardening', 'scopes'],
    routine: ['/gardening', 'routines'],
    cadence: ['/gardening', 'cadences'],
    project_source_link: null,
    project_repository_link: null,
    urgency: ['/setup', 'urgencies'],
    urgency_order: null,
    tenant_settings: null,
  },
  () => null,
);

/** A record kind as text — the wire value with its underscores spaced. */
export function recordKindLabel(kind: string): string {
  return kind.replaceAll('_', ' ');
}

/** The router commands that open `key` of `kind`, or `null` for a kind the board has
 * no surface for. */
export function recordRoute(kind: string, key: string): readonly string[] | null {
  const surface = SURFACE_SEGMENT(kind);
  return surface === null ? null : [...surface, key];
}

/** A link to the record `ref` names, shown by its label — a repository's or work source's current slug — when it has one. */
export function recordLink(ref: ConfigRecordRef): ConfigLinkVm {
  return {
    kind: recordKindLabel(ref.kind),
    recordKind: ref.kind,
    key: ref.key,
    name: ref.label ?? ref.key,
    route: recordRoute(ref.kind, ref.key),
  };
}

/** A link to the credential `id`, shown by its slug, or none when the record names no credential. */
export function credentialLinks(id: string | null | undefined, slug: string | null | undefined): readonly ConfigLinkVm[] {
  return id ? [recordLink({ kind: 'credential', key: id, label: slug ?? null })] : [];
}

/** A nullable field as text — `—` when unset. */
export function factText(value: string | null | undefined): string {
  return value === null || value === undefined || value === '' ? '—' : value;
}

/** A link with the typed card it renders as. */
export interface ConfigLinkCardVm extends ConfigLinkVm {
  readonly card: RecordCardVm;
}

/** One linked-kind tab: its id, label, and the links (or empty copy) it lists. */
export interface ConfigLinkTabVm {
  readonly id: string;
  readonly label: string;
  readonly links: readonly ConfigLinkCardVm[];
  readonly emptyText: string;
}

/** A link as its typed card, resolved against the page's catalogues — name-only while unresolved. */
export function linkCard(link: ConfigLinkVm, catalogues: RecordCardCatalogues): ConfigLinkCardVm {
  return { ...link, card: recordCard(link.recordKind ?? '', link.key ?? '', link.name, link.route, catalogues, link.detail ?? null) };
}

/** `kind` as a plural noun when `count` is not one. */
export function kindNoun(kind: string, count: number): string {
  if (count === 1) return kind;
  return kind.endsWith('y') ? `${kind.slice(0, -1)}ies` : `${kind}s`;
}

/** A record's links as tabs — one per linked kind in first-seen order, or one holding the empty copy. */
export function linkTabs(group: ConfigLinksVm | null, catalogues: RecordCardCatalogues): readonly ConfigLinkTabVm[] {
  if (group === null) return [];
  if (group.links.length === 0) {
    return [{ id: 'linked', label: 'Linked records', links: [], emptyText: group.emptyText }];
  }
  const byKind = new Map<string, ConfigLinkCardVm[]>();
  for (const link of group.links) {
    const list = byKind.get(link.kind) ?? [];
    list.push(linkCard(link, catalogues));
    byKind.set(link.kind, list);
  }
  return [...byKind].map(([kind, links]) => ({
    id: `linked-${kind.replaceAll(' ', '-')}`,
    label: `Linked ${kindNoun(kind, links.length)}`,
    links,
    emptyText: group.emptyText,
  }));
}

/** A record's tabs: Overview, then a locked record's prose tabs, or else its linked-kind tabs and Revisions. */
export function recordTabs(
  record: ConfigRecordVm | null,
  links: readonly ConfigLinkTabVm[],
  testidPrefix: string,
): readonly KitTabOption[] {
  const tab = (value: string, label: string, count?: number): KitTabOption => ({
    value,
    label,
    ...(count === undefined ? {} : { count }),
    testid: `${testidPrefix}-tab-${value}`,
  });
  if (record?.locked) return [tab('overview', 'Overview'), ...record.locked.tabs.map((prose) => tab(prose.id, prose.label))];
  return [
    tab('overview', 'Overview'),
    ...links.map((link) => tab(link.id, link.label, link.links.length)),
    ...(record?.hasHistory ? [tab('revisions', 'Revisions')] : []),
  ];
}

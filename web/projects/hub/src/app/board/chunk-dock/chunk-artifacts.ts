import { ChangeDetectionStrategy, Component, computed, input } from '@angular/core';
import { RouterLink } from '@angular/router';

import { type ChunkArtifact, type ChunkArtifactStore, ChunkArtifactBody, sortArtifacts } from 'fleet/chunk-detail';
import { openWord } from 'fleet/core';
import { KitAsyncState, KitSectionHead } from 'fleet/kit';
import { AppLink } from 'fleet/shell';

/**
 * The chunk's artifact store (relinked #160) — every entry keyed
 * `{node}.{artifact-name}.{epoch}`, listed as rows. Owns the ordering and the
 * empty state; each row's own rendering (the head, and for a `git_commit` its
 * pinned reference) belongs to {@link ChunkArtifactBody} — the same single
 * owner the chunk detail page's Artifacts tab and the hub's mobile artifact
 * page compose too.
 *
 * Every row is a plain `routerLink` (no injected `Router`) that navigates to
 * the chunk detail page's Artifacts tab with that artifact pre-selected,
 * rendering {@link ChunkArtifactBody} in `summary` mode. An `asset`'s content
 * can run hundreds of lines, which used to bury every other artifact and every
 * dock section below it inline. `linkBase` defaults to the desktop board's own
 * route (`/board/chunk`) so this `fleet` library component needs no forwarding
 * through {@link ChunkDetailPanel} / {@link ChunkDetail} to reach it. The link
 * carries only its own `tab`/`artifact` pair: the chunk rides the destination
 * route's own path, and the one host still on this mode navigates from
 * `/board`, whose `?chunk=` selection means nothing on the page it opens.
 */
@Component({
  selector: 'app-chunk-detail-artifacts',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [ChunkArtifactBody, KitAsyncState, KitSectionHead, RouterLink, AppLink],
  templateUrl: './chunk-artifacts.html',
  styleUrl: './chunk-artifacts.css',
})
export class ChunkArtifacts {
  /** The chunk aggregate to render (its attached artifacts). */
  readonly detail = input.required<ChunkArtifactStore>();

  /** The chunk detail route's own path segments, before the chunk id — lets a
   * consumer outside the desktop board point this link elsewhere without
   * `fleet` hardcoding a hub route. */
  readonly linkBase = input<readonly string[]>(['/board', 'chunk']);

  /** Whether to render this component's own "Artifacts" section heading. `true`
   * (the default) is today's behavior, kept for the desktop board dock
   * (`chunk-detail-panel.ts`'s `.d-sec`), which has no panel chrome of its own
   * around this component and relies on the heading both visually and as its
   * `aria-labelledby` target. A consumer that already wraps this component in
   * a titled `<fleet-kit-panel label="artifacts">` sets this
   * `false` so the label doesn't render twice. */
  readonly heading = input(true);

  /** Query params each link carries beside its own — what the chunk page's back link returns to, from a host that is
   * not the board's default view. */
  readonly carry = input<Readonly<Record<string, string | null>>>({});

  /** The key of the artifact the host has open, drawn with the selected row's accent; `null` (the default) marks none. */
  readonly selectedKey = input<string | null>(null);

  protected readonly openWord = openWord;
  protected readonly chunkId = computed(() => this.detail().chunk_id);

  protected readonly linkParams = (key: string): Record<string, string | null> => ({
    ...this.carry(),
    tab: 'artifacts',
    artifact: key,
  });

  /** The artifact store, oldest attachment first — see {@link sortArtifacts}. */
  protected readonly artifacts = computed<readonly ChunkArtifact[]>(() => sortArtifacts(this.detail().artifacts ?? []));
}

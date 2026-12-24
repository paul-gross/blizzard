import { ChangeDetectionStrategy, Component, computed, input } from '@angular/core';

import type { ChunkDetail, ChunkLandedRepo, ChunkPr } from '../chunk-page/chunk-detail.model';
import { shortCommitHash } from '../../core/commit-hash';
import { FleetWhen } from '../../core/when-display/fleet-when';
import { KitRef } from '../../kit/kit-ref';
import { KitLink } from '../../kit/kit-link';

/** One repo's delivery: its PR (open or closed) and its landed commit, either of which may be absent. */
interface DeliveryRow {
  readonly repo: string;
  readonly openPr: ChunkPr | null;
  readonly closedPr: ChunkPr | null;
  readonly landed: ChunkLandedRepo | null;
  readonly sha: string | null;
}

@Component({
  selector: 'fleet-chunk-delivery',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [FleetWhen, KitRef, KitLink],
  templateUrl: './chunk-delivery.html',
  styleUrl: './chunk-delivery.css',
})
export class ChunkDelivery {
  /** `terminal`, where given, marks an ended chunk: it waits on no merge, so no wait reads. */
  readonly detail = input.required<Pick<ChunkDetail, 'open_prs' | 'closed_prs' | 'landed_count' | 'landed_repos' | 'landing_total' | 'pending' | 'awaiting_external_merge'> & { readonly terminal?: boolean }>();

  /** Whether the chunk is parked on its change's merge; a pending kind this build does not know is not. */
  protected readonly parkWait = computed(() => !this.detail().terminal && this.detail().pending?.kind === 'awaiting-merge');

  /** `Landed 2 of 3` once any repo the hub counts has landed, else `null`. */
  protected readonly landingCount = computed(() => {
    const { landed_count: landed, landing_total: total } = this.detail();
    return landed > 0 && total > 0 ? `Landed ${landed} of ${total}` : null;
  });

  /** One row per repo, in order of first appearance across open PRs, closed PRs, then landed repos. */
  protected readonly rows = computed<readonly DeliveryRow[]>(() => {
    const d = this.detail();
    const byRepo = new Map<string, { openPr: ChunkPr | null; closedPr: ChunkPr | null; landed: ChunkLandedRepo | null }>();
    const entry = (repo: string) => {
      let e = byRepo.get(repo);
      if (e === undefined) {
        e = { openPr: null, closedPr: null, landed: null };
        byRepo.set(repo, e);
      }
      return e;
    };
    for (const pr of d.open_prs ?? []) entry(pr.repo).openPr = pr;
    for (const pr of d.closed_prs ?? []) entry(pr.repo).closedPr = pr;
    for (const landed of d.landed_repos ?? []) entry(landed.repo).landed = landed;
    return [...byRepo].map(([repo, e]) => ({
      repo,
      ...e,
      sha: e.landed === null ? null : shortCommitHash(e.landed.commit_hash),
    }));
  });
}

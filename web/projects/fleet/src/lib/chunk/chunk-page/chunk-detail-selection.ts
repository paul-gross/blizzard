import { type Signal, computed, inject } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { ActivatedRoute, Router } from '@angular/router';

/** The chunk detail page's tabs. */
export type ChunkDetailTab = 'general' | 'node-history' | 'artifacts' | 'transcripts';

/**
 * The chunk detail page's selection, as the URL holds it — `tab` names the active tab; `artifact` the artifact
 * selected within the Artifacts tab; `segment`/`sidechain` the Transcripts
 * tab's own open segment and, within it, a standalone-opened sidechain
 * conversation — nested under a tool call or unlinked, either carries one.
 * The URL is the single source of truth: the page derives its
 * state from these params and every selection writes them back, never the
 * reverse, so a link is copyable, a reload keeps its place, back/forward walk
 * the selection, and any link to a selection is a plain `routerLink`.
 */
export interface ChunkDetailSelection {
  /** The active tab. An absent or unrecognized `tab` param resolves to
   * `'general'` — never a fourth, ungoverned state. */
  readonly tab: Signal<ChunkDetailTab>;

  /** The raw `artifact` param — the artifact key selected in the Artifacts
   * tab, or `null`. Unvalidated: a key naming nothing in the store is the
   * Artifacts tab's own dead-link state to resolve. */
  readonly artifactKey: Signal<string | null>;

  /** The raw `step` param — the node-step key ({@link nodeStepKey}) selected in the
   * Node history tab, or `null`. Unvalidated, the same stance as `artifactKey`; not
   * cleared by {@link select}, {@link selectArtifact}, or the transcript selectors, so
   * switching tabs and back never silently discards it. */
  readonly stepKey: Signal<string | null>;

  /** The raw `segment` param — the transcript segment id opened in the
   * Transcripts tab, or `null`. Unvalidated, the same stance as `artifactKey`. */
  readonly transcriptSegment: Signal<string | null>;

  /** The raw `sidechain` param — an encoded `SidechainPath` (`fleet`'s
   * `transcript-sidechain-path.ts`) naming the sidechain, nested under a tool
   * call or unlinked, opened standalone within the open segment,
   * or `null`. */
  readonly transcriptSidechain: Signal<string | null>;

  /** Merge a tab into the URL — a client-side navigation (no reload) that pushes a
   * history entry, leaving every other tab's own param untouched. */
  select(tab: ChunkDetailTab): void;

  /** Pick an artifact in the Artifacts tab (or clear the pick with `null`) — switches
   * to that tab and writes its key back to the URL. */
  selectArtifact(key: string | null): void;

  /** Open a transcript segment (or close one with `null`) — clears any
   * standalone-opened sidechain, since it belongs to the previously open
   * segment. */
  selectTranscriptSegment(segmentId: string | null): void;

  /** Open (or close, with `null`) a sidechain standalone within the
   * currently open segment, addressed by its encoded `SidechainPath`. */
  selectTranscriptSidechain(path: string | null): void;

  /** Select a node-step (or close one with `null`) in the Node history tab. */
  selectStep(stepKey: string | null): void;
}

const TABS: readonly ChunkDetailTab[] = ['general', 'node-history', 'artifacts', 'transcripts'];

/**
 * The query params naming a pick inside one chunk — an artifact, a node-step, a transcript segment and a sidechain
 * within it. Each names something in that chunk only, so a different chunk drops them all. `tab` is a view choice, not
 * a pick, and is not one of them.
 */
export const CHUNK_PICK_PARAMS = {
  artifact: 'artifact',
  step: 'step',
  segment: 'segment',
  sidechain: 'sidechain',
} as const;

const { artifact: ARTIFACT, step: STEP, segment: SEGMENT, sidechain: SIDECHAIN } = CHUNK_PICK_PARAMS;

/** Bind {@link ChunkDetailSelection} to the current route. Call from an
 * injection context (a component field initializer or constructor). */
export function injectChunkDetailSelection(): ChunkDetailSelection {
  const route = inject(ActivatedRoute);
  const router = inject(Router);
  // Seeded from the current snapshot so the first render already reflects a
  // deep-linked URL rather than one frame of the default tab.
  const params = toSignal(route.queryParamMap, { initialValue: route.snapshot.queryParamMap });

  return {
    tab: computed(() => {
      const raw = params().get('tab');
      return (TABS as readonly string[]).includes(raw ?? '') ? (raw as ChunkDetailTab) : 'general';
    }),
    artifactKey: computed(() => params().get(ARTIFACT)),
    stepKey: computed(() => params().get(STEP)),
    transcriptSegment: computed(() => params().get(SEGMENT)),
    transcriptSidechain: computed(() => params().get(SIDECHAIN)),
    select(tab: ChunkDetailTab): void {
      void router.navigate([], {
        relativeTo: route,
        queryParams: { tab },
        queryParamsHandling: 'merge',
      });
    },
    selectArtifact(key: string | null): void {
      void router.navigate([], {
        relativeTo: route,
        queryParams: { tab: 'artifacts', [ARTIFACT]: key },
        queryParamsHandling: 'merge',
      });
    },
    selectTranscriptSegment(segmentId: string | null): void {
      void router.navigate([], {
        relativeTo: route,
        queryParams: { tab: 'transcripts', [SEGMENT]: segmentId, [SIDECHAIN]: null },
        queryParamsHandling: 'merge',
      });
    },
    selectTranscriptSidechain(path: string | null): void {
      void router.navigate([], {
        relativeTo: route,
        queryParams: { [SIDECHAIN]: path },
        queryParamsHandling: 'merge',
      });
    },
    selectStep(stepKey: string | null): void {
      void router.navigate([], {
        relativeTo: route,
        queryParams: { tab: 'node-history', [STEP]: stepKey },
        queryParamsHandling: 'merge',
      });
    },
  };
}

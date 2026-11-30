import { type DestroyRef, type EffectRef, type EnvironmentInjector, type Signal, computed, effect, signal, untracked } from '@angular/core';
import { type Query, QueryClient } from '@tanstack/angular-query-experimental';
import type { Subscription } from 'rxjs';

import { type SseHandle, type SseStatus, SseService } from './sse.service';

/**
 * How long {@link LiveInvalidationSpine.dispatch} accumulates invalidation keys before
 * flushing them as one pass. The first frame starts a fixed one-second window;
 * later frames join that pass without postponing it, so even a steady stream
 * invalidates each key at most once per second.
 */
export const INVALIDATION_COALESCE_WINDOW_MS = 1000;

/** {@link LiveInvalidationSpine}'s construction parameters: the stream to open, the
 * event kinds it carries, and the registry mapping each kind to the query keys it
 * stales — a lookup (`openLookup`) that stales nothing for a kind it does not list.
 * `onFrame`/`onAuthFailed` are invoked on every frame or auth failure, uninterpreted. */
export interface LiveInvalidationSpineOptions<TPayload extends object, TType> {
  sse: SseService;
  queryClient: QueryClient;
  injector: EnvironmentInjector;
  destroyRef: DestroyRef;
  /** The stream's URL, or a function read each time the stream opens — so a {@link LiveInvalidationSpine.restart}
   * can reopen it on another URL. */
  streamUrl: string | (() => string);
  eventTypes: readonly string[];
  /** Optional boundary mapping, applied once before either consumer sees a frame. */
  mapFrame?: (type: string, data: unknown) => { type: TType; data: TPayload } | null;
  registry: (type: TType) => (data: TPayload) => readonly (readonly unknown[])[];
  coalesceWindowMs: number;
  /** Which queries a reconnect invalidates; every query where absent. */
  invalidatesOnReopen?: (query: Query) => boolean;
  onFrame?: (type: TType, data: TPayload) => void;
  onAuthFailed?: () => void;
}

/**
 * Kind-agnostic, registry-driven live invalidation: one SSE subscription,
 * dispatched through the caller's registry into a coalesced `invalidateQueries`
 * pass, plus reconnect-then-re-GET gap recovery over every query the caller's `invalidatesOnReopen` admits.
 */
export class LiveInvalidationSpine<TPayload extends object, TType> {
  /** The open stream, held in a signal so {@link status} and {@link authFailed} follow it across a
   * {@link restart}. */
  private readonly current = signal<SseHandle<TPayload> | null>(null);
  private sub: Subscription | null = null;
  private reopenRef: EffectRef | null = null;
  private authRef: EffectRef | null = null;
  /** Guards {@link DestroyRef.onDestroy} registration to exactly once per instance —
   * {@link open} runs on every {@link start}/{@link restart}, but the teardown it
   * registers must not stack: a second registration would run the same close
   * twice on the eventual real destroy, once each against whatever handle/effects
   * happen to be current then. */
  private destroyRegistered = false;
  /** Keys queued by {@link dispatch} since the last flush, keyed by their serialized
   * form so a repeated key collapses to one entry regardless of how many frames named
   * it. */
  private readonly pendingInvalidations = new Map<string, readonly unknown[]>();
  private flushTimer: ReturnType<typeof setTimeout> | null = null;

  constructor(private readonly opts: LiveInvalidationSpineOptions<TPayload, TType>) {}

  private readonly statusSignal: Signal<SseStatus> = computed(() => this.current()?.status() ?? 'idle');
  private readonly authFailedSignal: Signal<boolean> = computed(() => this.current()?.authFailed() ?? false);

  /** Connection lifecycle for a header status dot, or `idle` before {@link start}. One signal for the spine's whole
   * life: after a {@link restart} it reads the fresh stream. */
  get status(): Signal<SseStatus> {
    return this.statusSignal;
  }

  /** `true` once the stream closed on a `401` — a session that expired mid-stream.
   * `false` before {@link start} and for the whole life of a stream that never sees one. One signal for the spine's
   * whole life, like {@link status}. */
  get authFailed(): Signal<boolean> {
    return this.authFailedSignal;
  }

  /**
   * Open the live stream and wire it to the query cache. Idempotent — a second call
   * is a no-op. Auto-closes on the caller's {@link DestroyRef} (the app teardown).
   */
  start(): void {
    if (untracked(this.current)) return;
    this.open();
  }

  /**
   * Tear down the current stream and open a fresh one. Not needed for transport
   * reconnects, which the stream handle retries itself. Leaves
   * exactly one subscription, effect pair, and destroy teardown live afterward, same
   * as a single {@link start} would — {@link open} registers the teardown once, ever,
   * regardless of how many times {@link start}/{@link restart} run it.
   */
  restart(): void {
    this.teardown();
    this.open();
  }

  private open(): void {
    const { sse, queryClient, injector, destroyRef, streamUrl, eventTypes, invalidatesOnReopen, onFrame, onAuthFailed } = this.opts;
    const url = typeof streamUrl === 'string' ? streamUrl : streamUrl();
    const handle = sse.connect<TPayload>(url, { events: [...eventTypes] });
    this.current.set(handle);

    this.sub = handle.events.subscribe(({ type, data }) => {
      const frame = this.opts.mapFrame ? this.opts.mapFrame(type, data) : { type: type as TType, data };
      if (frame === null) return;
      onFrame?.(frame.type, frame.data);
      this.dispatch(frame.type, frame.data);
    });

    // Reconnect-then-re-GET: a fresh reconnect re-reads every query the caller admits to
    // close any gap. `untracked` around the `effect()` call itself (not its body): `open()` may
    // be invoked from within another reactive context, and `effect()` asserts it is
    // not called from one (NG0602) — `untracked` clears the active consumer for the
    // duration of this call, so `start()`/`restart()` stay safe regardless of their
    // caller's context.
    let lastReopens = handle.reopens();
    this.reopenRef = untracked(() =>
      effect(
        () => {
          const reopens = handle.reopens();
          if (reopens > lastReopens) {
            lastReopens = reopens;
            void queryClient.invalidateQueries(invalidatesOnReopen && { predicate: invalidatesOnReopen });
          }
        },
        { injector },
      ),
    );

    // A stream 401 is terminal — `SseService` schedules no reconnect past one —
    // so this is the only place that ever observes it. Only a caller that names
    // `onAuthFailed` wants this watched at all; `authFailed` exposes it either way.
    this.authRef = onAuthFailed
      ? untracked(() =>
          effect(
            () => {
              if (handle.authFailed()) onAuthFailed();
            },
            { injector },
          ),
        )
      : null;

    if (!this.destroyRegistered) {
      this.destroyRegistered = true;
      destroyRef.onDestroy(() => this.teardown());
    }
  }

  /** Close the current stream and release its subscription/effects/pending flush —
   * shared by the real destroy teardown and {@link restart}'s manual one, so neither
   * can drift out of sync with what {@link open} actually wires up. */
  private teardown(): void {
    this.sub?.unsubscribe();
    this.reopenRef?.destroy();
    this.authRef?.destroy();
    untracked(this.current)?.close();
    if (this.flushTimer !== null) {
      clearTimeout(this.flushTimer);
      this.flushTimer = null;
    }
    this.current.set(null);
    this.sub = null;
    this.reopenRef = null;
    this.authRef = null;
  }

  /** Queue this frame's keys for the next flush rather than invalidating them
   * immediately — a burst of frames whose key sets overlap collapses to one
   * invalidation pass per distinct key within {@link LiveInvalidationSpineOptions.coalesceWindowMs}.
   * Reconnect-driven invalidation (the `reopens()` watcher in {@link start})
   * bypasses this entirely and stays synchronous. */
  private dispatch(type: TType, data: TPayload): void {
    const keys = this.opts.registry(type)(data);
    for (const queryKey of keys) {
      this.pendingInvalidations.set(JSON.stringify(queryKey), queryKey);
    }
    if (keys.length > 0 && this.flushTimer === null) {
      this.flushTimer = setTimeout(() => this.flushInvalidations(), this.opts.coalesceWindowMs);
    }
  }

  /** Invalidate every key accumulated since the last flush, once each. */
  private flushInvalidations(): void {
    this.flushTimer = null;
    const keys = [...this.pendingInvalidations.values()];
    this.pendingInvalidations.clear();
    for (const queryKey of keys) {
      const client = this.opts.queryClient;
      // A read already in flight may have taken its snapshot before this frame's
      // write committed. Let it finish, then read again rather than aborting it or
      // accepting that older snapshot as the result of this invalidation.
      const fetching = client.isFetching({ queryKey }) > 0;
      const refresh = client.invalidateQueries({ queryKey }, { cancelRefetch: false });
      if (fetching) void refresh.then(() => client.invalidateQueries({ queryKey }, { cancelRefetch: false }));
    }
  }
}

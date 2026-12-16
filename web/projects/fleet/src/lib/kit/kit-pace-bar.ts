import { ChangeDetectionStrategy, Component, computed, input } from '@angular/core';

import { DENSE_AFTER } from './kit-slot-bar';

/** How many blocks the `blocks` variant draws by default — one per tenth of the window. */
export const PACE_BLOCKS = 10;

/** How a pace bar draws its window: `bars` as a stacked pair of continuous bars, `blocks` as one compact line of blocks. */
export type PaceBarVariant = 'bars' | 'blocks';

/** One block of the `blocks` variant: filled to the window's usage, and marked where its clock stands. */
interface PaceBlock {
  readonly on: boolean;
  /** The clock sits on this block's left edge — or, on the last block, `clockAfter` its right. */
  readonly clockBefore: boolean;
  readonly clockAfter: boolean;
  /** This block opens a new group — the wider gap before it marks the line's divisions. */
  readonly groupStart: boolean;
}

/** Clamps a percentage input to `[0, 100]` — the defensive posture every kit primitive
 * takes on an input it does not itself validate (`KitSlotBar`'s `cells()` is the same
 * shape): a caller's derivation bug shows up as a pinned bar, never an overflowing one. */
function clampPct(pct: number): number {
  return Math.min(100, Math.max(0, pct));
}

/** A percentage as a whole number of `count` blocks. */
function toBlocks(clampedPct: number, count: number): number {
  return Math.round(clampedPct / (100 / count));
}

/**
 * The runner registry's rate-limit pacing gauge — a stacked pair of
 * continuous bars for one external-subscription window (`"5h"`/`"7d"`): the top bar is
 * the harness account's reported **utilization**, the bottom bar is how far the window
 * has **elapsed** toward its own reset. Both are percentages in `[0, 100]`, clamped here
 * rather than trusted pre-clamped from the caller.
 *
 * The reading: **top bar ahead of bottom bar = on pace to exhaust this window before it
 * resets.** Top behind bottom is the comfortable case — usage is lagging the window's
 * own clock. The utilization also reads as a whole-percent figure closing the row.
 *
 * The `blocks` variant is the compact form of the same reading: `count` blocks filled to
 * the utilization, a notch where the window's clock stands, the whole line red once usage runs ahead of
 * that clock, and the figures as its tooltip.
 *
 * A window whose limit applies but has not started ({@link notStarted}) has nothing spent and no clock running: either
 * variant draws its label beside the words "not started" in place of its gauge.
 */
@Component({
  selector: 'fleet-kit-pace-bar',
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './kit-pace-bar.html',
  styleUrl: './kit-pace-bar.css',
  host: { '[class.blocks]': 'blocks()', '[class.ahead]': 'blocks() && ahead()' },
})
export class KitPaceBar {
  /** The window's harness-native label — `"5h"` or `"7d"` for Claude Code. */
  readonly label = input.required<string>();

  /** The harness account's reported utilization for this window, `0-100`. Clamped
   * internally — never trusted pre-clamped from the caller. */
  readonly utilizationPct = input.required<number>();

  /** How far this window has elapsed toward its own reset, `0-100` (same unit as
   * {@link utilizationPct}, chosen so the pair never silently disagrees on scale).
   * Clamped internally for the same reason. */
  readonly elapsedPct = input.required<number>();

  /** How the window is drawn — see {@link PaceBarVariant}. */
  readonly variant = input<PaceBarVariant>('bars');

  /** How many blocks the `blocks` variant draws; past {@link DENSE_AFTER} they pack to a 1px gap. */
  readonly count = input(PACE_BLOCKS);

  /** Blocks per group — a wider gap opens before each group after the first, so the line reads in
   * divisions (40 blocks in groups of 10 mark its quarters); `0` draws one even run. */
  readonly groupEvery = input(0);

  /** The window's limit applies but has not started — drawn as "not started", its figures unread. */
  readonly notStarted = input(false);

  /** What the `blocks` variant's accessible name leads with, ahead of the window's reading — the subscription it belongs to. */
  readonly subject = input<string | null>(null);

  protected readonly clampedUtilization = computed(() => clampPct(this.utilizationPct()));
  protected readonly clampedElapsed = computed(() => clampPct(this.elapsedPct()));
  protected readonly utilizationLabel = computed(() => `${Math.round(this.clampedUtilization())}%`);

  protected readonly blocks = computed(() => this.variant() === 'blocks');
  protected readonly denseAfter = DENSE_AFTER;

  /** Usage is past the window's clock — on pace to exhaust the window before it resets. */
  protected readonly ahead = computed(() => !this.notStarted() && this.clampedUtilization() > this.clampedElapsed());

  /** The `blocks` variant's tooltip: "5h · 62% used · 70% of window", or "5h · not started". */
  protected readonly hint = computed(() =>
    this.notStarted()
      ? `${this.label()} · not started`
      : `${this.label()} · ${Math.round(this.clampedUtilization())}% used · ${Math.round(this.clampedElapsed())}% of window`,
  );

  protected readonly ariaLabel = computed(() => (this.subject() === null ? this.hint() : `${this.subject()} ${this.hint()}`));

  protected readonly cells = computed<readonly PaceBlock[]>(() => {
    const count = Math.max(1, Math.round(this.count()));
    const used = toBlocks(this.clampedUtilization(), count);
    const clock = toBlocks(this.clampedElapsed(), count);
    const group = Math.max(0, Math.round(this.groupEvery()));
    return Array.from({ length: count }, (_unused, i) => ({
      groupStart: group > 0 && i > 0 && i % group === 0,
      on: i < used,
      clockBefore: i === clock,
      clockAfter: i === count - 1 && clock === count,
    }));
  });
}

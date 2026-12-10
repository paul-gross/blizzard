import { ChangeDetectionStrategy, Component, input } from '@angular/core';

/** The glyphs the kit draws: `pause`, bars in a square — a machine that stopped itself; `stop`,
 * a barred octagon — a stop someone else imposed; and the severities — `info`, a dotted circle;
 * `warning`, a marked triangle; `critical`, a marked octagon; `unknown`, a question in a circle. */
export type KitGlyphName = 'pause' | 'stop' | 'info' | 'warning' | 'critical' | 'unknown';

/**
 * A small inline-SVG glyph for a row too dense for a word or a badge. It strokes in
 * `currentColor`, so the consumer colours it, and sizes to `--kit-glyph-size` (12px by default).
 * `--kit-glyph-stroke` sets its stroke width in the 12-unit `viewBox` (1.5 by default), so a
 * larger glyph can keep a fine line.
 * `label` is its tooltip and accessible name — a glyph never stands without one.
 *
 * Presentational, input-only.
 */
@Component({
  selector: 'fleet-kit-glyph',
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './kit-glyph.html',
  styleUrl: './kit-glyph.css',
  host: { '[attr.data-glyph]': 'glyph()', '[attr.title]': 'label()' },
})
export class KitGlyph {
  readonly glyph = input.required<KitGlyphName>();

  /** The tooltip and accessible name. */
  readonly label = input.required<string>();
}

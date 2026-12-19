import { ChangeDetectionStrategy, Component } from '@angular/core';

/**
 * A column of panels, or of any blocks, `--stack-gap` apart, each at its natural height with no per-child rule.
 *
 * The one track is `minmax(0, 1fr)` rather than a bare grid's `auto`, which would grow to its widest child and widen a
 * phone page with it.
 */
@Component({
  selector: 'fleet-kit-panel-stack',
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './kit-panel-stack.html',
  styleUrl: './kit-panel-stack.css',
})
export class KitPanelStack {}

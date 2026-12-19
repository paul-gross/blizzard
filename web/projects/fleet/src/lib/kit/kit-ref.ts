import { ChangeDetectionStrategy, Component } from '@angular/core';

/**
 * The look of a chunk, run, finding, commit, or branch identifier, in the one ref colour whether or not it links.
 *
 * An attribute component on the caller's own element, as {@link KitTab} is: a `<span>`, or an `<a>` the caller routes.
 * Only an anchor underlines on hover and draws the focus ring. The caller's class carries layout and type size,
 * never a colour.
 */
@Component({
  selector: '[fleetKitRef]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './kit-ref.html',
  styleUrl: './kit-ref.css',
})
export class KitRef {}

import { ChangeDetectionStrategy, Component } from '@angular/core';

/**
 * The look of a named link that is not a ref — a routine, a runner, a pull request. A link whose text is a chunk,
 * run, finding, commit, or branch identifier is a {@link KitRef} instead.
 *
 * An attribute component on the caller's own `<a>`, which the caller routes. The caller's class carries layout and
 * type size, never a colour.
 */
@Component({
  selector: 'a[fleetKitLink]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './kit-link.html',
  styleUrl: './kit-link.css',
})
export class KitLink {}

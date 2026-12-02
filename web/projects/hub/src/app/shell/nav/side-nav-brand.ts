import { ChangeDetectionStrategy, Component, input } from '@angular/core';

/**
 * The sidebar's brand block — the mark, and the word beside it while expanded — sized to sit level with the header
 * bar. Rendered by `SideNav` and by `App`'s boot sidebar, so the loading chrome matches the live sidebar.
 */
@Component({
  selector: 'app-side-nav-brand',
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './side-nav-brand.html',
  styleUrl: './side-nav-brand.css',
})
export class SideNavBrand {
  readonly collapsed = input(false);
}

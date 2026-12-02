import { ChangeDetectionStrategy, Component, input } from '@angular/core';

/**
 * The shared app-root shell — the top-level ordering both the hub and the
 * runner app roots render their chrome through, rather than each hand-rolling
 * its own `.layout`/`.shell` flex column. Four projection slots stack in a
 * fixed DOM order: `[shell-header]` (the app header or the mobile titlebar),
 * `[shell-nav]` (a desktop tab strip), the default slot (the routed content,
 * typically a `<router-outlet>`), and `[shell-tab-bar]` (the mobile bottom
 * bar). Because both apps compose the same component for this,
 * header-above-nav-above-content is enforced by construction — neither app can
 * drift into nav-above-header, as it would if a header lived *inside* the
 * routed layout, below the `<router-outlet>` anchor.
 *
 * With {@link sidebar} on, a fifth slot, `[shell-sidebar]`, runs the full
 * height on the left and the four slots stack in a column beside it; off, the
 * column wrapper is `display: contents`, so the four slots lay out exactly as
 * the shell's own column.
 *
 * Presentational only: it owns just the DOM order and the
 * flex/height/overflow chrome a full-height, non-scrolling app shell needs.
 * Content projected into any slot keeps the *declaring* component's own style
 * scope (Angular view encapsulation), not this one's — so each app still
 * declares its own `router-outlet { display: none }` rule (the anchor
 * element the router inserts routed components after, with no visual size of
 * its own) rather than this component trying to own a selector it cannot see
 * past the projection boundary.
 */
@Component({
  selector: 'fleet-app-shell',
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './app-shell.html',
  styleUrl: './app-shell.css',
})
export class AppShell {
  /** Lays a full-height `[shell-sidebar]` slot left of the header-and-content column. Off by default. */
  readonly sidebar = input(false);
}

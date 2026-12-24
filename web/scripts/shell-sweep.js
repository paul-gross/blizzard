// @ts-check
/*
 * The shell sweep (issue #171) — the tooled half of
 * `blizzard-context:/verification/blizzard.md`'s `web:shell-sweep` method.
 *
 * A real, headless-Chromium proof of layout claims jsdom (this repo's default
 * unit-test environment) cannot make good on: it parses `@container` rules
 * but never evaluates them, and it never actually lays out or clamps text.
 * These specs run instead under `@angular/build:unit-test`'s real-browser
 * mode (`--browsers=ChromiumHeadless`, backed by `@vitest/browser-playwright`),
 * where layout, `@container` collapse, line-clamping, and hit-testing are all
 * genuine.
 *
 * Named `*.shell-sweep.spec.ts` and excluded from each project's default
 * `ng test` run (`angular.json`'s per-project `test.exclude`) because they
 * need that real browser rather than jsdom — this script is the one
 * documented way to run them, and CI runs it as the `upper-tiers / shell sweep
 * (web:shell-sweep)` job through the `web-shell-sweep` mise task:
 *
 *   npm run shell-sweep       (from web/)
 *   mise run web-shell-sweep  (from the repo root)
 *
 * The specs:
 *   - projects/hub/src/app/shell/app-boot.shell-sweep.spec.ts — the hub's boot
 *     chrome before identity settles: on a phone the loading bottom bar sits where
 *     the live tab bar lands, and on desktop the boot sidebar and bar open at the
 *     live shell's widths, expanded and collapsed, so the shell never jumps.
 *   - projects/hub/src/app/shell/nav/app-nav-menu.shell-sweep.spec.ts — the hub
 *     header bar (BoardHeader's `bar` variant + AppNavMenu) beside a sidebar-wide
 *     spacer, swept over the content column's width: it sheds its tiers in order
 *     and never lets the profile menu drift off-viewport as the window narrows.
 *   - projects/hub/src/app/shell/nav/side-nav.shell-sweep.spec.ts — the desktop
 *     sidebar: its expanded and collapsed widths, its brand block level with the
 *     header bar, the collapsed rail's label flyout on screen beside a focused
 *     item, a switcher's panel opening beside the rail rather than over it, and
 *     a long tenant and a long project name truncating inside their switchers,
 *     and the active item drawn in the selection role.
 *   - projects/hub/src/app/shell/nav/mobile-titlebar.shell-sweep.spec.ts — the
 *     mobile titlebar under a project lens: a long project name stays inside the
 *     bar with a visible share of it, the live dot and the menu on screen and
 *     hit-testable at every phone width.
 *   - projects/hub/src/app/board/chunk/chunk-page-layout.shell-sweep.spec.ts —
 *     the chunk detail page's General tab (`ChunkGeneralTab`, blizzard#203):
 *     work item, issues and node history genuinely stack at phone widths, and
 *     node history genuinely sits beside a shared work-item/issues column at
 *     1024px — the `@media (min-width: 720px)` grid split jsdom cannot
 *     evaluate — plus the same page's takeover panel (blizzard#251) and its
 *     Transcripts tab (blizzard#248), the latter both standalone and through
 *     its real ChunkPage → container → tab chain. With design tokens loaded, the
     sections of one General-tab column sit exactly one 12px stack gap apart,
     seen through any `display: contents` wrapper.
 *   - projects/hub/src/app/board/chunk/chunk-artifacts-tab-layout.shell-sweep.spec.ts —
 *     the Artifacts tab's real `ChunkPage` → `ChunkArtifactsPanel` chain, mounted
 *     with the hub's daemon: a 40-artifact nav list genuinely
 *     scrolls inside a bounded box rather than clipping with no scroll
 *     container — the flex chain jsdom cannot resolve.
 *   - projects/hub/src/app/board/glance/glance-view.shell-sweep.spec.ts — the
 *     mobile glance board's spend-then-list ordering, each card's work-ref/short-id
 *     head line, two-line title clamp and one-line meta, and no-overflow layout at
 *     390px and 320px.
 *   - projects/runner/src/app/shell/nav/app-header.shell-sweep.spec.ts — the
 *     runner app root's own desktop header (`AppHeader`, moved out of
 *     `LocalPanelLayout` by issue #325), swept over width × signed-in
 *     username length — the axis issue #163's actual defect lived on: same
 *     profile-menu-drift proof.
 *   - projects/runner/src/app/board/app-panel-mobile.shell-sweep.spec.ts —
 *     the runner's mobile board (`LocalPanelMobile` → its chunk cards): the
 *     three lanes stack, a five-work-item card's per-line
 *     `-webkit-line-clamp: 2` lines genuinely stack (distinct
 *     `getBoundingClientRect().top`s), and no card overflows, at 390px and
 *     320px beneath the persistent mobile bottom tab bar. With a chunk open, the back
 *     row is a bare full-width target and keyboard focus draws its inset ring. A
 *     rail taller than the screen leaves the lanes whole above it.
 *   - projects/runner/src/app/board/app-panel-layout.shell-sweep.spec.ts — the
 *     runner's desktop board (`LocalPanelLayout`): the lanes and the right rail
 *     sit side by side, the rail's panels stack, and nothing overflows at 1280px
 *     and 1024px, with the chunk dock open or closed.
 *   - projects/runner/src/app/board/rail/hub-panel.shell-sweep.spec.ts — the hub
 *     link, issue rows and fleet strip keep their 6px gap at phone and desktop widths.
 *   - projects/runner/src/app/shell/unread-notices.shell-sweep.spec.ts — the fact log
 *     and the open asks draw their empty and error text below every unread-runner
 *     notice, never over one, at 320, 390 and 1280px.
 *   - projects/hub/src/app/runners/runner-view.shell-sweep.spec.ts — the
 *     runner registry's rate-limit pace bars (issue #218): the stacked
 *     utilization/elapsed pair per sampled window genuinely stacks, with no
 *     horizontal overflow, at the board right rail's ~390px width; a long runner
 *     name holds to one ellipsised line, and the phone Fleet tab's pause/resume
 *     toggle spans each runner, at 390/320px. The hosts form a divided list: no
     hairline above the first host, exactly one between each pair, and no second
     border on a host group itself.
 *   - projects/hub/src/app/runners/host-detail.shell-sweep.spec.ts — the host
 *     detail the phone's Fleet tab opens full-screen: its `@container` breakpoint
 *     stacks connection facts, environment lines and each runner's facts over its
 *     finger-sized held-chunk links, with no horizontal overflow at 390/320px.
 *   - projects/hub/src/app/runners/runner-instance-detail.shell-sweep.spec.ts — the
 *     runner detail the phone's Fleet tab opens full-screen: with a long runner name,
 *     a long host name and the Pause/Resume button, its one-line title bar stays inside
 *     the viewport and the button stays whole and clear of the title, at 390/320px.
 *   - projects/hub/src/app/runners/fleet-page.shell-sweep.spec.ts — the desktop
 *     Fleet tab: the host list and detail sit side by side at 1280px, the
 *     title-bar host actions are on screen and hit-testable, a selected
 *     host-less runner's slot bar and pace bars stay inside the detail,
 *     nothing overflows horizontally at 1280/1024px, a bare card is ringed
 *     under keyboard focus but not after a click, and an idle runner's status
 *     line starts on its own heading's line at 1280/390px.
 *   - projects/runner/src/app/core/identity/session-recovery-view.shell-sweep.spec.ts —
 *     the runner's session-recovery surface (blizzard#312), which replaces the
 *     whole panel while a bounce could not be silently completed: the
 *     headline, detail copy, and retry control hold their layout with no
 *     horizontal overflow at phone widths.
 *   - projects/runner/src/app/shell/nav/app-nav.shell-sweep.spec.ts — the runner
 *     shell's own top tab strip (`AppNav`): the Board/Events/Host tabs and the
 *     Runner and Project filters never force the strip to overflow its own width,
 *     each chip on one line at its content width while its filter scrolls.
 *   - projects/runner/src/app/host/host-page.shell-sweep.spec.ts — the host page:
 *     each runner's facts sit beside its held chunks when wide and stack under
 *     them at 900px and below, and its runner rows and environment lines never
 *     overflow, from 1400px down to 320px.
 *   - projects/runner/src/app/settings/settings-lists.shell-sweep.spec.ts — settings
 *     record, key, and history lists retain their dividers without overflow at
 *     desktop and phone widths.
 *   - projects/runner/src/app/board/chunk/chunk-page-runner-layout.shell-sweep.spec.ts —
 *     the shared chunk page through the runner's own route: each of its four
 *     tabs — General, Node history, Artifacts, Transcripts — genuinely stacks its own
 *     sections with no horizontal overflow at phone widths, including the
 *     General tab's `@media (min-width: 720px)` two-column grid collapse and
 *     a long unbroken artifact key on the Artifacts tab.
 *   - projects/hub/src/app/events/events-scroll.shell-sweep.spec.ts — the Events
 *     page feed: 80 events in a bounded shell genuinely scroll inside `.rows` alone
 *     (the panel body does not), to the last event, at 1280/390px.
 *   - projects/hub/src/app/board/hover-tint.shell-sweep.spec.ts — the
 *     shared `--tint-hover`/`--tint-selected` wash on the fleet chunk card,
 *     chunk-timeline, and chunk-artifacts rows: a computed-style claim, not a
 *     layout one — jsdom parses a `:hover` rule without ever evaluating it,
 *     so only a real pointer (Playwright's `userEvent.hover`) proves a
 *     hovered row differs from both its resting and its selected state.
 *   - projects/hub/src/app/board/board-dock.shell-sweep.spec.ts — the board
 *     page's chunk dock: closed, it takes no box and the board runs the centre
 *     column's height; opened, it sits beneath the board, which keeps its left,
 *     top and width and shortens; dismissed, the board's at-rest box returns.
 *   - projects/hub/src/app/graphs/graph-detail.shell-sweep.spec.ts — the
 *     graphs container/presentational split's `GraphDetailLifecycle`: its
 *     error line and entry line genuinely stack with the real gap `:host`'s
 *     flex column has to reproduce now that they moved out from under
 *     `.body`'s own flex column — a real CSS layout claim jsdom cannot make.
 *   - projects/hub/src/app/graphs/graph-diagram.shell-sweep.spec.ts — the graph
 *     diagram's text-measurer contract: every node box, wrapped meta line and
 *     edge-label background the canvas measurer sized fits the text the SVG
 *     drew, with boxes sized by their name row and by their meta row both bound;
 *     a selected node, or a selected edge's line, label and arrowhead, drawn in
 *     the selection role; and the detail panel's fact values read as body text.
 *   - projects/hub/src/app/garden/routines/routine-panel.shell-sweep.spec.ts — the
 *     gardening routine panel: the record, related-scopes, strategy, trend,
 *     measurement, and last-swept blocks genuinely stack at 1280/390/320px
 *     with no horizontal overflow, and the last-swept table's own long
 *     revision hashes wrap inside their column rather than widening it. The
     record, activity, and strategy panels sit in one panel stack, one equal
     non-zero gap apart, with no panel body opening a scrollport of its own.
 *   - projects/hub/src/app/garden/scopes/scope-panel.shell-sweep.spec.ts — the
 *     gardening scope panel: the dotted header, facts, and related-routines
 *     list lay out at 1280/390/320px with no horizontal overflow, a routine
 *     name long enough to wrap stays inside the list, and the description's
 *     edit dialog, text area, and Save stay on screen.
 *   - projects/hub/src/app/garden/cadences/cadence-panel.shell-sweep.spec.ts —
 *     the gardening cadence panel: its rhythm, next moments, attention, and
 *     chores with their errands tables stack at 1280/390px with no horizontal
 *     overflow, a long routine slug wrapping inside its chore. The chores form a
     divided list: no hairline above the first, one between consecutive chores,
     none drawn by a chore's own `article`; the panels sit a non-zero gap apart
     with no scrollport of their own, at 1280/390/320px.
 *   - projects/hub/src/app/setup/setup-config.shell-sweep.spec.ts — the Setup
 *     config surfaces: a desktop detail carries its write controls and a
 *     phone's carries none and shows the CLI command, both without horizontal
 *     overflow at 1280/390/320px; the secret form's value is a masked
 *     multi-line control at the same widths.
 *   - projects/hub/src/app/settings/members/members-list.shell-sweep.spec.ts — the
 *     members card list: with member details of any length the page and the list
 *     never scroll sideways from 1280px down to 320px, each card's role select and
 *     revoke button stay on screen, and Tab walks each card's controls, skipping a
 *     pending card's disabled ones; and the routed page inside the real Settings
 *     shell, at a short desktop viewport under a clipping main area, scrolls its
 *     last of 40 members into view.
 *   - projects/hub/src/app/setup/projects/projects-table.shell-sweep.spec.ts — the
 *     projects table: with a project name, slug and description of any length
 *     and the "no runner" badge showing, the page never scrolls sideways at
 *     360/768/1280px and the badge stays on screen.
 *   - projects/hub/src/app/setup/setup-shell.shell-sweep.spec.ts — Setup →
 *     Projects through the real shell: the cyan-active sub strip with its counts
 *     in --snow (Changes by the log's total), list and project in two panels 6px
 *     apart, the first project opened on desktop and the list kept at 390px.
 *   - projects/hub/src/app/setup/projects/project-detail.shell-sweep.spec.ts — the
 *     project overview's loading and empty states at 1280/390px: no project
 *     picked, queue and revisions held back while in flight, no revisions.
 *   - projects/hub/src/app/garden/garden-runs.shell-sweep.spec.ts — the
 *     gardening runs-and-findings tab's two presentational components
 *     (blizzard#401 Phase 3): `FleetRunList`'s escalated row carries a
 *     genuinely different computed background/border-left color from a
 *     normal row at 390px, and `FleetRunDelta` genuinely stacks its
 *     finding-set blocks, and each set's added/observed/gone groups, with no
 *     overlap or horizontal overflow at 390px. Carries a gardening panel
 *     too — `FleetFindingPanel`'s four CTA-sized triage buttons genuinely wrap
 *     onto more than one row at 320px rather than spilling into a horizontal
 *     scroll — rather than a second sweep file of its own, which leaves
 *     `ng test fleet` hanging after a green suite.
 *   - projects/hub/src/app/garden/findings/finding-fact-timeline.shell-sweep.spec.ts —
 *     the finding detail panel's fact timeline (blizzard#487), mounted through
 *     the composed `FleetFindingPanel` rather than standalone: a genuinely
 *     unbroken long note wraps inside its row rather than forcing the row wider
 *     than its column, at 390/320px.
 *   - projects/hub/src/app/garden/routines/gardening-routines-page.shell-sweep.spec.ts —
 *     the gardening routines container's own list-beside-panel grid
 *     (blizzard#397): the list and panel sit side by side at 1280px, while mobile
 *     genuinely swaps from its list screen to its detail screen with no horizontal
 *     overflow of the layout itself.
 *   - projects/fleet/src/lib/kit/kit-dialog.shell-sweep.spec.ts — the modal
 *     shell (blizzard#399 D6): the scrim genuinely covers the full viewport,
 *     the panel centres itself and its own body scrolls a tall projection
 *     while the page behind it does not, and `CdkTrapFocus` keeps repeated
 *     real `Tab` presses cycling inside the panel rather than escaping to the
 *     page — real layout and focus-management claims jsdom cannot make.
 *   - projects/hub/src/app/core/kit-swatch.shell-sweep.spec.ts — the project
 *     swatch: every name in the generated `ProjectColor` enum resolves through
 *     `tokens.css` to a distinct background holding 3:1 against the resting and
 *     selected surfaces, so the enum and the tokens cannot drift apart; a
 *     custom `#rrggbb` (black, a dark blue, a hue spread of dark inputs and a
 *     light one) resolves to an `rgb()` holding the same 3:1 after the kit's
 *     legibility adjustment.
 *   - projects/fleet/src/lib/kit/kit-select.shell-sweep.spec.ts — the shared
 *     dropdown keeps all options at full height in a capped long list, scrolls
 *     keyboard-focused choices into view, and leaves short lists unscrolled.
 *   - projects/fleet/src/lib/kit/kit-option-group.shell-sweep.spec.ts — the radio
 *     option group is one native same-name radio group: real arrow keys move the
 *     check and the bound form value, and a disabled group cannot be focused.
 *   - projects/fleet/src/lib/kit/kit-form-chrome.shell-sweep.spec.ts — the form
 *     chrome: Tab walks the native controls in source order, Save on an invalid form
 *     focuses the first field in error, a chosen default makes Tab skip the number
 *     input, and long errors wrap within the form at 390px and 320px.
 *   - projects/fleet/src/lib/kit/kit-marked-name.shell-sweep.spec.ts — a mark beside
 *     its name shares its line at every width, an emoji stays clear of the text after
 *     it, and an image sits centred on its line without growing it.
 *   - projects/fleet/src/lib/kit/kit-dot-join.shell-sweep.spec.ts — `KitDotJoin`'s
 *     wrap at 390px and 320px, squeezed until it breaks: a run of short parts, a
 *     long path part that breaks inside itself, and a part whose unbreakable last
 *     word fills its line. No wrapped line starts with a dot
 *     — each dot sits on the line of the last character of the part before it — and
 *     the page never overflows sideways. A `oneLine` join keeps one row, clipping
 *     only the part its consumer lets shrink.
 *   - projects/fleet/src/lib/kit/kit-record-head.shell-sweep.spec.ts —
 *     `KitRecordHead` at set inline sizes: its actions beside the name at 560px and on
 *     their own trailing-aligned row at 559px, one hairline the width of the head, the
 *     lead level with the name's first line, and long content wrapping inside the head.
 *   - projects/fleet/src/lib/kit/kit-confirm-dialog.shell-sweep.spec.ts — the
 *     shared confirmation dialog: its Cancel and confirm controls render together
 *     in the dialog footer and the real focus trap keeps keyboard focus inside the prompt.
 *   - projects/fleet/src/lib/kit/kit-tooltip.shell-sweep.spec.ts — the tooltip
 *     trigger directive: a real pointer hover and a real keyboard Tab focus both
 *     open its overlay panel, and `aria-describedby` resolves to that panel's
 *     actual id in the rendered DOM.
 *   - projects/hub/src/app/garden/runs/gardening-run-dialog.shell-sweep.spec.ts —
 *     the gardening run dialog's own three fields (blizzard#399 D6), at the
 *     phone and desktop widths the dialog is reachable at: the scope field's
 *     radio rows genuinely stack, the delta baseline block's finding-set-id
 *     line genuinely sits above its per-repo landed-since lines, the
 *     new-scope near-match warning genuinely renders below both new-scope
 *     inputs, and the footer's Cancel/Run buttons genuinely sit side by side
 *     with neither overflowing the panel.
 *   - projects/hub/src/app/garden/proposals/gardening-proposals-page.shell-sweep.spec.ts —
 *     the garden proposal docket container's own list-beside-panel grid: the
 *     list and panel sit side by side at 1280px, while mobile genuinely swaps from
 *     its list screen to its detail screen with no horizontal overflow.
 *   - projects/hub/src/app/garden/proposals/gardening-proposal-pass-dialog.shell-sweep.spec.ts —
 *     the Pass dialog's footer: Cancel/Pass genuinely sit side by side with
 *     neither overflowing the panel, at phone and desktop widths.
 *   - projects/hub/src/app/garden/proposals/gardening-proposal-accept-dialog.shell-sweep.spec.ts —
 *     the Accept dialog: the mint/decline option group genuinely stacks its
 *     two options, the reason field genuinely renders below them in both
 *     modes, and the form's Cancel/Accept action row sits side by side inside
 *     the panel, at 320, 390, and 1024px.
 *   - projects/hub/src/app/garden/findings/gardening-findings-triage.shell-sweep.spec.ts —
 *     the findings triage list (`FleetFindingList`): with
 *     every row selected through the real select-all checkbox, the bulk bar's own
 *     buttons genuinely stay inside the viewport and never overlap each other or the
 *     list itself, at 1400/390/320px, and a `gone`-flagged row (D8) carries a
 *     genuinely different computed background/border-left color from a plain row.
 *   - projects/hub/src/app/garden/findings/triage/gardening-finding-triage-dialog.shell-sweep.spec.ts —
 *     the findings triage dialog: the note field renders
 *     without overflowing the panel, the `supersede` verb's extra absorbing-finding
 *     field renders below/beside the note field with no overlap, the form's
 *     Save/Cancel row sits side by side inside the panel, and a form-line error
 *     stays inside the panel, at 1400/390/320px.
 *   - projects/hub/src/app/garden/gardening-page-grids.shell-sweep.spec.ts —
 *     the gardening sub-tabs sharing one split (Scopes, Cadences, Runs,
 *     Findings): each one's own master/detail grid sits list beside detail at
 *     1280px and genuinely swaps from list to detail at 740/700/390/320px with no
 *     horizontal overflow — the same mobile drill-down claim Routines and Proposals
 *     each carry, driven from one table rather than one copied file per page.
 *   - projects/hub/src/app/garden/findings/gardening-findings-filters.shell-sweep.spec.ts —
 *     the findings tab widened to every routine and every scope (blizzard#486): the
 *     four filter chip rows (routine, scope, class, state), each now carrying a
 *     leading "All" option, genuinely fit with no horizontal overflow, and a row
 *     from a bucket mixing routines and scopes genuinely renders both its own
 *     routine and scope with no horizontal overflow of the row itself, at 390/320px.
 *   - projects/hub/src/app/board/board-card/board-card-rows.shell-sweep.spec.ts —
 *     the fleet chunk card as the hub fills it: its rows stack in order — title, blocked marking, PR links, the step row with
 *     its id flush right, then the cost row — each inside the card, at 800px and at
 *     390/320px.
 *   - projects/hub/src/app/board/board-card/board-card-selected.shell-sweep.spec.ts — a
 *     selected fleet chunk card draws only the outer card's cyan edge (the kit card-open part
 *     inside has no padding, border or background), its PR links sit inside the card,
 *     and the content inset is the card's own padding, at 800px, 390px and 320px.
 *   - projects/hub/src/app/board/board-card/board-card-cost.shell-sweep.spec.ts — a
 *     done-lane fleet chunk card's completion stamp, billed cost, and estimate stay side by side on
 *     one line below the step row, flush right, without overflowing the card, at 800px
 *     and at 390/320px.
 *   - projects/fleet/src/lib/chunk/chunk-card/chunk-card-marks.shell-sweep.spec.ts — a
 *     step drawn wholly in marks is never cut, on a narrow gated card with a long status.
 *   - projects/fleet/src/lib/chunk/chunk-card/chunk-card-tone.shell-sweep.spec.ts — the
 *     fleet chunk card's and list row's left edge resolve to `toneColor` in every tone;
 *     card and list-row ids stay gold, a blocker count never does, and selected
 *     edges turn cyan.
 *   - projects/hub/src/app/board/board-shell/board-column.shell-sweep.spec.ts — the
 *     READY and BACKLOG whole-card drag cue: its decorative token-coloured dots
 *     resolve as a two-wide grid only when reordering is armed.
 *   - projects/hub/src/app/board/board-list/board-list.shell-sweep.spec.ts — the board
 *     list's rows stay inside the list, an armed row's reorder grip clears its lane icon,
 *     and the READY/BACKLOG line sits between the two ranked runs, at a wide centre
 *     column and at the narrowest the desktop board renders. A row's pull request and
 *     commit links keep their whole focus ring.
 *   - projects/hub/src/app/board/board-shell/board-shell.shell-sweep.spec.ts — a
 *     120-character current-node name truncates inside its card: every lane stays
 *     inside a 1440px viewport.
 *   - projects/hub/src/app/core/chunk-detail-header/chunk-detail-header.shell-sweep.spec.ts — the
 *     dock header's action row with every in-flow control live at once (Pause, the
 *     `⋯` overflow trigger, close): none of them overflows the header's own edge, at
 *     800px and at 390/320px. A second case per width opens the trigger's menu and
 *     sweeps its own panel items (Detach, Complete, Delete) on-viewport. At 800px and
 *     390px the trigger and close button are equal 30px squares with a 3px radius.
 *   - projects/runner/src/app/board/chunk-dock/machine-detail-header.shell-sweep.spec.ts — the
 *     machine detail dock's own header: a real pointer hover on Pause/Resume opens
 *     the wired `KitTooltip` naming the claiming runner, and the header's two
 *     clusters never overflow with a long chunk id and runner name live at once, at
 *     390/320px (the mobile shell) and at a `LocalPanelLayout` desktop width, its ⋯
 *     trigger and close button equal 30px squares with a 3px radius.
 *   - projects/fleet/src/lib/chunk/chunk-detail/chunk-artifact-structured.shell-sweep.spec.ts —
 *     the two structured artifact readings (`FindingDelta`, `FindingSurvey`) inside a
 *     height-capped page: each genuinely bounds itself at the cap and scrolls its own
 *     overflow rather than growing to its content — a flex/`min-height: 0` chain four
 *     components deep that jsdom parses and never resolves.
 *   - projects/hub/src/app/graphs/graph-explorer-list.shell-sweep.spec.ts — the
 *     explorer's two row levels once rebuilt on `KitSelectRow`, their content now
 *     projected into another component's button: a long graph name, its version count,
 *     and its right-anchored short id stay inside the list's own edge at 520/390/320px.
 *   - projects/hub/src/app/graphs/graph-session-table.shell-sweep.spec.ts — the
 *     session declaration table's six columns (the Harnesses column sitting between
 *     Model and Effort): all six genuinely sit side by side with no column overlap
 *     or table overflow, at 800px, graph detail's own width.
 *   - projects/hub/src/app/graphs/graph-detail-header.shell-sweep.spec.ts — the
 *     graph detail header's lifecycle badge, for a retired and an enabled graph: a
 *     text-variant kit badge whose computed colour is the lifecycle tone's red/cyan,
 *     right-aligned in the panel's header bar ahead of the retire/re-enable control.
 *   - projects/fleet/src/lib/kit/kit-master-detail.shell-sweep.spec.ts — the
 *     `KitMasterDetail` shell's collapse rule: the list pane sits beside the detail
 *     pane, sized to `--master-list-col`, at 1024px, and genuinely stacks above it with
 *     no horizontal overflow at 390/320px — the `@media (min-width: 720px)` row/column
 *     flip jsdom cannot resolve.
 *   - projects/fleet/src/lib/kit/kit-ref-link.shell-sweep.spec.ts — the kit ref's and link's
 *     role colours, hover underline and keyboard focus ring
 *   - projects/fleet/src/lib/kit/kit-tabs.shell-sweep.spec.ts — the kit tab strip's
 *     sub variant renders 30px tall on `--panel-deep` with a cyan active tab, beside
 *     the 32px amber-active top strip, at 1280px and 390px.
 *   - projects/fleet/src/lib/kit/kit-accordion-section.shell-sweep.spec.ts — the kit accordion
 *     group's keyboard model in real Chromium: Tab reaches a header, Up/Down/Home/End move between
 *     headers, Enter and Space toggle with the panel's computed display following, a soft-disabled
 *     header is reached but inert, and each trigger is paired with its panel.
 *   - projects/fleet/src/lib/kit/kit-combobox.shell-sweep.spec.ts — the kit combobox's
 *     keyboard model in real Chromium, as the zone picker uses it: typing filters, arrows
 *     highlight, Enter picks, Escape closes, a stored unlisted value is kept, and an
 *     unmatched edit restores the current text.
 *   - projects/fleet/src/lib/kit/kit-select-list.shell-sweep.spec.ts — a 40-row kit
 *     select list in a height-capped scroller in real Chromium: one Tab stop on the list
 *     itself, arrows, Home, End and type-ahead moving the active descendant without
 *     opening, End and Tabbing back onto the list scrolling the active row into view,
 *     Enter and a click opening, an outside value change moving the active row with
 *     scroll and focus unchanged, a pointer press leaving focus on the list with no
 *     outline, one Shift+Tab from leaving it, an arrow pressed on a link inside a
 *     row taking focus back to the list with the row it moves to outlined, and a list
 *     filtered to nothing and back outlining its selected row again.
 *   - projects/fleet/src/lib/kit/kit-select-row.shell-sweep.spec.ts — the kit select row's
 *     default chrome (the panel inset, hairline and left edge, selected background) on
 *     its inner element is unchanged, while `bare` draws none of it in any state and lets
 *     a host flex rule reach the projected children, at 800px, 390px and 320px; the active
 *     row is outlined only while the list has keyboard focus, and a default row in an
 *     edge-to-edge panel starts its content on the header label's line.
 *   - projects/fleet/src/lib/transcripts/chunk-transcripts-provenance.shell-sweep.spec.ts —
 *     two transcript segments recording distinct harnesses (blizzard#441) render two
 *     genuinely distinct provenance badges with no horizontal overflow at 390px.
 *   - projects/fleet/src/lib/shell/mobile-chrome/mobile-tab-bar.shell-sweep.spec.ts —
 *     the shared mobile bottom tab bar's Asks count renders as the kit's amber count
 *     chip, inside its tab and the bar, at 390px and 320px.
 *   - projects/fleet/src/lib/chunk/chunk-detail/chunk-timeline-provenance.shell-sweep.spec.ts —
 *     two node-history steps recording distinct harnesses (blizzard#441) render two
 *     genuinely distinct provenance badges beside their usage figures with no horizontal
 *     overflow at 390px.
 *   - projects/fleet/src/lib/chunk/chunk-detail/chunk-timeline-forensics.shell-sweep.spec.ts —
 *     a chunk's bounce and restart rows render in time order on both the timeline and
 *     the Node history Selection list with no horizontal overflow at 390px and 320px.
 *   - projects/hub/src/app/delivery/delivery-layout.shell-sweep.spec.ts — the routed
 *     Delivery drawer and full-screen detail keep repositories/history bounded and
 *     the last history entry scrollable and hit-testable at 1280/901/900/390/320px.
 *     The full-page screen's header wraps its sub-line and id whole at 390/320px;
 *     the 1280px drawer keeps one line each.
 *   - projects/runner/src/app/board/chunk-dock/chunk-detail-view-provenance.shell-sweep.spec.ts — the
 *     escalation resume box's harness-provenance badge (blizzard#441) renders beside the
 *     resume command with no horizontal overflow at 390px.
 *   - projects/hub/src/app/core/auth/tenant-picker.shell-sweep.spec.ts — the tenant
 *     picker's options share one width, the widest's, whatever their names' lengths,
 *     and stay inside the viewport at 390px and 320px.
 *   - projects/hub/src/app/garden/gardening-page.shell-sweep.spec.ts — a project's
 *     garden page: a bare gardening path lands on Proposals, the gardening strip wears
 *     the kit's desktop sub-strip, the Proposals count is amber while any wait, and at
 *     phone widths the tabs wrap within the page with 44px targets.
 *   - projects/hub/src/app/board/tracks/step-drawer-view.shell-sweep.spec.ts — the
 *     step drawer's Transcript section head labels an executor the client does not
 *     list by its raw value, inside the head with no horizontal overflow, at
 *     1280/1024px — the drawer is desktop-only. Its identity line holds one row, only
 *     the model clipping, and the links to the steps either side stay whole.
 *   - projects/hub/src/app/settings/hub-settings/hub-setting-field.shell-sweep.spec.ts — a hub
 *     setting's text, number and unit-select controls stand 37px tall at `--fs-md`, the unit
 *     trigger at least 7rem wide, with no overflow at 1280/390/320px.
 *   - projects/hub/src/app/settings/account/account-view.shell-sweep.spec.ts — the account page's
 *     profile values read in `--c-body`, never gold.
 *   - projects/fleet/src/lib/kit/kit-skeleton.shell-sweep.spec.ts — the skeleton's shimmer animates
 *     only `transform`, on a layer its bar clips.
 */

const { spawnSync } = require('node:child_process');
const { readdirSync } = require('node:fs');
const { join, relative, sep } = require('node:path');

const SWEEPS = [
  { project: 'fleet', spec: 'projects/fleet/src/lib/kit/kit-divided-list.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/shell/app-boot.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/shell/nav/app-nav-menu.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/shell/nav/side-nav.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/shell/nav/mobile-titlebar.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/board/chunk/chunk-page-layout.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/board/chunk/chunk-artifacts-tab-layout.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/board/glance/glance-view.shell-sweep.spec.ts' },
  { project: 'runner', spec: 'projects/runner/src/app/shell/nav/app-header.shell-sweep.spec.ts' },
  { project: 'runner', spec: 'projects/runner/src/app/board/app-panel-mobile.shell-sweep.spec.ts' },
  { project: 'runner', spec: 'projects/runner/src/app/board/app-panel-layout.shell-sweep.spec.ts' },
  { project: 'runner', spec: 'projects/runner/src/app/board/rail/hub-panel.shell-sweep.spec.ts' },
  { project: 'runner', spec: 'projects/runner/src/app/shell/unread-notices.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/runners/runner-view.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/runners/host-detail.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/runners/runner-instance-detail.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/runners/fleet-page.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/chunk/awaiting-human/chunk-awaiting-human.shell-sweep.spec.ts' },
  { project: 'runner', spec: 'projects/runner/src/app/core/identity/session-recovery-view.shell-sweep.spec.ts' },
  { project: 'runner', spec: 'projects/runner/src/app/shell/nav/app-nav.shell-sweep.spec.ts' },
  { project: 'runner', spec: 'projects/runner/src/app/host/host-page.shell-sweep.spec.ts' },
  { project: 'runner', spec: 'projects/runner/src/app/settings/settings-lists.shell-sweep.spec.ts' },
  { project: 'runner', spec: 'projects/runner/src/app/board/chunk/chunk-page-runner-layout.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/events/events-scroll.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/board/hover-tint.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/board/board-dock.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/board/new-hub-item/new-hub-item.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/board/questions-gates.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/graphs/graph-detail.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/graphs/graph-diagram.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/garden/routines/routine-panel.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/garden/scopes/scope-panel.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/garden/cadences/cadence-panel.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/setup/setup-config.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/settings/members/members-list.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/settings/hub-settings/hub-setting-field.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/settings/account/account-view.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/kit/kit-skeleton.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/setup/projects/projects-table.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/setup/setup-shell.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/setup/projects/project-detail.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/setup/projects/project-link-panel.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/garden/garden-runs.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/garden/findings/finding-fact-timeline.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/garden/findings/finding-panel.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/garden/routines/gardening-routines-page.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/kit/kit-dialog.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/core/kit-swatch.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/kit/kit-select.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/kit/kit-option-group.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/kit/kit-form-chrome.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/kit/kit-marked-name.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/kit/kit-dot-join.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/kit/kit-record-head.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/kit/kit-confirm-dialog.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/kit/kit-tooltip.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/kit/kit-ref-link.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/kit/kit-tabs.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/kit/kit-accordion-section.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/kit/kit-select-list.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/kit/kit-select-row.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/kit/kit-combobox.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/garden/runs/gardening-run-dialog.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/garden/proposals/gardening-proposals-page.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/garden/proposals/gardening-proposal-pass-dialog.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/garden/proposals/gardening-proposal-accept-dialog.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/garden/findings/gardening-findings-triage.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/garden/findings/triage/gardening-finding-triage-dialog.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/garden/gardening-page-grids.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/garden/findings/gardening-findings-filters.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/board/board-card/board-card-rows.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/board/board-card/board-card-cost.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/board/board-card/board-card-selected.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/board/board-shell/board-column.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/board/board-list/board-list.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/board/board-shell/board-shell.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/core/chunk-detail-header/chunk-detail-header.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/board/chunk-dock/chunk-delivery.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/delivery/delivery-layout.shell-sweep.spec.ts' },
  { project: 'runner', spec: 'projects/runner/src/app/board/chunk-dock/machine-detail-header.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/chunk/chunk-detail/chunk-artifact-structured.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/chunk/chunk-card/chunk-card-tone.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/chunk/chunk-card/chunk-card-marks.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/graphs/graph-explorer-list.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/graphs/graph-session-table.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/graphs/graph-detail-header.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/kit/kit-master-detail.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/transcripts/chunk-transcripts-provenance.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/shell/mobile-chrome/mobile-tab-bar.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/chunk/chunk-detail/chunk-timeline-provenance.shell-sweep.spec.ts' },
  { project: 'fleet', spec: 'projects/fleet/src/lib/chunk/chunk-detail/chunk-timeline-forensics.shell-sweep.spec.ts' },
  { project: 'runner', spec: 'projects/runner/src/app/board/chunk-dock/chunk-detail-view-provenance.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/core/auth/tenant-picker.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/setup/projects/chip-pointer.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/garden/gardening-page.shell-sweep.spec.ts' },
  { project: 'hub', spec: 'projects/hub/src/app/board/tracks/step-drawer-view.shell-sweep.spec.ts' },
];

/** Every `*.shell-sweep.spec.ts` under `projects/`, repo-relative and POSIX-separated.
 * `__screenshots__/` holds the browser runner's own captured artifacts, whose filenames
 * mirror the spec that produced them — they are images, not specs, and must not be
 * mistaken for roster candidates. */
function specsOnDisk(dir, found = []) {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    if (entry.isDirectory()) {
      if (entry.name === 'node_modules' || entry.name === '__screenshots__') continue;
      specsOnDisk(join(dir, entry.name), found);
    } else if (entry.name.endsWith('.shell-sweep.spec.ts')) {
      found.push(relative(__dirname + '/..', join(dir, entry.name)).split(sep).join('/'));
    }
  }
  return found;
}

/** `SWEEPS` is the only thing that runs these specs — `angular.json`'s per-project
 * `test.exclude` keeps them out of `ng test` — so a spec on disk but off the roster is
 * one no gate, no runner, and no drift check ever executes, and it stays green for
 * exactly as long as nobody notices. A roster entry with no file is the same failure
 * read from the other end. Both fail here, before any browser starts. */
function checkRoster() {
  const onDisk = new Set(specsOnDisk(join(__dirname, '..', 'projects')));
  const registered = new Set(SWEEPS.map((s) => s.spec));
  const unregistered = [...onDisk].filter((s) => !registered.has(s)).sort();
  const dangling = [...registered].filter((s) => !onDisk.has(s)).sort();

  for (const spec of unregistered) console.error(`shell-sweep: ${spec} is on disk but not in SWEEPS — nothing runs it.`);
  for (const spec of dangling) console.error(`shell-sweep: ${spec} is in SWEEPS but not on disk.`);
  return unregistered.length === 0 && dangling.length === 0;
}

/** One `ng test` per project, carrying every rostered spec of that project as a repeated
 * `--include=`: the project's builds are paid once, not once per spec. Vitest names each
 * failing file inside a batched run, so the script only has to say which project failed. */
function runProject(project, specs) {
  console.log(`\nshell-sweep: ${project} (${specs.length} specs)\n`);
  const result = spawnSync(
    'npx',
    ['ng', 'test', project, '--browsers=ChromiumHeadless', '--watch=false', ...specs.map((spec) => `--include=${spec}`)],
    { stdio: 'inherit', shell: process.platform === 'win32', env: { ...process.env, SHELL_SWEEP_ISOLATE: '1' } },
  );
  return result.status === 0;
}

/** Projects in the order they first appear in `SWEEPS`, each with its specs. */
function byProject() {
  const projects = new Map();
  for (const { project, spec } of SWEEPS) {
    if (!projects.has(project)) projects.set(project, []);
    projects.get(project).push(spec);
  }
  return projects;
}

function main() {
  if (!checkRoster()) {
    console.error('\nshell-sweep: FAILED — roster and disk disagree (see above)\n');
    process.exitCode = 1;
    return;
  }

  // Every project runs even after another fails, so one run reports every red project.
  const results = [...byProject()].map(([project, specs]) => ({ project, ok: runProject(project, specs) }));
  const failed = results.filter((r) => !r.ok);

  if (failed.length > 0) {
    console.error(`\nshell-sweep: FAILED — ${failed.map((f) => f.project).join(', ')}\n`);
    process.exitCode = 1;
    return;
  }

  console.log('\nshell-sweep: all specs clean.\n');
}

main();

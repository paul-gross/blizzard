# The board

The hub's board lays a tenant's chunks out by lane and names each chunk by the work it carries. The project lens that
narrows it to one project is [projects.md](./projects.md#the-boards-project-lens)'s.

## Board, list and tracks layouts

The switch in the board's header picks a layout. **Board** is the lane grid, combining needs-human and waiting chunks in
one **Human Attention** column. **List** keeps those lanes separate and reads every chunk as one full-width row, top to
bottom: needs human, waiting, and running, each lane newest first; then ready and backlog in the hub's dispatch and
backlog order, split by a `▲ Ready · Backlog ▼` line; then done, newest finished first. Each row leads with an icon for
its lane — paused and stopped have icons of their own — then the chunk's id over its work items, one cell naming its
runner, its step and its open PRs, and its cost. On the All lens of a tenant with more than one project, each card and
row takes its project's color as its background; under one project's lens, or on a tenant with one project, every chunk
is the same project and the board drops the color. PRs show by number alone, a blocked chunk's marking is plain text,
and a finished row closes on a check with the time it completed or stopped.

Anyone who can see the fleet sees the backlog in the hub's order. With the `queue:reorder` permission
([tenants.md](./tenants.md)), each ready and backlog row carries a grip and drags to a new place in its own list; with
`chunk:control` as well, a row dragged above the line is promoted into the ready queue and one dragged below it is
demoted to the backlog. A row dragged within its own list lands between the rows it was dropped between. With no project
lens it lands exactly in that gap: if another change has since put a chunk there, or taken one of those rows away,
nothing moves, the error line explains why, and the list refreshes so you can drop again. Under a project lens, chunks
of other projects may rank between the two visible rows; the dragged row lands somewhere between those two, and the
hidden chunks keep their order. Dropped first or last under a lens, it lands right before the row below or right after
the row above. A row promoted or demoted lands right after the row above where it was dropped, or first at the top. See
[chunk-operations/placement.md](./chunk-operations/placement.md) for the same moves from the CLI. Only ready and backlog
rows drag; a row's own controls — its links and its `+N more` fold — still act for themselves, and a click anywhere else
opens the chunk. Without the permission the rows are the same, without the grip.

**Tracks** lays the fleet out in time: one track per environment, grouped under its workspace and the workspace under
its runner host, with every runner on the host named beside it. Chips pick how far back the window reaches — 6 hours, 24
hours, 3 days or 7 days — and while it ends at now the bar reads `following now` and the window moves with the clock.
Panning or zooming pins it where it lands, and `pinned · back to now` returns it to following now.

Each block on a track is a node step a chunk spent in that environment, from when it reached the node to when it left —
a step still running reaches now. Zoomed out far enough that a chunk's consecutive steps would be too narrow to see,
they fold into one block spanning them, which names how many steps it holds; zoom in to see each. A block is named by
its node and shaded by it. A step that failed is cut by darker diagonal stripes over its shade; a step still running
carries a green edge at its head, red while an escalation of it still waits on a person. An escalation something later
superseded leaves no mark on the block, though its hover still names it. Under the all-projects lens with more than one
project, each block is tinted with its chunk's project color; otherwise it is tinted with its runner's color, and while
the runners are few the bar keys each runner's name to its color. A chunk moved to other environments mid-step shows the
step on each environment that held it. Beside the timeline, each environment reads what it holds now: the chunk and step
it is running — halted, with the cause, while an escalation of the step still waits on a person — or the one it last
went idle after. An environment shows while it holds a step in the window, so one retired since still shows the work it
held.

Selecting a block opens the step drawer. It names where the step ran — the host, workspace, environment and runner —
when it began and ended and how long it held, its spend with tokens, and the harness and model its session ran on. It
lists the step's escalations, the artifacts the node recorded during the step, and, for a step known to have run on a
runner, the session's transcript, which keeps growing while the step runs. Last comes the chunk's path: every step it
took, across every environment, on one strip, with the waits between them; selecting a step there moves the drawer to
it.

The layout lives in the URL as `?layout=list` or `?layout=tracks`, beside the open chunk's `?chunk=` and under either
lens, so a reload or a shared link keeps it. With no `layout` the board opens on the grid. Under Tracks the open step
lives there too: `?step=` names it by its session, and `?at=` by the instant it began, for a step no session of a runner
ran. Selecting a different chunk clears both. Switching project lenses keeps the selected layout but clears the open
chunk and step.

## Urgency on the board

Board cards highlight unfinished, nondefault urgency with colored text and an optional emoji or image. The name sits on
the left, with its mark on the right on desktop and in the status-icon gutter on a phone. Finished work and work at the
default have no urgency banner. The chunk detail header names the urgency even at the default.

Urgency is read-only on cards, in chunk details and in their action menus. Create hub items and change a chunk's urgency
through the CLI; the Board has no hub-item creation control. The board still displays ready work in rank order, not
claim order.

The tenant's urgency set and default are managed under **Setup → Urgencies**. Garden proposal accept, routine run, the
routine edit dialog and the cadence chore edit dialog also offer urgency choices. Their defaults and how urgency affects
a runner's next claim are described in [urgencies.md](./urgencies.md#on-the-board).

What a runner reaches for next is read through the CLI's `winter hub runner next`; the walk behind it is explained in
[urgencies.md](./urgencies.md#a-runners-next-claim).

## Work item titles

A card names each work item as its work-ref label over its title. A chunk carrying up to three items lists every pair;
past three it shows the first two and folds the rest behind `+N more`, which opens in place without opening the chunk.
Beneath the items come a blocked chunk's `blocked by` marking, then, on a card in the Running or Human Attention column
or a partly landed card in any column, its landing count, open PRs or `Awaiting your merge` — never that prompt on a
chunk that ended. Next is a row with the chunk's step on the left, beside a `gate` badge while a decision waits on a
person, and its id on the right, and last its cost on the right, with a done card's completion time on the left. The
step row names paused and waiting-on-human states within Human Attention, and delivering within Running. In the list
each label links out to its item at the work source.

A card in Running or Human Attention, or a list row in the running, waiting, or needs-human lane, also carries the
chunk's graph-progress strip: one block per node, grouped in tens. Runner steps start black, pulse cyan while current
and turn green when passed. Hub steps start dark gold, pulse bright gold while current and turn solid brown-gold when
passed. A failed step is red either way. With reduced motion, the current block keeps its bright colour without pulsing.
Hover over a block to see the step, its state and where it runs. If the hub omits the executor, the tooltip shows only
the step and state. If the board does not recognize the executor, the tooltip shows its name as sent. Both cases use
runner colours. A finished chunk carries no strip; its `graph_progress` is empty.

The titles are a second read, made after the chunk list has answered, so the lanes fill first. The board reads its
chunks in batches of 16, and each batch's cards gain their titles as that batch answers. Until then each title is a
one-line placeholder under its label. While the chunk list itself is first loading, each lane and the list fill with
placeholder cards and rows. Each batch is one request to the hub's bulk read of work items
([work-sources.md](./work-sources.md)), which asks each work source at most once however many of the batch's items it
holds, and not at all when the hub holds every one of them.

The board keeps each chunk's titles for about an hour, anywhere from 45 to 75 minutes so that they do not all age out
together, and reuses them across live updates and reconnects alike. As a chunk's titles age out, the open board re-reads
them in the background within about a minute, the card keeping what it showed until the new answer lands. A chunk whose
work items change, as by grouping, is read again within about a minute. A reload or a tenant change clears what the
board kept. A read that fails shows `Failed to reach the forge` in place of the title, with the reason on hover, and is
tried again after two minutes. For a GitHub source a batch costs one GraphQL request, so loading the board spends the
source's rate limit in proportion to the batches on it, and an open board then spends it in proportion to the titles
ageing out, not to all the items it shows.

## Place lines

A delivering card, and its row in the list, says where the chunk stands on each flow it is submitted to:
`landing on blizzard/master` while its turn is open, `2nd on blizzard/master` while it waits, and
`passed over on blizzard/master` while it is paused or needs a person. A chunk that has landed, or holds no flow, shows
no place line. A repository the chunk already landed shows no place line either, so `awaiting merge on …` names only the
repositories still to land. The Delivery tab lists chunks with delivery activity and their delivery history.

## Partly landed

A chunk can deliver to several repositories, and each lands on its own. While some have landed and at least one is still
to land, the chunk is **partly landed**: still delivering, and its card, its list row and its detail's Delivery panel
count the landings, as in `landed 2 of 3`. A chunk that ends partly landed — done or stopped — leaves nothing to land.
On the Delivery page it sorts below the divider with the finished chunks and reads `ended, landed 1 of 2` — on the
desktop row and the phone card alike — in a neutral tone under an `Ended` icon (the stopped one when stopped), never the
done check; its pipeline stops at `PR open` while a PR stays open, else at no stage, and never reads landed; its row
links its open PRs beside its landed commits and merged PRs. Its board card keeps the count in whichever lane it sits.
The count is the hub's, derived from each repository's landing and served on every chunk view, so the board and the CLI
read one number. It counts the repositories the chunk's current declaration delivers to, and any repository that landed
though the declaration no longer names it; a repository resolved as needing no code finishes without landing and leaves
the count, so it never holds a chunk at partly landed. A chunk's place lines name only the repositories still to land,
leaving out those that landed or were resolved as needing no code. The chunk reads landed only once every repository it
delivers to has landed or needs no code; a chunk that ends partly landed never reads landed, since its remaining
repositories will never land.

## The chunk dock

Clicking a card or row opens the chunk in the dock beside the lanes, and scrolls the card into view if the dock covered
it. The dock's ✕, or Escape, closes it; Escape is left alone while a field has the focus or an open menu or dialog takes
it first. With `chunk:control`, the dock's ⋮ menu carries the chunk's actions. The dock boxes the chunk's Delivery above
its Work item; the Work item box names the chunk's session efficiency and, beside it, the chunks it depends on and the
chunks it blocks, each led by its lane's icon.

Open asks appear first in the left column, answered questions below Issues, and decisions last. A dependency link to a
chunk visible in the current Board or List selects it in the same dock and preserves the layout and lens; other
dependency links open the standalone chunk page. On a phone, open asks come first and decisions last in General, and the
chunk-specific Events link is omitted.

The dock's Node history lists the chunk's steps oldest first, grouping consecutive steps under graph headings that link
to their graphs. Where usage is recorded, a step's usage row names its dollar cost and who ran it as
`host/runner · harness`; the full chunk page's Node history keeps the richer session efficiency figure. A bounce shows
its repository and PR identity when available, with its reason on a separate row beneath; without that identity the
reason appears directly in the verdict column. Hovering the bounce shows its full diagnostic text.

## Session efficiency

The board reads a chunk's, a step's, or the fleet's usage as one figure, `$0.30 · 220kI / 32.7kO × 2.57%`: the cost,
then the distinct input (input plus cache writes, cache reads excluded), the output, and the cache miss — distinct input
over distinct input plus cache reads. The hub dock's Node history shows only the dollar cost alongside the runner and
harness, rather than the token and cache figures. Each figure but the cost reads to three significant digits, with `k`
and `M` for thousands and millions; the cost reads `~$X` for an estimate and `$X+` for a partial total. With no input
the miss reads `—`, and a usage of no tokens at all reads its cost alone. Hovering the figure spells each part out.

## Fleet spend

The board's right rail opens on Fleet spend: the fleet's session efficiency figure for today and for yesterday, each day
running from local midnight. The mobile board shows the same two rows. Below it the rail stacks the Fleet registry, open
questions, gates, and the Activity feed; empty Questions and Gates panels are hidden, and a long Questions panel scrolls
within the rail. The Fleet registry groups the runners and environments under the host that holds them, each host under
its own heading, and lists a subscription shared by several runners once, with the count of runners on it. On the
phone's Fleet tab, a host's heading opens its detail and a runner's card opens the runner: one that runs under a host
gets its own view, with its subscription usage and its runner row and **Pause** or **Resume** in its header. A link to
that view opens it on a desktop too.

## The Delivery tab

On a desktop, `/delivery` groups chunks with a repository still to land above a divider and the finished below it, full
width. The finished are chunks with nothing left to land: landed with none left — a turn that landed with no code, or
whose repositories all needed none, included — and chunks that ended, done or stopped, with a repository never landed. A
delivering [partly landed](#partly-landed) chunk stays above; one that ended sorts below. A row leads with the chunk's
lane icon and when it last moved, names the chunk's work items and its current step, draws the pipeline
`PR open → in line → landing → landed` lit up to the furthest stage it reached — `in line` carries its best position —
and links each repository's PR or landed commit. A turn that landed with no code still reaches the pipeline's `landed`
stage without recording a repository landing. A delivering partly landed chunk's pipeline shows the furthest stage its
remaining repositories reached, with `partly landed 2 of 3` beside it in the waiting tone rather than the landed one —
the stale tone while it stands out of line after a bounce; its row links the open PR beside the landed commits, and
keeps the remaining repository's place in line or bounce. A chunk that ended with nothing landed reads `ended`, in a
neutral tone with no done check. A chunk standing out of line after a bounce shows a compact repository and PR identity
when available, followed by its reason. Hovering that bounce shows the original diagnostic text, a `withdrawn` marker if
its submission was withdrawn right after the bounced turn, and the absolute time; a bounced chunk with no other delivery
footprint drops off the list after 24 hours. A tenant with no delivery activity reads "No delivery activity."

Failure captions use structured evidence: `merge conflict`, `existing check failures`, or `timed out`. A reason the
board has no wording for reads as itself, and a failure with no reason reads `delivery failed`; a repository failure
without a precise reason never inherits a chunk-wide timeout.

Clicking a row opens the chunk in a drawer beside the list, held in the URL's `?chunk=`; clicking it again, the drawer's
✕, or Escape closes it. The drawer lists the chunk's Repositories — each with its delivery state, branch, PRs, landed
commit and last update — and its Delivery history newest first: its facts on every flow, its bounces with compact
repository and PR identities and reasons, and the graph transitions around them. A bounce's full diagnostic text is
available on hover. A landing attempt whose submission was then withdrawn reads `· withdrawn`.

On a phone, `/delivery` lists the same chunks as cards, and `/delivery/chunk/:chunkId` opens one chunk's delivery on a
screen of its own; that route resolves on a desktop too, so a shared link still opens.

## The Gardening tab

`/gardening` opens on Proposals, under All projects as under a lens. One strip carries Scopes, Routines, Cadences, Runs,
Findings and Proposals; each opens a list beside the selected record's detail. Under All projects every tab lists the
whole tenant's records, and a scope, routine or cadence opens at `/gardening/{tab}/{project}/{slug}` — the same slug can
name one in each project. Under a project lens the tabs list that project's records at `/p/{project}/gardening/…`.
Switching the lens keeps the tab and drops the record. Proposal bodies render Markdown; proposal bodies and finding text
have a bounded reading width.

Under All projects, on a tenant with two or more projects, each scope, routine, cadence, run, finding and proposal row
carries its project's color as a labelled swatch, whose tooltip and accessible name is the project's name, and as the
row's tint, as the board's chunk rows do; so does the header of each record's detail. The Findings tab's routine and
scope filters mark each option the same way, and the chosen option's trigger too. Once one of the two filters is chosen,
the other lists only that routine's or scope's project, so the two never disagree. Under a project lens, or on a tenant
with one project, nothing is marked. The graph library, urgencies and work items belong to the tenant and carry no
marker.

**Cadences** lists the cadences at `/gardening/cadences`, or the project's at `/p/{project}/gardening/cadences`. A row
names the cadence, with an `attention` badge counting what stops its errands, and below it the cadence's slug and short
id. A retired cadence reads `retired`. The board reads cadences and edits them; it does not create them or add chores to
them, which `winter hub cadence create` and `winter hub cadence chore add` do ([cadences.md](./cadences.md#the-cli)).

Selecting a cadence opens its detail at `/gardening/cadences/{project}/{slug}`, or
`/p/{project}/gardening/cadences/{slug}`: whether it is enabled or retired, its rhythm — its cron and zone, then its
spacing and what it counts from, as in `0 20 * * * America/Chicago, at least 10 days apart from started` — its next
moment, what needs attention, and, in its own Chores panel, each chore — the routine it runs, linked, the scopes it runs
over, its mode, whether it promotes — with a table of its errands: the scope, the errand's state and why it is stopped,
its last run, linked to that run, and when it is next due. The detail's actions are **Edit**, **Retire** or
**Re-enable**, and each chore's **Edit** and **Remove**; editing opens a dialog, and retiring, re-enabling and removing
a chore ask first. A chore's edit dialog chooses its scopes as the routine's default, all of the routine's scopes, or
the scopes picked from a list. Each edit carries the revision the detail read, and a retire or re-enable the revision
read when its confirmation opened, so one made against a cadence someone else has since changed is refused and says so
rather than overwriting it.

A scope's detail edits its description, and retires and re-enables the scope, the same way: the edit carries the
revision read when its dialog opened, and a retire or re-enable the revision read when its confirmation opened, so one
made against a scope someone else has since changed is refused and says so rather than overwriting it.

A routine's detail shows its graph, linked, and its default urgency, and edits both in one dialog opened from **Edit**;
it also retires and re-enables the routine. Each carries the revision the detail read when the edit or the confirmation
opened, so one made against a routine someone else has since changed is refused and says so rather than overwriting it.
A routine the hub serves no revision for offers no edit. Routines are created through `winter hub routine create`, not
on the board. The board's dialogs close through **Cancel** or Escape; a click outside one leaves it open, so a half-made
edit is not lost.

A routine's detail names what keeps it under **Kept by**: each chore that runs it on an enabled cadence of its project,
with the cadence linked, the chore's key and its next moment. A routine no cadence keeps reads "No cadence keeps it — it
runs when started." and its row in the routines list reads `manual` rather than `cadence`.

## The Events tab

Events shows compact cards beneath severity, runner and chunk filters. Clicking a card opens its detail page; its Back
link preserves the filters and project lens. Runner links open Fleet and chunk links open Board independently of the
card. Details are available only while the event is in the current bounded feed; otherwise the page says it is
unavailable.

## Fleet host links

A host's URL is a navigation hint, not a reachability verdict. Fleet selects the first reported HTTP or HTTPS URL whose
hostname matches the browser's hostname, ignoring port, without contacting candidate URLs. With no match, it shows a
dash. Mobile runner cards open their details; Pause and Resume remain separate controls.

## Who sees Setup and Settings

Every signed-in user sees Settings and its Account tab. The other Settings tabs and the Setup entry follow the caller's
permissions in the selected tenant:

- **Settings → Members** needs `user:manage` and a configured login; under `auth.mode = "none"` there are no members to
  manage, so the tab is hidden.
- **Settings → Hub settings** needs `settings:admin`.
- **Setup** appears in the sidebar and the phone menu when either of those holds.

`config:edit`, `project:edit`, or `link:edit` alone does not show the Setup entry, although the Setup pages still load
at their `/setup/…` address and offer each write to its verb's holder on a desktop: a project to `project:edit`, a
project's links and its landing order to `link:edit`, and the rest to `config:edit`. The board shows a project's
workspace checks and its links' checks but offers no write to them.

## On a phone

On a phone the hub's tabs sit at the foot of the screen as Board, Delivery, Fleet, Gardening and Events; on a desktop a
sidebar lists Board, Delivery, Fleet, Graphs, Gardening, Events and Setup, with Settings pinned at its foot, and holds
the tenant and project switchers; Ctrl+[ collapses it to a rail. The title bar names the project lens — tapping it opens
a picker listing All projects and each project — and today's spend. Its menu opens Settings, on the Account tab, and,
for a user [allowed into it](#who-sees-setup-and-settings), Setup, and, for a member of more than one tenant, Switch
tenant. The mobile board counts and lists the server-selected done chunks, including the newest floor as well as those
inside the window ([observability.md](./observability.md#list-pagination)), each with when it finished and how long ago.
The mobile Delivery tab shows the same chunks as cards, with filters for still to land and finished; a partly landed
card reads `partly landed 2 of 3` while it delivers, followed by its remaining repository's place in line or bounce, and
`ended, landed 1 of 2` alone once it ended; a card that ended with nothing landed reads `ended`. Tapping one opens that
chunk's delivery on a screen of its own.

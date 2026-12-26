# CI

The policy behind CI — the branch and release model, one repo one wheel, the five test tiers — is owned by
blizzard-context's
[`verification/blizzard.md`](https://github.com/c5xlabs/winter-fleet-context/blob/master/verification/blizzard.md); this
file is the in-repo operator reference for running it.

## The merge gate

[`.github/workflows/gate.yml`](../.github/workflows/gate.yml) is the reusable (`workflow_call`) merge gate, called by
every trigger workflow: ruff format+check, the `blizzard:import-boundaries` Ruff import ban
(`contracts/import-boundaries/`), pyright, the `blizzard:structural-gate` ast-grep scan (`contracts/ast-grep/`), pytest
(unit + component), compatibility against the supported releases (`gate / compatibility against supported releases`,
every trigger but a tag — see below), six checks sharing one job,
`gate / spec drift + change notes + flag lifecycle + dprint` — full Fleet client acceptance, OpenAPI spec drift,
contract document drift, the change notes under `changes/` (`check` on every trigger and `owed` on pull requests — see
below), flag lifecycle (PR-only), and the `dprint check` Markdown format (`blizzard:markdown-format`), each a step of
its own that still runs when an earlier one fails — the Playwright package's static checks (`gate / playwright static`,
`mise run playwright-check`: `tsc`, eslint with the bans a service spec keeps, and a regenerate-and-diff of the
committed wire types; no daemon starts), the `web/` frontend checks (eslint, vitest, structural gate, bundle
composition, story render, generated-client drift), and the Vale prose lint
(`gate / process-reference and change-history lint`, `styles/Blizzard/ProcessReference.yml`,
`styles/Blizzard/ChangeHistory.yml`, `styles/Blizzard/VariantHolder.yml`, `styles/Blizzard/ShortFormPointer.yml`,
`styles/Blizzard/RouteClause.yml` and `styles/Blizzard/UiSurface.yml` against `.vale.ini`). The
`mise run process-ref-lint` command covers Markdown, configured Python and `src/` YAML, and web TypeScript/CSS, then
runs `tests/component/test_route_clause_rule.py`, which holds `RouteClause` to `src/winter_fleet/hub/cli/` and
`src/winter_fleet/runner/cli/`, and `tests/component/test_ui_surface_rule.py`, which holds `UiSurface` to
`src/winter_fleet/{wire,foundation,auth_core}`; both fail, rather than skips, when Vale is absent; generated API clients
are excluded and `.html` templates are outside Vale's configured extensions. The change-history rule flags the
change-history phrases its own token list names, which is the one statement of what it catches. Every gate check is
seams-mocked and token-free, needing no real forge, no tokens, and no network beyond package installs and the sibling
checkouts the restatement sweep reads. `gate / playwright static` is a required check of its own; an operator adds it to
branch protection once the job exists on `master`.

`gate / restatement sweep (blizzard:restatement-sweep)` runs `mise run restatement-check`, the one-home census, over
`blizzard`, `blizzard-mock` and `blizzard-context` checked out side by side. Both siblings resolve through
[`resolve-mock-ref`](../.github/actions/resolve-mock-ref/action.yml), which owns the ref rule. blizzard-context's own
gate runs the same sweep. The job runs on the hotfix lane and is skipped on a tag and on a pull request into
`release/*`, since blizzard-context has no release lines or tags. It is a required check in both repositories; an
operator adds it to each one's branch protection once the job exists on that `master`.

The pytest tier runs as six parallel shard jobs. The service tier below runs three Python shards and six Playwright
shards. `BLIZZARD_TEST_SHARD=<index>/<count>` (`tests/support/suite_plugin.py`) keeps one disjoint slice of the suite,
so the shards together run every test exactly once. Each slice is the greedy placement of the suite's units by their
measured weight, §Shard weights below. `BLIZZARD_TEST_SHARD_BY` names the unit: `test`, the default, collects every
module and places each test; `file` places the test modules a walk of the run's collection roots finds, then skips,
before import, every module another shard owns, so a shard pays to import only its own modules. A module the walk does
not find keeps a stable-hash owner. The pytest tier splits by `file`, across its many modules; the service tier's Python
half splits by `test`, since a few of its modules hold most of its tests. The Playwright pool's unit is the (project,
spec file) pair, run through `mise run playwright-shard`, never Playwright's own `--shard`. Each service Playwright
shard runs one worker so independent daemon stacks do not compete for the same runner's CPU. A test that carries no tier
marker fails collection in whichever shard collects it. A `*-result` job reports each sharded tier under its single
check name — `gate / pytest (unit + component)`, `upper-tiers / service tier (blizzard:service-test)` — so a
required-check list names the tier, not its shard count. The runner refusal aggregate coverage census
(`tests.support.aggregate_census`) runs its own dynamic observations and consumes no shard output, so it is a
`refusal-census` job that starts with the shards; the `*-result` job joins the shards and the census and succeeds only
when every input reports `success`, so a failed, cancelled, or skipped input fails the required check. Before the split
the census ran inside the result job after the slowest shard: on push run 43753786351 its command took 251s and the
result job 276s. After it, the census overlaps the shards, and the result job only joins. The census adds one runner to
the gate's concurrent jobs, which can queue the full gate when runners are scarce. With `BLIZZARD_TEST_SHARD` unset the
whole suite runs, and a `BLIZZARD_TEST_SHARD_BY` other than `test` or `file` is a usage error; the local commands below
run unsharded.

`mise run check:build` ([`scripts/check-build.sh`](../scripts/check-build.sh)) runs the gate's quick static checks in
about a minute and prints the command that fixes each failure. Run it after committing and before verifying a change. It
leaves out pyright, the tests, the drift checks and the sweep over the sibling repositories.

`mise run gate` ([`scripts/ci-gate.sh`](../scripts/ci-gate.sh)) reproduces the whole merge gate in one command before
pushing. Its restatement sweep reads the sibling `../blizzard-context` and `../blizzard-mock` checkouts, so both must be
present, as a feature env supplies them. The gate's exact individual commands:

Pyright checks repository-owned Python in strict mode, including root scripts and colocated migration tests; dependency,
cache, dot-directory and generated build output are excluded. The structural gate applies the suppression rule across
the same owned scope. Pyright's configured check also rejects an inert `# type: ignore` or `# pyright: ignore` comment
across that same scope.

```bash
uv sync
uv run ruff format --check .
uv run ruff check .
mise run import-boundaries
uv run pyright
mise run process-ref-lint
mise run structural-gate
mise run restatement-check
uv run pytest -n auto
uv run winter-fleet-export-openapi --out-dir openapi && git diff --exit-code -- openapi/
uv run winter-fleet-export-contracts --out-dir contracts && git diff --exit-code -- contracts/ && test -z "$(git ls-files --others --exclude-standard -- contracts/)"
uv run winter-fleet-compat --commits origin/master..HEAD
uv run winter-fleet-change-notes check
uv run winter-fleet-change-notes owed --against origin/master
uv run winter-fleet-flag-lifecycle pr
cd web && npm ci && npm run lint && npm run test && npm run structural-gate && npm run bundle-check && npm run story-render && npm run generate:client && cd .. && git diff --exit-code -- web/
```

These commands call the tools directly and always run in full. The Mise tasks `typecheck`, `web-lint` and `web-test`
skip when they last passed and none of their `sources` has changed since: the files the check reads, including the
`contracts/` documents the web specs import, its lockfile, its settings and `mise.toml`. Each run removes its pass stamp
under `.task-passes/` and writes it only on success, so a failed check runs again even after a source is deleted.
`mise run --force <task>` runs one anyway. `web-build` depends on `web-generate-client`, which depends on
`export-openapi`; all three declare no `sources` and run every time, so both apps build from the API the code serves.
When the API has changed, `web-build` rewrites the committed documents under `openapi/` and the generated clients under
`web/`; commit them with the change. `tests/guards/test_mise_task_sources.py` holds the chain and the source sets.

`blizzard:compat` (`src/winter_fleet/tools/compat/`) holds `HEAD`'s committed surface documents to the supported
releases `docs/versioning.md` defines — `bzh:released-surface-additive` owns what counts as breaking. The `gate.yml` job
runs on every trigger but a tag, with full history, over the event's own range: a pull request's base and head, a push's
`before` and `sha`, and `--line` when the target is a `release/*` branch. A finding the range's base already carries is
reported as inherited and does not fail; a new one fails unless a `!`-marked commit in the range acknowledges it and the
release's baseline marked it deprecated or, with `opening` set in the window, an added breaking change note declares it,
or unless an entry in `contracts/compat/allowances.toml` admits it — that file's README owns when one does.
`mise run compat` reproduces it locally against `origin/master`; `--json` prints every finding with its verdict.

`--tag X.Y.P` judges `HEAD` as that release. A patch, its candidates included, inherits each finding `vX.Y.0` already
carries against a release of an earlier line, matched on surface, `where` and reason. It is printed as `[inherited]` and
stays in `compat-breaks.json`; any other break fails the patch unless an allowance admits it.

`winter-fleet-change-notes check` (`src/winter_fleet/tools/change_notes/`) fails on a file under `changes/` that breaks
the format [`changes/README.md`](../changes/README.md) documents, naming the file and the rule for every failure. The
`gate.yml` job runs it on every trigger. On a pull request the job then runs
`winter-fleet-change-notes owed --against
origin/<base branch>`, which fails when the commits since the merge-base owe a
change note they do not add — a changed contract document, a `!` commit and a breaking note owing each other, a released
note touched; changes/README.md §When a note is owed has the rules. A push has already been judged and runs only
`check`. `mise run change-notes` reproduces both locally, `owed` against `origin/master`.

The flag lifecycle step runs only on pull requests with a full tag history. It parses HEAD and the registries at valid
release tags, reports each flag's release-derived lifetime and rule-labelled findings, and fails on lifecycle
violations. It runs in `cut` mode on a release-cut pull request — detected by `scripts/release-cut-in-range.sh` over the
pull request's base and head, the detector the upgrade rehearsal uses — and in `pr` mode otherwise, passing `--base` the
base SHA. Three rules read the supported releases from `winter-fleet-compat releases --json`, failing the check by name
when that call fails: `tombstone-removable` (a `NOTE`, never failing) names a `[retired]` entry no supported release
holds live; `tombstone-removed` fails when a name a supported release holds live is in neither HEAD's live nor retired
flags; and `flip-without-note` (`pr` mode only) fails a flag turned from `off` to `on` against `--base` when no
`changes/unreleased/` note at HEAD names it. `mise run flag-lifecycle` runs `pr` mode with `--base origin/master`; pass
`cut` or `tag` to apply the stricter due-flag policy when checking a release cut or tag.

## Shard weights

`tests/shard-weights.json` is the inventory the shard placement reads. `mise run shard-weights-refresh` generates it
(`tests/support/shard_weights.py`); never edit it by hand. It holds every suite CI runs, as the module's suite registry
declares them. A suite has either a measured duration and weight per entry or a `missing` reason. A completeness guard
fails when a workflow job runs a suite the registry does not name.

**Identities.** A pytest case is its nodeid. A Playwright case is
`<project> › <spec file relative to tests/> › <title path>`, with an ordinal suffix only where one file repeats a title
path. A unit suite — a smoke, the census, a web test run — is one entry under its suite id.

**Fibonacci rounding.** Each measured duration in seconds rounds to the nearest Fibonacci number (1, 2, 3, 5, 8, …); a
tie rounds up and anything under 1 weighs 1. Rounding keeps run-to-run noise from reshuffling the placement.

**Placement.** A unit's weight is the sum of its cases' weights. Units are placed heaviest first, each onto the lightest
shard, ties broken by identity and lowest shard index, so every process computing the placement agrees. The placement
covers the cases the run discovers, never the inventory's keys, so a stale entry can neither add nor suppress a test.

**Fallback.** A case the inventory does not hold weighs its suite's fallback: the rounded median of the suite's measured
durations, never zero. Each shard reports the units that weighed the fallback — pytest in a
`shard placement: <n> unmeasured unit(s) weighed the fallback` terminal section, Playwright as
`plan-playwright: <n> unit(s) hold unmeasured tests` in the job log — so a stale inventory shows. A Playwright test
whose last result is not `passed`, such as a `test.fail` expected failure, is never measured and always weighs the
fallback.

**Refreshing.** `mise run shard-weights-refresh -- --evidence <dir>` rebuilds the inventory from a local evidence
directory; `mise run shard-weights-refresh -- --run <id>` fetches a CI run's job records and timing artifacts with `gh`
and rebuilds from them. The evidence file names are:

- `timings-<suite>[-<n>].json` — the pytest recorder's `{nodeid: seconds}`, written when `BLIZZARD_TEST_TIMINGS` names
  the file
- `report-<suite>[-<n>].json` — a Playwright JSON report
- `units.json` — `{suite id: wall seconds}` for locally measured unit suites
- `jobs*.json` — `gh run view --json jobs`, which weighs a unit suite whose CI job runs only that suite

A suite the evidence does not measure keeps its previous inventory and is reported unmeasured; an entry the new
measurement no longer holds is reported stale and dropped. A sharded suite whose evidence lacks a shard's file (a failed
shard uploads none) is reported incomplete and keeps its previous entries. Commit the regenerated file.

**CI evidence.** The gate pytest shards, the service pytest shards, the service Playwright shards, the store baseline
and the migration proof upload `timings-*` artifacts on success only. The migration artifact holds one timing file per
pass. A failed or cancelled job's timings are never kept. The service Playwright step's local command is
`mise run playwright-shard -- <project flags> --shard=<index>/<count>` (`scripts/playwright-shard.sh`): it lists the
suite, plans that shard's units by the inventory, and runs them with `--test-list`. A shard the plan leaves empty exits
0 without starting Playwright. Each shard still runs the setup/teardown dependency projects its units need.

### Measurement record

The committed inventory was seeded from local evidence, then refreshed from the CI timings of green `master` push run
48425632492 with `mise run shard-weights-refresh -- --run 48425632492`, covering the gate pytest, service pytest and
service Playwright shards. Before that refresh the gate's pytest shards ran from 519 s to 748 s of pytest wall time, 228
s apart; the post-refresh spread is measured by the next push run. The isolation cross-check legs and the rehearsal legs
stay `missing` until a run measures them.

Local figures were taken on a 20-core machine shared with other feature environments, under varying load. **Local
seconds are not comparable to CI seconds**: compare the spread within one side, not absolute values across sides. CI
figures are GitHub `ubuntu-latest` job seconds, which include checkout, setup and install; local figures are
test-command wall time only.

Test counts, local unsharded run against the sum of the local after-shards:

| Pool                       | Before (unsharded)        | After (summed shards)     |
| -------------------------- | ------------------------- | ------------------------- |
| gate pytest                | 22717 (22472 + 245 skips) | 22717 (22472 + 245 skips) |
| service pytest             | 115                       | 115                       |
| service Playwright (tests) | 727                       | 727                       |

The shards' sets are disjoint and their union equals the unsharded set. Service Playwright's raw totals differ, 737
unsharded against 759 summed, only because each shard re-runs the setup/teardown projects it needs.

Predicted per-shard weight from the seeded inventory, new placement against the stable hash of the same units:

| Pool                  | New placement                | Stable hash                        | Max new | Max hash |
| --------------------- | ---------------------------- | ---------------------------------- | ------: | -------: |
| gate pytest (6, file) | 5242 ×6                      | 5162, 5055, 5184, 5477, 5044, 5530 |    5242 |     5530 |
| service pytest (3)    | 226 ×3                       | 237, 185, 256                      |     226 |      256 |
| service Playwright    | 892, 892, 892, 892, 891, 891 | 440, 1403, 273, 1780, 756, 698     |     892 |     1780 |

The service Playwright hash column is a stand-in: before this placement the pool used Playwright's own `--shard`, not a
hash of (project, spec file) units.

Per-shard seconds, CI before (run 43753786351) and local after (the new placement, every shard run sequentially):

| Pool               | Configuration                                  | Per-shard seconds (1..n)     | Slowest shard |
| ------------------ | ---------------------------------------------- | ---------------------------- | ------------: |
| gate pytest        | CI before, `-n auto` (4 workers)               | 476, 677, 404, 510, 385, 660 |    677 (2) CI |
| gate pytest        | local after, `-n 4`                            | 429, 573, 486, 416, 549, 538 | 573 (2) local |
| service pytest     | CI before, `-n auto`                           | 117, 128, 160                |    160 (3) CI |
| service pytest     | local after, `-n 4`                            | 134, 98, 76                  | 134 (1) local |
| service Playwright | CI before, `CI=1` (2 workers), `--shard`       | 313, 915, 913, 305, 312, 178 |    915 (2) CI |
| service Playwright | local after, `CI=1` (2 workers), `--test-list` | 420, 381, 328, 361, 410, 460 | 460 (6) local |

Slowest-to-fastest spread: gate pytest 1.76 CI before, 1.38 local after; service Playwright 5.14 CI before, 1.40 local
after; service pytest 1.37 CI before, 1.78 local after. Service pytest's predicted weights are equal, yet its local
shard 1 ran 134s against 76–98s; with 115 coarsely weighted tests, rounding and host noise dominate at that scale.

## The upper tiers

[`.github/workflows/upper-tiers.yml`](../.github/workflows/upper-tiers.yml) is reusable (`workflow_call`) and runs the
service tier (`blizzard:service-test`) and the kill-9 crash sweep (`blizzard:crash-sweep`) over a two-repo checkout of
`blizzard` + `blizzard-mock`; `pr.yml`, `push.yml` and `release.yml` all call it. Three inputs choose the shape. With
`full_suite: true` it also runs the UI tier (`blizzard:ui`), the acceptance journey (`blizzard:journey`), the
real-browser shell sweep (`web:shell-sweep`), and the hub image and reference compose smokes (`blizzard:image-smoke`,
`blizzard:compose-smoke`) as parallel jobs; `crash_sweep_ci: "1"` runs the sweep's bounded profile and an empty value
the full one. `pr.yml` and `release.yml` pass `full_suite: true` and the full sweep; `push.yml` keeps the service tier
and the bounded sweep, since the `edge` channel is not held behind the full suite. `lint_only: true`, which only
`pr.yml` sets, on the hotfix lane below, skips every upper tier. The two smokes build their own wheel and need only
docker, compose v2, node and uv, not the mock; the shell sweep needs only node and Chromium. A leading `mock-ref` job
resolves the mock once, and every tier checks out that commit. The resolution — which mock tag or branch a tag run, a
release-line pull request, and a `master` run each prove against, and when it fails — is owned by
[`.github/actions/resolve-mock-ref/`](../.github/actions/resolve-mock-ref/action.yml) and its script, which
`release.yml`'s tier jobs resolve through too. The tiers are winter-free: their runners use the built-in `basic`
provider over a fixture of bare `file://` origins, minted with no winter source. Every checkout in a job that runs tests
sets `persist-credentials: false`; `tests/guards/test_winter_free_ci.py` pins both.

Store-migration tests live beside their revisions, in `src/winter_fleet/{hub,runner}/store/migrations/tests/`. Those
whose revision is more than 30 days old report as skips in `uv run pytest -n auto`; set
`BLIZZARD_RUN_RETIRED_MIGRATION_TESTS=1` to run them (`bzh:colocated-migration-tests` in blizzard-context's tier rules).

Locally the mock-backed tiers need the sibling `blizzard-mock` worktree provisioned (`winter provision <env>`), and the
Rust toolchain: their workers run this tree's `winter-runner`, which the `mise` tasks build first and a direct `pytest`
or `playwright` command needs built with `mise run worker-client`. One task reproduces the unconditional pull-request
tiers: `mise run gate-full` (`blizzard:gate-full`) runs the merge gate, then `service-test`, the full `crash-sweep`,
`ui`, `journey`, `image-smoke`, `compose-smoke` and `web-shell-sweep` serially, since the smokes bind fixed ports. A red
tier does not stop the later ones; it ends with a per-tier verdict and exits non-zero on any red. Run the conditional
checks separately when applicable: `mise run store-baseline` for store revisions and `mise run rehearsal` for a release
cut (both need `gh` and Postgres), and `mise run postgres-migration-fixtures` for a migration-relevant path (needs
Postgres).

Individual commands include `mise run service-test` (`BLIZZARD_SERVICE=1 uv run pytest -n auto tests/service/`) and
`mise run crash-sweep-ci` for the bounded profile `push.yml` runs. The `ui`, `journey`, `image-smoke`, `compose-smoke`
and `web-shell-sweep` tasks can also run alone.

The service tier's Playwright half requires the pinned `otelcol-contrib` for its collector trace tests. Run it locally
with
`mise run playwright -- --project='service-*' --project=harness --project=harness-auth --project=harness-runner --project=harness-actions`;
mise installs the collector on first use. CI caches and installs the same tool for each Playwright shard.

**Wall-clock time.** The jobs run in parallel, so a pull request takes as long as its slowest job: the merge gate's
pytest shards. On the `v0.2.0` tag run those took about 1000s, the full crash sweep 837s, and the service tier 613s.
Measured locally, the journey, a Playwright project, takes about 70s and each smoke about 80s on a warm docker cache, so
none adds to the critical path. A release cut adds the upgrade rehearsal after its wheel build.

The winter binding's own tests are the `winter-binding` tier (`mise run winter-binding`, gated on
`BLIZZARD_WINTER_BINDING=1`): local-only and never in CI. The `winter` provider runs against a winter source found via
`BLIZZARD_MOCK_WINTER_SOURCE` or the enclosing winter workspace, and `winter-workspace` against the installed Rust CLI
version `BLIZZARD_MOCK_WORKSPACE_VERSION` names, or the one `winter current` selects. A provider whose CLI is missing
skips.

### Fleet-port timing

Each Playwright service shard has a 30-minute step timeout; the shard counts and their placement are owned by §The merge
gate and §Shard weights, and the measurements below predate the weighted placement. The former prospective estimate was
1263s serial for fleet default, plus 243s for trace companions, and about 971s for a pessimistic ordinary service shard.
Those estimates covered more than the six newly ported specs and are not comparable directly to the following local
subset. The eight traced fleet scenario ports run in `service-fleet/`, with migration's browser half in `ui/`. An
earlier three-shard local CI-shaped run (`CI=1`, two workers, service and harness projects) passed in 9.3, 7.7, and 3.5
minutes; the full service project passed in 17.2 minutes and UI in 3.3 minutes. A later four-shard local run is recorded
below. These are local durations; CI runs when a PR is open at delivery, and its timings are the authoritative ones. The
merge gate's slowest pytest shard was about 20 minutes at preflight, and every measured service shard remains below it
and the timeout.

Final runner-tier measurement, with the Python original of every runner-tier test ported and `tests/service/` holding
only the pytest half. A full `mise run playwright -- --project='service-*'` run, 10 workers on a 20-thread local machine
with no CPU pinning, passed all 220 tests in 337s wall time. The runner project's 85 tests sum to 1052s serially and the
fleet project's 39 tests to 880s. The fleet-auth project's 3 tests sum to 63s. Each runner and fleet test starts its own
runner host, so the dedicated-host count is at most 127, at the spike's median of about 6.6s per host from init to
healthy (the spike's figure; the run's own fixture timings do not report it). The pytest half, `mise run service-test`,
ran 71 tests across 4 xdist workers in 97s. The gate's slowest job is the figure these are measured against.

Measured port times, from the build's own Playwright run:

| Port                                      | Project | Measured serial time |
| ----------------------------------------- | ------- | -------------------- |
| `tests/ui/event-log.spec.ts`              | UI      | 49s                  |
| `tests/ui/migration.spec.ts`              | UI      | 3s                   |
| `tests/ui/auth/login-session.spec.ts`     | UI auth | 13s                  |
| `tests/ui/auth/runner-federation.spec.ts` | UI auth | 60s                  |

UI auth totals 73s and the UI default project 52s, so no project nears the 30-minute step.

Each landed board port records its spec's time below. The measured time is the spec's local `--workers=1` run.

| Ported spec                                     | Project    | Measured |
| ----------------------------------------------- | ---------- | -------- |
| `tests/ui/project-lens.spec.ts`                 | UI default | 1.5s     |
| `tests/ui/actions/gardening-run-dialog.spec.ts` | UI actions | 1.2s     |
| `tests/ui/transcript-tab.spec.ts`               | UI default | 1.5s     |
| `tests/ui/triage-history.spec.ts`               | UI default | 2.0s     |
| `tests/ui/board-cost-live.spec.ts`              | UI default | 6.3s     |
| `tests/ui/glance-board.spec.ts`                 | UI default | 12.8s    |
| `tests/ui/graphs-diagram.spec.ts`               | UI default | 4.0s     |
| `tests/ui/runner-panel-live.spec.ts`            | UI default | 8.1s     |
| `tests/ui/board-browser.spec.ts`                | UI default | 32.2s    |

On 2026-10-30,
`mise run playwright -- --project=service-fleet basic-workspace.spec.ts checks-gate.spec.ts delivery-pr-ci.spec.ts post-merge-node.spec.ts runner-serves-default.spec.ts spike-terminal.spec.ts`
completed in 89.28s wall time locally: 22 cases plus setup and teardown, with 10 workers. Other verification was running
concurrently. With `CI=1`, two workers and the workflow's project selection, the four complete local shards of the then
four-shard split took 438.49s (125 tests), 687.78s (121 tests), 282.76s (123 tests), and 176.51s (117 tests),
respectively. Shard 3 had one fresh-hub connection drop on its first run; that traced case passed alone and the full
shard passed on rerun. These are local measurements, not CI job timings. The slowest local shard remains below the
former 971s pessimistic estimate and the 30-minute CI step limit; CI timings remain the measure of actual gate balance.

The same local `CI=1` shard-2 run reported the elapsed case times for each ported file, excluding shared setup and
teardown. These per-file sums measure runner time rather than shard wall time because two workers overlap cases:

| Fleet spec                      | Cases (including trace) | Sum of case times |
| ------------------------------- | ----------------------- | ----------------- |
| `basic-workspace.spec.ts`       | 1                       | 18.2s             |
| `checks-gate.spec.ts`           | 2                       | 33.0s             |
| `post-merge-node.spec.ts`       | 1                       | 12.8s             |
| `runner-serves-default.spec.ts` | 1                       | 6.4s              |
| `spike-terminal.spec.ts`        | 1                       | 12.4s             |
| `delivery-pr-ci.spec.ts`        | 16                      | 266.1s            |

Each file's observed cost fitted that four-shard split; the complete shard-2 wall time was 687.78s against the
prospective 971s budget. GitHub Actions timing remains to be measured on an actual CI run.

## The upgrade rehearsal

[`.github/workflows/rehearsal.yml`](../.github/workflows/rehearsal.yml) is reusable (`workflow_call`) and runs the
upgrade rehearsal (`blizzard:rehearsal`): each supported release's own published wheel seeds a hub and a runner host,
the hub and then the runner are upgraded to a candidate wheel the caller names, and both stores are walked down to the
release and forward again. `push.yml` calls it on every `master` push with the dev-build wheel, and `release.yml` on
every `-rc.` tag with the wheel it is about to release; `pr.yml` calls it on a release cut's pull request, with a wheel
built from the pull request's head. A leading `releases` job lists the supported set with
`winter-fleet-compat releases --json`, leaving a tag run's own tag out with `--tag` and any tag with no published GitHub
Release — a candidate whose release run went red has no wheel to upgrade from — and each release runs as two legs,
SQLite and Postgres, against a `postgres:16` service. With no supported release, one leg reports that there is nothing
to rehearse and passes. Each leg checks the mock out at the release's own tag where the mock carries one, else at
`master`, through `resolve-mock-ref`'s `baseline` input, to seed the release and drive its runner's worker. The mock
forge runs from a second checkout, the run's own mock that every other tier uses: it stands in for GitHub, whose API the
candidate hub reads as it is today, not as it was at the release (`BLIZZARD_REHEARSAL_FORGE_BIN`). The same checkout
drives the candidate runner's worker, which asks the harness CLI for what the release's mock may not answer. That worker
runs the `winter runner` client each leg builds from the checked-out tree. A failed leg uploads its daemons' logs as
`rehearsal-logs-<release>-<backend>`.

A release cut is a pull request with a commit carrying a `Release-Cut:` trailer, which
[`scripts/release-cut-in-range.sh`](../scripts/release-cut-in-range.sh) reads with the same
[`scripts/trailers.sh`](../scripts/trailers.sh) helper `line-provenance` uses. On a cut, `cut-wheel` builds the head's
wheel and requirements unstamped, so they carry the cut's `pyproject.toml` version, and `rehearsal` upgrades each
supported release to it. The always-running `rehearsal-result` job (`upgrade rehearsal (release cut)`) is the required
check: it passes when the rehearsal passed, or when the pull request is not a cut and the rehearsal was skipped.

Locally the same tier is `mise run rehearsal`, which builds a candidate unless `BLIZZARD_REHEARSAL_CANDIDATE` names one;
set `BLIZZARD_REHEARSAL_PG_URL` to a Postgres server to run the Postgres backend too.

## The store baseline

[`.github/workflows/store-baseline.yml`](../.github/workflows/store-baseline.yml) is reusable (`workflow_call`) and runs
the store baseline proof (`blizzard:store-baseline`): once a fold has replaced a store's migration history with one
baseline revision, the proof builds the store that baseline builds alone and the store the floor release's own published
wheel builds from its history, and fails on any difference in schema or rows. It runs for the hub on SQLite and Postgres
and for the runner on SQLite and Postgres, against a `postgres:16` service. The runner's history cannot reach head on
Postgres from an empty store, so that leg holds the baseline's Postgres store to the floor's committed
`contracts/store/runner.json` and its rows to the history's SQLite rows. Until a tree declares a `BASELINE_FLOOR` the
proof skips and says so, which is every run before the first fold.

`pr.yml` calls it when the pull request changes either store's `versions/` directory; a `versions-changed` job makes
that check, so no other `pr.yml` job is gated on the paths. `release.yml` calls it on a candidate (`-rc.`) or patch tag
and skips it on a stable promotion `vX.Y.0`, whose tree is its last candidate's; `build` waits on it and runs past it
when skipped. On a pull request the always-running `store-baseline-result` job
(`store baseline
(blizzard:store-baseline)`) is the required branch-protection check. It answers for this proof and for
the migration tests (§Migration fixtures), judged by
[`scripts/conditional-proof-result.sh`](../scripts/conditional-proof-result.sh): each passes when it passed, or when its
detection job found nothing it covers and it was skipped.

Locally the same tier is `mise run store-baseline`; set `BLIZZARD_STORE_BASELINE_PG_URL` to a Postgres server to run the
Postgres legs, and give `gh` a token (`GH_TOKEN`, plus `GH_REPO` outside a GitHub checkout) to download the floor's
wheel.

## The Postgres concurrency proofs

[`.github/workflows/postgres-uow-concurrency.yml`](../.github/workflows/postgres-uow-concurrency.yml) runs two proofs
against one `postgres:16` service, daily and on demand (`workflow_dispatch`). SQLite's single writer lock serializes
every writer, so only Postgres can show whether the locks hold. A failing case exits non-zero and fails the run, and the
runner proof runs even when the hub proof fails. The workflow is never called by another workflow and never runs on a
pull request or a `master` push.

`scripts/check_hub_uow_postgres.py` (`blizzard:postgres-uow-concurrency`) races pairs of hub writers on a scratch
database, then on a second database migrated to head, with foreign keys enforced, runs a scoped write against a tenant's
close in both orders, two closes of the last two open tenants, the drain of a tenant with a row in every table it owns,
keyed locks of different keys, and egress cursor serialization for a pass followed by a reset and for queued resets,
including stale pass rejection. There it also overlaps pairs of the hub's own writes and holds each pair to one outcome:
a claim against a delivery submission's target capture, two adoptions of one runner, two adds of one host name, two
pushes of one host's usage facts, an ingest against an unlink of its source, two base-branch edits of one link, one
decision submitted twice, a question against a stop, and slug moves of projects and work sources. A pair ordered by a
narrower lock than the tenant's row runs a second time on that lock alone.

`scripts/check_runner_uow_postgres.py` (`blizzard:postgres-runner-uow-concurrency`) gives each case its own runner store
migrated to head and races, one connection per thread: the lease, hosting and key locks, overlapping lock sets named in
different orders, the runner settings compare-and-set and its rollback, the first host settings write and host record
create, attachment declaration against the judgement capture in both orders, an ask against the attempt close and a
takeover open against the capture in both orders, the drain's shell-mint disposition behind a lease writer, the graph
artifact, lease token and workspace prompt first writes, and the first allocation of the outbox and fact counters.

Locally, set `BLIZZARD_UOW_POSTGRES_URL` to a Postgres server whose user may create and drop databases and run
`uv run --extra postgres python scripts/check_hub_uow_postgres.py` or
`uv run --extra postgres python scripts/check_runner_uow_postgres.py`.

## Migration fixtures on SQLite and PostgreSQL

The `migrated_hub` and `runner_host` fixtures
([`tests/support/migrations/store_backends.py`](../tests/support/migrations/store_backends.py)) give a migration case
its own hub or runner store at a requested revision. `BLIZZARD_TEST_STORE_BACKEND` selects the backend. A test takes
SQLite when it is unset, so the gate and every plain run stay on SQLite. Of the workflows, only
`migration-backends.yml`, below, runs a PostgreSQL mode for these fixtures.

The rule for which backends a new migration case runs on is `bzh:colocated-migration-tests` in blizzard-context's tier
rules.

Start a disposable server, and point the fixtures at it (`docker` takes the same arguments):

```bash
podman run --rm -d --name blizzard-test-pg -e POSTGRES_PASSWORD=pg -p 127.0.0.1:55432:5432 docker.io/library/postgres:16
export BLIZZARD_TEST_POSTGRES_URL=postgresql://postgres:pg@127.0.0.1:55432/postgres
```

Run a module's cases in one mode. A colocated migration test whose revision has aged out of the default run needs
`BLIZZARD_RUN_RETIRED_MIGRATION_TESTS=1`:

```bash
# SQLite, the default
uv run pytest tests/component/test_store_backend_fixtures.py
# PostgreSQL only
BLIZZARD_TEST_STORE_BACKEND=postgres uv run --extra postgres pytest tests/component/test_store_backend_fixtures.py
# both, each case once per backend
BLIZZARD_TEST_STORE_BACKEND=both uv run --extra postgres pytest tests/component/test_store_backend_fixtures.py
```

Run the complete local proof with the server URL set:

```bash
mise run postgres-migration-fixtures
```

`blizzard:postgres-migration-fixtures` is
[`scripts/postgres-migration-fixtures.sh`](../scripts/postgres-migration-fixtures.sh), which runs with both backends and
retired revisions included. Its first pass (`census`) runs both shipped migration test trees with a census that
reconciles each collected case and backend execution, and tallies the passed cases per store and backend; its second
pass (`backends`) runs fixture-marked cases outside those trees. Both passes fail on skipped backend cases. Both passes
run even if the first fails; naming one as the script's argument runs it alone. The census requires the complete,
unfiltered trees; a focused module run is not a substitute. Set `PYTEST_XDIST_AUTO_NUM_WORKERS` to bound parallelism
when needed. The census can outlast ten minutes against a server with default settings on a busy host; a throwaway
server started with `-c fsync=off` after the image name is much faster.

**In CI.** [`.github/workflows/migration-backends.yml`](../.github/workflows/migration-backends.yml) runs the same two
passes, one to a step, against a `postgres:16` service. It writes the census tally to the job summary and uploads both
passes' timings on success. On pull requests the store baseline result job compares the completed migration job's
duration with the baseline in its summary. If the proof passes but its timing record is missing, the result job fails.
The proof runs:

- on a pull request that changes a path [`scripts/migration-paths-changed.sh`](../scripts/migration-paths-changed.sh)
  identifies. For changed `test_*.py`, `*_test.py` and `conftest.py` files, the detector checks both the file and its
  parent directories' `conftest.py` files for backend fixture names. The required
  `store baseline (blizzard:store-baseline)` check enforces it (§The store baseline); any other pull request starts no
  PostgreSQL service for it
- daily and on demand (`workflow_dispatch`), which catches drift from the broad files the script leaves out

Remove the server when done, which also discards any database an interrupted run left behind:

```bash
podman rm -f blizzard-test-pg
```

Each PostgreSQL store is a database of its own, created on the named server and dropped when its case ends, so the role
must be able to create and drop databases. A requested mode that cannot be had — an unknown value, no URL, no `psycopg`,
or a server that refuses — ends the session with a usage error. It never falls back to SQLite and never skips.

## The native client packages

[`.github/workflows/client-packages.yml`](../.github/workflows/client-packages.yml) builds the Fleet clients natively,
one job per target: `x86_64-unknown-linux-musl` on `ubuntu-24.04`, `aarch64-unknown-linux-musl` on `ubuntu-24.04-arm`,
`aarch64-apple-darwin` on `macos-15` and `x86_64-apple-darwin` on `macos-15-intel`. Each job runs
`scripts/fleet_release.py` `build`, `pack`, `smoke`, `formula` and `preflight` against the launcher pins in the root
`fleet-cli-release.toml`, checks the bundle again and uploads exactly its two archive pairs as
`fleet-clients-<run id>-<commit>-<version>-<target>`. A pull request that changes a packaging input — the workflow,
`release.yml`, `packaging/fleet/`, `fleet-cli-release.toml`, the `fleet_*.py` drivers, `LICENSE`, the Cargo files,
`rust-toolchain.toml`, `projects/`, `openapi/` or the embedded Runner prompt alone — rehearses the matrix for the
synthetic candidate `0.1.0-rc.1`; its `collect` job then requires all four targets to have succeeded and checks exactly
the eight pairs this run staged. The matrix never fails fast, nothing continues on error and every job holds
`contents: read` only, so a rehearsal never publishes. A rerun replaces a pull request's own artifacts and never anyone
else's. `release.yml` calls it as `clients` on every tag with the tag's version, which a job refuses when it differs
from the tag; `fleet-cli:release-evidence` in blizzard-context names what a run proves.

## Releasing the native clients

This section is the contract a tag whose tree carries a root `fleet-cli-release.toml`, a **marked** tag, is held to; a
tag without it, **unmarked**, keeps the release workflow of its own tree. The marker landed with the `release.yml` that
calls the native package workflow and runs the `client-install` jobs, so every tag cut from a tree carrying it is
marked; `tests/guards/test_fleet_launcher.py` refuses its removal, a change of its type and any second copy of the pins.

On a marked tag, `release.yml` runs:

1. `clients` — `client-packages.yml` for the tag's version, on every tag, a borrowed proof included.
2. `build` — only when `clients` and `wheel` succeeded and nothing it needs failed. Before the image push it downloads
   this run's four bundles to `$RUNNER_TEMP/incoming`, outside the image context, has `fleet_release.py collect` check
   exactly the eight pairs into `$RUNNER_TEMP/checked`, verifies the root pins' published evidence
   (`fleet_release.py launcher-pins`), renders the notes and, on a marked promotion, replaces them with the candidate's
   body (`winter-fleet-change-notes render --promote-from`). Immediately before the push it refuses a version an earlier
   attempt of the run may have pushed, and a release for the tag (`scripts/release_publication.py unpushed` and
   `unpublished`). After the push it copies the checked files into `inventory/` without overwriting and compares their
   bytes (`release_publication.py transfer`), runs `scripts/release-inventory.sh`, requires exactly the original files
   and the sixteen client files under `SHA256SUMS` (`release_publication.py inventory`) and only then attests them.
3. `publish` — the only `contents: write` job. It refuses any attempt but the one whose `build` pushed the image
   (`release_publication.py pushing-attempt`) and any release or draft for the tag its token can list, then makes the
   one `gh release create` call.
4. `verify` — refuses any attempt but the one that pushed, then runs `scripts/verify-release.sh`; on a marked promotion
   `RELEASE_NOTES_SHA256` holds the public body to the candidate digest `proof` recorded.
5. `client-install (<target>)` — four native jobs after a green `verify`, each refusing any attempt but the one that
   pushed, then installing both roles from the published release with `fleet_release.py install`, checked against this
   run's bundle for its target.

A failure in `build` after the push, or in `publish`, runs `scripts/release-image-spent.sh`, which reports the pushed
digest and every moved image tag as errors and in the job summary.

A marked tag's run must have, all on the one attempt whose `build` pushed the image:

- four successful native package jobs and a collection that checked exactly their eight archive pairs, with eight
  `loopback` install records for each of `paul-gross/blizzard` and `c5xlabs/winter-fleet` from their preflight;
- one published release carrying the original files and all sixteen client files, and a green `verify`;
- four successful `client-install (<target>)` jobs, each writing a `published` install record for both roles to its job
  summary, eight for the tagged repository in all.

An install record is the run URL, commit, version, target, role, launcher version, repository, mode, archive SHA-256 and
the direct and launched results. Each expected mode, repository, target and role has exactly one, and its run, commit,
version and digest match the run's own checked bundle. `blizzard:manual-release-verify` then runs the verifier once from
outside GitHub. A skipped, cancelled or failed leg, a missing record, a job from another attempt or artifacts from
another run is no evidence; promotion and the repository transfer both need the complete set.

Where a marked run fails decides what remains:

| Failure                                                                    | What it leaves and what follows                                                                                                                                                                                                                                                                              |
| -------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| A native job skipped, cancelled or failed, an incomplete collection or pin | Nothing is pushed or published. The failed job names the target and step. A transient failure, such as no machine for a client build, can be continued with "Re-run failed jobs"; a fix to the tree needs the next candidate.                                                                                |
| After the image push, before the release is published (image only)         | The image and its moved tags exist with no release. Treat the version as spent: note the digest and every moved tag, keep deployments pinned to the last verified digest, check floating tags before deploying again, and cut a new version or the next candidate. Never rerun publication or reuse the tag. |
| After publication, including a failed client install                       | The run is red; the tag and its immutable files stay. No promotion borrows it: supersede a failed candidate with the next candidate, and a failed stable with a new version.                                                                                                                                 |

When a rerun is allowed: only while nothing has been pushed, and only with "Re-run failed jobs" ("Re-run all jobs"
collides with the run's own artifacts). `build` pushes on a later attempt only when every earlier attempt's `build` was
skipped, never got a runner, or stopped with its push guard step failed, skipped or cancelled, and its token sees no
release for the tag; `publish` refuses a draft. A listing it cannot read completely, or a step state it cannot place,
refuses. Once an attempt's push guard has passed, whether the push then succeeded, failed or was cancelled, the version
is spent: no later attempt pushes or publishes it. `publish`, `verify` and `client-install` act only in the attempt
whose `build` pushed, so a rerun of any of them is refused, and an earlier green job a partial rerun reuses proves
nothing. The native jobs are never borrowed: a marked stable tag rebuilds and reinstalls its clients even when it
borrows its suite proof. `publish` cannot rule out a draft before it runs, and a draft it then finds is the image-only
case. A candidate that proved green but was never promoted blocks the repository transfer until it is promoted or set
aside for good. The first install from the moved repository without overrides belongs to its migration, not to any cut
before it.

## Trigger workflows

[`.github/workflows/pr.yml`](../.github/workflows/pr.yml) (PR to `master` or `release/**`) runs the gate plus the whole
suite as parallel real gate jobs, except on the hotfix lane below: the service tier, the full crash sweep, ui, the
journey, the shell sweep and the two smokes, and on a release cut the upgrade rehearsal. A pull request into a release
branch also runs `line-provenance`, which has [`scripts/check-line-provenance.sh`](../scripts/check-line-provenance.sh)
fail any commit the pull request adds that is not a cherry-pick of a commit on `master`, a `Line-only:` commit, or a
`Release-Cut:` commit. A push to a release branch runs nothing: `push.yml` is `master`'s alone. A pull request that
changes a store's `versions/` directory also runs the store baseline proof, and one that changes a migration-relevant
path runs the migration tests on both backends (§Migration fixtures). Two workflows run on a schedule and never on a
pull request or a `master` push: `isolation-cross-check` weekly, and `postgres-uow-concurrency` daily.
`migration-backends` runs daily too.

A pull request into `master` from a `hotfix/` branch of this repository — never a fork — is the operator's fast lane.
`pr.yml` sets `gate.yml` and `upper-tiers.yml`'s `lint_only` input, so of their jobs only
`gate / ruff + pyright + structural gate`, `gate / spec drift + change notes + flag lifecycle + dprint`,
`gate / process-reference and change-history lint` and `gate / restatement sweep (blizzard:restatement-sweep)` run. The
spec drift job (`repo-checks`) includes full Fleet acceptance even on hotfix PRs. Every other gate and upper-tier job,
including the crash sweep, is skipped by condition and still reports its check name, which passes its required check, so
one required set on `master` merges both lanes. The `pr.yml` jobs outside those workflows keep their own conditions: a
hotfix that changes a store revision still runs the store baseline, one that changes a migration-relevant path still
runs the migration tests, and one that cuts a release still runs the rehearsal. `push.yml` runs its gate and tiers on
the landed commit either way.

[`.github/workflows/push.yml`](../.github/workflows/push.yml) (push to `master`) runs the gate, the service tier and the
bounded crash sweep, and alongside them uploads a dev-build wheel versioned `X.(Y+1).0.dev<run>+g<9-char-sha>` from the
most recently cut `X.Y.Z` as a workflow artifact and publishes `ghcr.io/c5xlabs/winter-fleet-hub` under two dev tags,
multi-arch like the release image: `edge`, mutable — the newest proven `master` image — and `sha-<full-git-sha>`,
immutable. `edge` is the dogfooding pointer; `latest` never follows `master` and moves only on a stable release cut —
[`docs/versioning.md`](./versioning.md) owns the channel semantics.

The `proven-against` job, after the gate and upper tiers, uploads a `proven-against` artifact holding one JSON file that
names the `blizzard` commit and the `blizzard-mock` commit the upper tiers ran against. A cut reads the mock commit its
candidate was proven with from the candidate's own run:

```bash
gh run download <run-id> --repo c5xlabs/winter-fleet --name proven-against
```

The dev-build wheel is downloaded from its run with:

```bash
gh run download --repo c5xlabs/winter-fleet <run-id>
```

`dev-build` waits on nothing and the upgrade rehearsal only on it: the wheel needs no gate result to build, and the
rehearsal needs only the wheel, so both run alongside the gate instead of after its slowest shard. A red run still
uploads its wheel, which is why a dogfood build is a green run's. The `dev-image` job needs
`[gate, upper-tiers, dev-build, rehearsal]` — the tiers and the upgrade rehearsal so the channel advances only on proven
commits, and `dev-build` solely to reuse its computed dev version for the image's `org.opencontainers.image.version`
annotation rather than recomputing it. Unlike the release fan-out, the dev tags and OCI annotations are inlined in the
`dev-image` job — no branching logic to unit-test — and `tests/guards/test_push_workflow.py` pins the job.

[`.github/workflows/release.yml`](../.github/workflows/release.yml) (tag `v*`) opens with `proof`, which asks
[`scripts/borrowed-proof.sh`](../scripts/borrowed-proof.sh), unit-tested by `tests/guards/test_borrowed_proof.py`,
whether a stable tag can borrow its candidate's proof. A borrowed proof skips `gate`, `upper-tiers`, and
`isolation-cross-check`; candidates always run the full suite. The decision binds the event repository, the peeled tag
commit and checked-out `HEAD`, and reads that commit's root `fleet-cli-release.toml` marker to determine whether the
tree supports native clients. An unknown tree or invalid marker type fails closed.

For a stable tag, select the highest **numeric** `-rc.N` tag of that exact version before evaluating proof; never fall
back to an older candidate. Its peeled commit must equal the event commit, and its exact GitHub Release must be
published, non-draft and a prerelease. The latest `release.yml` push run for that exact tag and commit must be completed
successfully, including the completed successful job
`verify the published release from outside (scripts/verify-release.sh)`. On a marked tree, the
`publish GitHub Release with every file attached` job, the `verify` job and exactly one completed successful
`client-install (Q)` job for each native matrix target must all have run in the run's latest attempt, the one that
pushed and published, and the release body must be nonempty UTF-8. Proof exports the selected tag and the SHA-256 digest
of its body for a marked promotion.

A `.0` promotion and a marked patch require that proof. An unmarked patch may run the full suite directly only when no
matching candidate exists; an existing candidate that fails proof is a refusal. API errors or incomplete pagination fail
closed. Read-only checks cannot certify that no draft exists.

For an offline pre-build replay, use
[`blizzard:manual-candidate-proof`](https://github.com/c5xlabs/winter-fleet-context/blob/master/verification/blizzard/manual.md#blizzardmanual-candidate-proof).

`proof` is the only job holding `actions: read`, with `contents: read` and nothing else. `wheel` checks out full history
so `check-version-tag.sh` can hold the commit to `origin/release/X.Y`. Unless the proof is borrowed, the run executes
the full suite — gate, the `compat` backstop, and `upper-tiers` called with `full_suite: true` and the **full** crash
sweep (service tier, crash sweep, ui, journey, the shell sweep and the two smokes) — builds the wheel once in `wheel`,
rehearses the upgrade to it on an `-rc.` tag alone, proves the store baseline on a candidate or patch tag, then runs
three jobs. `flag-lifecycle` (`release / flag lifecycle`) runs `winter-fleet-flag-lifecycle tag` with full history
before any build, on every tag — a stable tag's borrowed-proof run included, which skips `gate` — and `build` waits on
it. `compat` (`release / compatibility against supported releases`) runs `winter-fleet-compat --tag <version>` before
any build: it judges the tag's tree against each supported release over that release's own `R..HEAD` range, fails a
break the version does not admit, and uploads `compat-breaks.json`, which `build` fetches to the repository root.
`wheel` checks the version against the tag and builds the wheel with the embedded frontend and its hashed requirements;
`rehearsal` upgrades each supported release to that wheel and is skipped on a stable tag. `build`, which waits on both
and runs only when nothing it needs failed, takes that same wheel, pushes a multi-arch (`linux/amd64` + `linux/arm64`)
hub image to GHCR, signs it keylessly by its manifest-list digest (`scripts/sign-image.sh`, up to four attempts),
attests its build provenance, writes three SPDX 2.3 JSON bills of materials with Syft — one for each of the hub image's
`linux/amd64` and `linux/arm64` platform images, one for the wheel's runtime — and attests each against the digest or
wheel it describes. It assembles the release's attached files with
[`scripts/release-inventory.sh`](../scripts/release-inventory.sh) — the wheel, both hashed requirements files with their
project lines, the image file naming the digest, `compat-breaks.json` (attached by every release built from a commit at
or after the one that added it, so not `v0.2.0` or a patch on `release/0.2`), and `SHA256SUMS` over all of them —
attests the provenance of every attached file, and uploads them as one workflow artifact. `publish` then downloads that
artifact and makes one `gh release create` call with every file attached; there is no external package-index publish.
The release body is the file `build` renders from the tag's tree with
`winter-fleet-change-notes render --breaks compat-breaks.json`, which fails `build`, before `publish`, on a recorded
break no note names or on notes too long for a release body even with its lists collapsed, and `publish` passes it to
that call as `--notes-file`; nothing edits the release afterwards, since it is published immutable. `verify` runs last,
once the release page exists, holding only `contents: read` and a copy of
[`scripts/verify-release.sh`](../scripts/verify-release.sh) taken from the tag's tree: it reads the tag's commit and
root tree, where a `fleet-cli-release.toml` marks a release that must also carry every Fleet client archive and its
`.sha256`, then proves the image's signature and attestations, the attached files, and an install from the release page,
so a red `verify` is a red run on a release that already exists. Anyone can run the same check as
`scripts/verify-release.sh <tag>` with `gh` (with its `attestation` command), `cosign`, and `uv`, and no checkout; it
refuses a release cut before `v0.2.0-rc.2`, the first one it can verify.

Who tags what, and when, is the operator's: the procedures for cutting and promoting a candidate, patching a line, and
opening a major live in the workspace's
[`context/project/workflows/`](https://github.com/c5xlabs/winter-fleet-dev/blob/master/context/project/workflows/index.md),
and [Versioning](./versioning.md#the-train) states what they promise.

The release tag fan-out (`vX.Y.Z` → exact + minor, plus `latest` only when no higher stable tag exists; `vX.Y.Z-rc.*` →
exact only) lives in [`scripts/image-tags.sh`](../scripts/image-tags.sh), unit-tested by
`tests/guards/test_image_tags.py` — `build` hands it the repository's tags and `publish` creates the GitHub Release with
`--latest=false` unless `latest` moved — and the attached set's assembly in `scripts/release-inventory.sh`, unit-tested
by `tests/guards/test_release_inventory.py`, and its post-publish proof in `scripts/verify-release.sh`, unit-tested by
`tests/guards/test_verify_release.py` — never inline in workflow YAML.

The tree names its publisher once, as `publisher` in `fleet-cli-release.toml`: the attached image reference and the
requirements files' wheel address follow from it. The image `release.yml` and `push.yml` push is written out in each
workflow, and `tests/guards/test_release_set.py` fails a tree where it is not the publisher's.
[`scripts/release_set.py`](../scripts/release_set.py) checks a whole set by hand: `staged <version> <directory>` for
files not yet published, `published <tag>` for a public release and its install records, and `prior <image>` for the
image a rollback would need.

The workflow-level `permissions:` is `contents: read`, so the release workflow's test jobs hold no write scope.
Job-level blocks replace the workflow-level one: `build` declares `contents: read`, `packages: write` (the GHCR push),
`id-token: write` (the OIDC identity), and `attestations: write`; `publish` declares only `contents: write`
(`gh release create`); `verify` declares only `contents: read`. The image push runs in `build`, before `publish`, so a
failed image build cannot leave a Release advertising a missing image; `tests/guards/test_release_workflow.py` pins each
job's scopes and the read-only workflow level.

Every signature and attestation carries the identity
`https://github.com/c5xlabs/winter-fleet/.github/workflows/release.yml@refs/tags/v<version>`, issued by
`https://token.actions.githubusercontent.com`; no key exists to rotate.

Two repository settings back that identity. Like package visibility, no workflow can assert them; a real cut is their
only proof:

- A **tag ruleset on `v*`** that lets only the maintainers create a release tag and lets nobody update or delete one.
- **Immutable releases**, so a published release's tag and attached files cannot be replaced after the fact.

The `ghcr.io/c5xlabs/winter-fleet-hub` package must be **public** — package visibility is a GHCR repository setting no
workflow can assert, and every unauthenticated `docker pull` the operator docs prescribe depends on it. It is verified
with an anonymous pull:

```bash
docker pull ghcr.io/c5xlabs/winter-fleet-hub:latest
```

`mise run image-smoke` builds and boots the image, in CI on every pull request and locally, but cannot prove the
multi-arch GHCR push — only a real tag cut's `build` run proves that.

## The wheel build

[`scripts/build-wheel.sh`](../scripts/build-wheel.sh) (`mise run build`) is the single build entrypoint for agents,
humans, and the release workflow alike. It builds both Angular apps into the wheel-embed assets dir
`src/winter_fleet/static/{hub,runner}`, builds the wheel (`uv build --wheel`) embedding those assets plus both Alembic
migration trees, verifies the wheel actually contains them, then proves a Node-free install by running
`winter-fleet --version` from a clean node-free virtualenv. The Angular step skips `npm ci` when
`web/node_modules/.package-lock-hash` matches `package-lock.json` — the same stamp `scripts/ci-gate.sh` uses — while
`npm run build` always runs. Delete `web/node_modules` to force a clean install.

Setting `BLIZZARD_VERSION=<v>` overrides the wheel version — the dev-build and release `build` jobs set it — and the
original is restored after the build.

## Rust Fleet CLI acceptance

`gate.yml` runs `./scripts/fleet-cli-check full` in `repo-checks` on both PR lanes, master pushes and release calls.
`scripts/ci-gate.sh` runs it unconditionally. The required job name stays
`spec drift + change notes + flag lifecycle + dprint`. Each `upper-tiers.yml` service Playwright shard and both
`isolation-cross-check.yml` runs (declared and raised, required by release) prepare their own binaries.

Use rustup on PATH (`rust-toolchain.toml` selects Rust, Clippy and rustfmt), Node from mise.toml, provisioned Blizzard
and sibling blizzard-mock environments and `npm ci` in `tests/`. `scripts/fleet-cli-setup` builds both clients locked
and prepares the Winter launcher. Playwright runs the script lazily on first fixture use. Setup installs the pinned
published launcher, checked against its pinned hash and with no Winter source, on a tag whose tree has a root
`fleet-cli-release.toml` and wherever `BLIZZARD_FLEET_PINNED_LAUNCHER=1` selects those root pins; with the variable set
and no root file, setup refuses rather than falling back. `repo-checks` sets that variable on pull requests only, and a
tag refuses it; on both, `repo-checks` then checks the launcher ran without Winter source. Everywhere else setup builds
the launcher from the pinned commit, fetched from GitHub or taken from a local git checkout via `WINTER_SOURCE`. Both
modes write the launcher's triple to `target/fleet/launcher/debug/target-triple`. `scripts/fleet-cli-package` builds its
cache entry for that triple and refuses when the file is missing, malformed or older than the launcher.
`cargo test --workspace --all-targets` runs Rust units; `./scripts/fleet-cli-check slice` adds lint, registration drift,
the pinned `c5xlabs/winter` CLI conformance check on both built clients, scripted comparisons and offline `context`
reads against a peer that must stay silent. Append `hub` or `runner` to narrow the role-specific suites; both roles
still run the shared success and refusal comparisons. Full also checks schema drift, packaging, handoff, the packaged
usage guide of each role alone and the three isolated service specs. Use `scripts/fleet-cli-package hub` or
`scripts/fleet-cli-package runner` after setup with `XDG_CACHE_HOME` set to the destination cache; select the printed
version under `[versions]` in `.winterrc`. To build a single executable, use `cargo build --locked -p winter-hub` or
`cargo build --locked -p winter-runner`. The executable in `target/debug/` embeds its command catalog, API schemas and
the usage guide compiled from the Markdown in `projects/fleet-cli-core/context/topics/`. Runner also embeds every
packaged workspace prompt.

The inventory checks 195 Hub commands, 60 Runner commands, 58 hidden aliases and 22 exclusions against Click. Help and
grammar checks establish command availability. Scripted peers compare 447 successful command and output-mode cases and
311 spellings on refusal or local validation. Dedicated tests exercise interactive login, logout and takeover. The Fleet
service spec runs all four Python/Rust client pairings against isolated daemons. It checks that a refused claim starts
no worker and a refused answer leaves the question open before resuming and completing the work.

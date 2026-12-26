# Worker spawn

## Harness identity

Every session is recorded and read under a harness id. A runner's harness set binds up to two: `claude_code`, built from
the effective `claude_code` settings (and the sibling knobs below), and `opencode`, built from its own effective
`opencode` settings ("OpenCode configuration" below). The host file can seed these settings; a live settings change can
rebuild the set for later work, while existing work retains its held set (see [runner settings](./runner-settings.md)).
Each binding supplies the same binary to every spawn, judge, and resume child for that harness. Each table takes
`enabled` (default `true`) and `binary` (default the bare name, `claude` or `opencode`, resolved on `PATH`; a full path
is honored). The legacy `harness_binary` key, set under `[[runner]]`, is still accepted as Claude Code's binary, but not
together with `[runner.claude_code].binary` — setting both, or disabling both harnesses, fails config load. A disabled
harness is not bound for new work, health-probed, or advertised to the hub, so no chunk is claimed for it. When an
active lease holds a session under that harness, the runner may version-probe and bind it solely to recover that
session; it remains excluded from new-work advertisement. Otherwise a session recorded under it resolves as **unknown**
(below). The runner's default harness is the first enabled one, `claude_code` then `opencode`, and a chunk with no
harness set runs under the claiming runner's default — on an OpenCode-only runner, that is `opencode`. Claude Code's own
admitted-version range is currently `>=2.1,<3.0`, checked by membership alone with pre-releases excluded, and backed by
no compatibility corpus — unlike OpenCode's own range below, an admitted Claude Code version is never run through an
offline classification, so nothing about it can read `unknown_version` once observed. Which one a fresh mint actually
spawns under is a per-`sessions:` entry declaration (`harnesses:`/`default_harnesses`, "Acceptable harness set" below),
never a runner-wide switch, so a deployment that never names `opencode` anywhere never spawns it under that binding.
Binding a harness does carry one small, bounded cost regardless of whether anything ever spawns under it: each bound
binary's successful version observation is reused while its resolved path, size, and modification time remain unchanged;
a changed fingerprint or explicit invalidation prompts a fresh probe. Applicable service-version observations have an
independent ten-minute refresh window; a binary change or disappearance does not invalidate them. Health refreshes after
ten minutes, or earlier when the observed version or self-test result changes or it is explicitly invalidated. A missing
binary is not treated as a reusable successful binary version observation. A recorded session's owner resolves against
this runner's own bindings: **unknown** means the session's harness id is not bound on this runner, either because it is
disabled and recovery could not bind it or because the runner build does not support it. Enable that harness on the
runner holding the chunk, or run a version that supports it; never substitute another harness. **unavailable** means the
id is bound but this runner can't supply the specific capability being asked of it — resuming or judging versus reading
its transcript. Both `claude_code` and `opencode` bind every capability the registry knows to ask for today, so this
never fires for either; the loop's own usage-recording and session-rotation call sites still treat an `unavailable`
binding as their ordinary "no fallback transcript" outcome, never a crash, for whichever future capability gap
reintroduces one. Either shows up as an `owner-unresolvable` event, which [observability.md](./observability.md) owns
reading and resolving.

OpenCode's own plugin channel — a soft heartbeat nudge after every tool call, and forwarding the lease's identity into
tool subprocesses through `shell.env` — is classified `degraded` on every OpenCode 1 version the runner admits today:
the compatibility proof's `root_hook` and `child_sessions` probes both report absent, so the plugin's loading at all is
never something a deployment can prove or depend on ([opencode-compatibility.md](./opencode-compatibility.md) owns the
full probe table and its classification policy). This is a fact of the committed corpora inside the admitted range, not
a blanket guarantee — the binding's declared degradations (`OpenCodeHealthProbe.declared_degradations`,
`src/winter_fleet/runner/harness/opencode/health.py`) are the union across every in-range corpus manifest, so a future
corpus can change them; how an observed version resolves to its reference corpus is owned by
[opencode-compatibility.md § Admitting a candidate version](./opencode-compatibility.md#admitting-a-candidate-version).
Nothing about a turn's completion or a lease's correctness rests on it — process liveness is the sole signal for both
harnesses alike — so a runner whose OpenCode plugin never loads still executes work correctly and merely goes quiet
between tool calls.

## Execution evidence

What each harness tells the runner about a live lease's current execution, which
[recovery.md](./recovery.md#execution-evidence-and-the-no-progress-warning) owns the effect of.

**Claude Code.** A worker's spawn and its `resume_with_message` turns launch with
`-p --output-format stream-json --verbose` (print mode refuses `stream-json` without `--verbose`), so the generation's
own stdout file holds one JSON event per line and ends in the same `result` envelope the runner reads for the verdict,
usage and cost. A judgement and the takeover command a person pastes keep `--output-format json` and no format flag
respectively. The stream lines carry no wall-clock time, so the file's mtime is the evidence: once a minute the runner
reads one stat, the first line and a bounded tail of that file, and reports:

| What the file shows                                                     | Answer                                                       |
| ----------------------------------------------------------------------- | ------------------------------------------------------------ |
| A `result` event last                                                   | exited                                                       |
| Written within the last 90 s (three heartbeat periods), no `result`     | alive; `tool` while a tool call is outstanding, else `model` |
| Last written more than 90 s ago                                         | unknown                                                      |
| Missing, unreadable, no `system/init` event first, or no complete event | unknown                                                      |
| An `init` naming a version older than 2.1.322                           | unknown, with a diagnostic naming the version                |

While a foreground tool runs, Claude Code writes a `tool_progress` event with `heartbeat: true` every 30 s, so a long
tool keeps the file fresh. Measured coverage, recorded under `src/winter_fleet/runner/harness/contracts/claude_code/`:

- **2.1.322 and 2.1.325**: a main-session tool heartbeats every 30 s (`tool_name` the tool's, `parent_tool_use_id` the
  tool call's own id, `tool_use_id` that id plus `-heartbeat-<n>`).
- **A foreground subagent**, on both versions: the subagent's own tool does not heartbeat in the parent's stream; the
  parent's `Agent` call does, every 30 s for as long as the subagent runs, so the lease is still observed alive and
  `tool`.
- **Older than 2.1.322**, though inside the admitted `>=2.1` range: not probed, so reported `unknown`; those leases keep
  the hook heartbeat alone.

The stream adds no progress: `progress_at` is always empty, and progress still comes from the `PostToolUse` hook
heartbeat ("Harness configuration bundle" below), which fires when a main-session tool call completes. Whether it fires
for a subagent's tool calls is not probed.

**OpenCode 2.** The evidence is the operator's service's own live answer, read through the same registered-service
binding the driver uses: the service answering at the registered address must report the registered pid and version, or
the answer is unknown. Once a minute the runner walks the lease's own session tree (its root and every descendant) and
asks the service once which sessions are active (`GET /api/session/active`); it never reads a session outside that tree,
so another lease's session on the shared service never counts. It then reads one newest-first page of 20 messages from
the root and from each active session, and the permission and form requests of each active session.

| What the service answers                                                     | Answer           |
| ---------------------------------------------------------------------------- | ---------------- |
| A session of the tree active, with a pending permission or form request      | alive, `waiting` |
| A session of the tree active, whose newest step has a tool call `running`    | alive, `tool`    |
| A session of the tree active, otherwise                                      | alive, `model`   |
| No session of the tree active, even with a tool call still marked `running`  | unknown          |
| No service registered, another pid or version answering, or none within 10 s | unknown          |
| An error status or an answer the binding cannot read                         | unknown          |

The evidence time is the instant the runner asked. The service answering `/api/info` is its own health, never a lease's
evidence. Progress is the newest time a step or a tool call completed in the pages read; a finished child counts through
its parent's completed `subagent` call. The driver's own heartbeat when a tool call settles stays as it was. The whole
observation is held to one 10 s bound. The answers it reads are recorded under
`src/winter_fleet/runner/harness/contracts/opencode/2.2.6/`, built from the 2.1.4 corpus's recorded shapes rather than
captured.

**OpenCode 1** reports every execution unknown, naming itself unsupported; its leases stay alive on heartbeats alone,
which come from the plugin channel above.

## Harness autonomy

An unattended worker has no one to approve tool use, so the runner picks how freely it acts. One runner-wide setting,
`[runner.harness] autonomy` in `winter-host.toml`, takes `normal`, `auto`, or `dangerous`; each harness binding
translates it into its own terms on every unattended invocation — spawn, resume, nudge, and judge. No hub, graph, or
chunk field carries it, so nothing remote overrides it.

| Value       | Claude Code                                                 | OpenCode      |
| ----------- | ----------------------------------------------------------- | ------------- |
| `normal`    | `--permission-mode manual` plus `--permission-prompts none` | omit `--auto` |
| `auto`      | `--permission-mode auto`                                    | `--auto`      |
| `dangerous` | `--permission-mode bypassPermissions`                       | `--auto`      |

`--permission-prompts none` denies anything that would prompt, instead of hanging a headless turn; `normal` therefore
needs a Claude Code version that has the flag. An unknown value fails config load, naming the value, the allowed set,
and the config path.

Absent, the setting resolves to `dangerous`, and a scaffolded config writes `autonomy = "dangerous"`. The legacy
`harness_permission_mode` still works alone as a Claude Code-only override: a non-empty value is passed as
`--permission-mode <value>` with no `--permission-prompts`, an empty one omits the flag, and OpenCode keeps `--auto`.
Setting it together with `[runner.harness] autonomy` fails config load, naming both and asking you to keep only
`autonomy`.

`dangerous` may skip your own Claude Code deny rules, and blizzard does not compensate for that. The runner-owned
denials — Claude Code's in the `--settings` file, OpenCode's in its worker config — hold under every value. OpenCode's
`normal` omits `--auto`, and an unanswered request would be auto-rejected, which ends an OpenCode turn. So before every
unattended OpenCode launch in `normal`, the binding asks OpenCode for the effective rules of every agent (built-in
defaults, user and project config, `.opencode/` agents) and composes each reachable `ask` to `deny` in
`OPENCODE_CONFIG_CONTENT`, in the layer it came from. The worker gets a rule-denied tool error and continues. OpenCode
then re-resolves the result, and a launch it cannot prove ask-free fails before any process starts, naming the agent,
permission, and pattern; an `ask` from a layer later than `OPENCODE_CONFIG_CONTENT` (managed or org config,
`OPENCODE_PERMISSION`) is one such. `auto` and `dangerous` compose nothing. Claude Code needs no composition:
`--permission-prompts none` refuses an `ask` rule as a tool error. What an attended takeover keeps or drops is owned by
[takeover.md](./chunk-operations/takeover.md).

## Harness configuration bundle

`[runner.harness] config_dir` in `winter-host.toml` names an operator-owned directory of harness configuration. The path
must be absolute (`~` expands) and may not be, or sit inside, the runner's own `harness-config/` directory. Absent, the
runner reads no bundle and never creates `harness-config/`.

The bundle holds one optional directory per harness, each limited to that binding's entry points:

| Directory     | Entry points                                           |
| ------------- | ------------------------------------------------------ |
| `claude-code` | `settings.json`, `mcp.json`, `agents.json`, `plugins/` |
| `opencode`    | `opencode.json`, `plugins/`                            |

A JSON entry point must parse to an object. Files a JSON entry point references are its companions, and only a binding
that knows how its harness resolves them declares any. OpenCode resolves a `{file:…}` substitution relative to
`opencode.json`, so a relative one names a companion that is copied to the same relative location; an absolute or `~`
reference is a host path and is left alone. Claude Code resolves relative paths against the worker's cwd, so it has no
companions.

`runner host` and `runner tick` read the bundle after loading config and before accepting any work. A missing directory,
an unrecognized entry at the bundle root or inside a harness directory, a JSON entry point that does not parse to an
object, and a companion that escapes its harness directory or does not exist all fail startup with an error naming the
offending path. Every harness directory present is validated, whether or not that harness is enabled. The bundle is only
ever read: neither startup nor `winter-fleet runner init` writes, deletes, or touches it.

The supported material is copied, with symlinks dereferenced, into an immutable snapshot at
`<runtime-root>/harness-config/snapshots/<content-hash>/`, mirroring the bundle's layout. `harness-config/current` is a
symlink to the published snapshot, replaced atomically; a failed publish leaves `current` and every earlier snapshot in
place, and an unchanged bundle reuses its snapshot. A file's permission bits are part of its content: a change to only a
file's mode (for example `chmod +x` on a plugin script) publishes a new snapshot, and the copy keeps the mode. The
runner fingerprints the published bundle's source each pass: an in-place change or a change to `harness.config_dir` can
rebuild the harness set for later work without a restart. A failed live rebuild keeps the last good context and is
retried; a turn already running keeps the snapshot it started with. Internally, launches receive the concrete snapshot
path rather than following `current`. Old snapshots are not pruned.

`winter-fleet runner harness status --dir <runtime root>` prints the autonomy value and where it comes from, any Claude
Code config conflict, the configured `config_dir`, each harness's source directory and the entry points present, the
resolved snapshot path, and Claude Code's effective settings path with the flags it is passed. It prints names and paths
only, never file contents. With no `config_dir` it names the generated `worker_settings_path` and OpenCode worker config
as the files in effect. It exits 1 when a `config_dir` is configured but no snapshot is published.

### Claude Code composition and delivery

With a `claude-code/` directory in the bundle, publishing composes the operator's `settings.json` with the runner's
required wiring — the PostToolUse heartbeat hook, the SessionEnd hook, the `permissions.deny` list, and a pinned
`disableAllHooks: false` — and writes the result as the snapshot's `claude-code/settings.json`, even when the operator
supplied none. Each hook event's array holds the operator's groups first, the runner's appended; `permissions.deny` is
the operator's list plus any runner entries not already in it; every other key passes through untouched. The pin
neutralizes a user- or project-level `disableAllHooks: true`, so such a setting no longer silences the heartbeat. It is
part of the runner's own `worker_settings_path` document too, so a runner with no bundle carries it as well.

A collision fails `runner host` and `runner tick` startup with an error naming `<config_dir>/claude-code/settings.json`
and the JSON path, and leaves `current` where it was. The collisions are `disableAllHooks: true`; a `permissions.allow`
or `permissions.ask` rule naming a tool the runner denies; `permissions.defaultMode`, which `[runner.harness] autonomy`
owns; `permissions.disableBypassPermissionsMode` while the resolved mode is `bypassPermissions`; and `hooks`,
`permissions`, or a rule list of the wrong JSON type.

Every unattended Claude Code invocation — spawn, resume (including a nudge), and judgement — passes the snapshot's
composed file as `--settings`, plus `--mcp-config=<snapshot>/claude-code/mcp.json`, `--agents`, and `--plugin-dir` for
each of `mcp.json`, `agents.json`, and `plugins/` the bundle holds. User and project settings and MCP servers still load
beside them. With no `config_dir`, or no `claude-code/` directory, argv is unchanged:
`--settings <worker_settings_path>` and no companion flags. An attended takeover loads neither the runner's settings nor
the bundle.

Settings the composed file cannot override make Claude Code unavailable with the health cause `config_conflict`: in the
managed settings file (`/etc/claude-code/managed-settings.json`), `disableAllHooks`, `allowManagedHooksOnly`,
`allowManagedPermissionRulesOnly`, and `permissions.disableBypassPermissionsMode` under `bypassPermissions`. The runner
logs the file and key and `winter-fleet runner harness status` prints them, never file contents; the API reports only
the cause.

### OpenCode composition and delivery

This section is for OpenCode 1; OpenCode 2 takes no runner configuration
([OpenCode configuration](#opencode-configuration)).

For OpenCode, the snapshot's `opencode/opencode.json` is the effective configuration. It merges the operator's
`permission` rules and `plugin` entries with the runner's `question: deny` and heartbeat plugin; other JSON keys pass
through. A native `permission.question` entry collides even if it also says `deny`, since it is runner-owned. A plugin
with the same package name or file basename (case-insensitive, ignoring package version or script extension) in the
operator JSON, its `plugins/` directory, or the runner config also collides. Startup fails with the offending native
path before replacing `current`. If an OpenCode directory is present but the configured runner worker-config file is
missing, startup fails naming that file instead of publishing an incomplete snapshot. The worker receives the effective
file as `OPENCODE_CONFIG`, its JSON as `OPENCODE_CONFIG_CONTENT`, and its parent directory as `OPENCODE_CONFIG_DIR`;
relative `{file:…}` companions and native operator plugins are colocated there; the runner's plugin is explicitly
referenced from its runtime-root scaffold. For relative `{file:…}` companions, OpenCode resolves
`OPENCODE_CONFIG_CONTENT` against the worker cwd rather than the config file. The binding supplies absolute snapshot
paths in that variable's JSON for those references only; the published file retains its original relative references.
Other keys and values are identical in both entry points, except that in `normal` autonomy `OPENCODE_CONFIG_CONTENT`
also carries the `deny` overrides for every `ask` ([Harness autonomy](#harness-autonomy)). Config content takes
precedence over project settings for keys it declares; independent user and project settings remain discoverable. Before
each worker launch, duplicate plugin identities from the visible user configuration and project `.opencode/` directories
are checked against the effective config and each other; an unresolvable duplicate fails with both source paths rather
than loading twice. A bundle containing only `plugins/` also gets a generated effective JSON. With no bundle, the
generated worker config remains in effect.

Inspect paths with `winter-fleet runner harness status --dir <runtime root>` and the resolved JSON at its reported
snapshot; the status verb never prints secrets. To prove native loader behavior, follow
`blizzard-context:/verification/blizzard/manual.md`'s `blizzard:manual-opencode-operator-bundle` procedure with
disposable user and project scopes and compare `opencode debug config` against plugin and heartbeat events.

## The three prompt layers

A worker's first spawn on a session carries three ordered layers ahead of the node's own envelope prompt: a baked-in
blizzard preamble, the operator's workspace prompt prose (`prompt`) when set, and a machine-local facts table (runner,
chunk, and lease identity, plus held environments and each targeted repository's integration branch, as a
`repository <owner/repo> base` row, and its captured history requirement as a `repository <owner/repo> history` row).
The requirement accompanies the target through resumed work; [required history](./delivery-policy.md#required-history)
owns its values and enforcement bounds.

The baked preamble frames the worker as operating inside the fleet, tables its worker-facing `winter runner` verbs, and
states the turn-ending discipline of a headless session — nothing survives the turn that started it. Read the shipped
preamble text
([src/winter_fleet/runner/harness/prompts/blizzard_preamble.md](../../src/winter_fleet/runner/harness/prompts/blizzard_preamble.md))
before authoring workspace prose, so it adds deployment-specific policy rather than re-establishing framing the worker
already has.

Layer 1 is overridable but never unset — some layer-1 prose is always in effect: `runner_prompt` (inline text) or
`runner_prompt_file` (a path, winning when both are set), or `WR_PROMPT` seeding a fresh scaffold, replaces the baked
default wholesale; unset, the baked default renders. Change the runner setting through
[runner settings](./runner-settings.md); new invocations use the rebuilt prompt, while running turns retain theirs. A
missing `runner_prompt_file` fails startup or a live rebuild, which retains the last good context.

Layer 3 is unconditional on every path, re-rendered per attempt around the freshly minted lease_id (a stale table would
name a dead lease); a fresh spawn, a node declared `session: fresh`, or a resume with no record of what the session was
last sent — nothing to safely elide against — renders all three layers in full. Layers 1 and 2 are standing prose, so a
node-step resuming an existing session sends each only when it changed since that session last spawned; unchanged, the
layer collapses to a single still-applies line — the ordinary case on advanced-development-workflow, whose worker nodes
resume by default, only plan-review and review being declared fresh. A changed standing layer is re-sent in full, led by
an explicit statement that the worker's standing instructions have been updated since its previous turn; a workspace
prompt replaced with an empty one is announced as a withdrawal. Whatever became of the layers, a resume whose recorded
prior node is known and differs from the current one carries a role-change line naming both nodes, first in the render;
with no recorded prior node there is nothing to name, and no line renders.

That announcement is why `PUT /api/host/workspaces/{workspace_id}/prompt` is trustworthy mid-chunk: a replace applies at
the chunk's next resumed node-step, and the worker is told it is reading something new. The workspace-prompt override is
standing: it wins over every config knob until removed, and replacing it with empty text sets a standing empty prompt
rather than restoring the configured one; `winter runner prompt clear` drops the override so config resolves again.

## Workspace prompt sources

The `[[workspace]]` `prompt` is unset by default and the packaged graphs work without it, but their prompts defer two
duties to the workspace by name: getting onto the feature branch (no push from a leased environment may reach the base
branch; name your one-step command if you have one) and scratch-file placement (outside every repo tree and the spawn
workspace, defaulting to a per-chunk temp directory; name your swept scratch area if you own one); absent prose is no
safety gap, but a deployment with better answers that keeps them quiet leaves workers on the generic path.

Blizzard ships a corpus of workspace prompts, one per deployment shape; `winter-fleet runner prompt list` names what the
installed wheel carries and `prompt get` prints one — none is ever applied by default. `prompt_package = "<name>"` in
the `[[workspace]]` resolves the named sample out of the installed wheel at host startup, so nothing lands in the
runtime root and a redeploy carrying a changed sample applies it on the next restart. The package knob is exclusive with
`prompt` and `prompt_file` (which keep their file-wins-over-inline precedence): setting it alongside either fails
startup rather than ranking them, and a name the corpus does not carry fails startup listing what it does.

`winter runner prompt install`, or `winter-fleet runner prompt install` on a stopped host, copies a sample into the
runtime root and sets the `[[workspace]]` `prompt_file` at the copy — never the package knob — so
`winter-fleet runner prompt diff` always has a local file and can report drift from the sample it came from.
`winter-fleet runner prompt status` reports which source the effective prompt resolves from, exiting non-zero when a
source is configured but resolves to nothing.

## Model and effort tiers

A graph's `sessions:` map names each session lineage's capability tier — `blizzard:frontier`, `blizzard:advanced`,
`blizzard:basic` — and a chunk's `default_model` uses the same vocabulary; the hub never interprets either, because the
tier-to-model mapping lives in each `[[runner]]` of `winter-host.toml`, keeping graphs harness-agnostic.

`[runner.models.aliases]` and `[runner.effort.aliases]` are optional for Claude Code: its adapter defaults `frontier` to
fable, `advanced` to opus, and `basic` to sonnet, so a zero-config runner resolves the tiers on that harness; an entry
overrides the built-in for that alias. `[runner.effort.aliases]` maps onto the low|medium|high|max ordinal, which needs
no entries; the table names a deployment's own vocabulary or reaches a native tier outside the ordinal, such as Claude
Code's xhigh. OpenCode ships no built-in tier mapping at all, so its own `[runner.opencode.models.aliases]` is not
optional the way Claude Code's is — an unmapped tier is a deliberately unavailable capability on that harness ("OpenCode
configuration" below), never a guessed native name. Nothing substitutes downward when a tier is unmapped on either
harness — aliases are roles, not a scale — so every degradation is authored.

`[runner.models] supported` lists the native model names a Claude Code binding accepts, each an exact name or a `*` glob
(case-sensitive; `*` crosses `/`). Absent, it defaults to `fable`, `opus`, `sonnet`, `haiku`, and `claude-*`; a declared
list replaces that default rather than extending it, and `supported = []` accepts no native name. Only a native name is
checked against it: an entry an alias or tier maps resolves to its target whether or not the target is listed.

The runner reports each binding's list to the hub on registration, so a session that names only native names across
several harnesses is matched to a runner whose list covers one of them. A `blizzard:` tier never matches a pattern; a
tier is satisfied only by a mapping.

The resolved tier vocabulary — the built-ins and whatever `[runner.models.aliases]` overrides or adds — is also what the
runner advertises to the hub on registration, one binding per harness it can dispatch to: the hub never interprets a
tier id, but it does hold this runner's own list of them to match a chunk's requirements against later.

A model preference list resolves left to right: the first entry the runner can resolve wins, an unresolvable entry (an
unmapped alias, another harness's name) is skipped rather than failing the spawn. For a single acceptable harness — the
declared `harnesses:`/chunk `default_harnesses` set naming exactly one, or naming none at all — a fully unresolvable
list falls back to the runner's default model with a logged note naming what it skipped, exactly as today — but only
when nothing in that list is an authored (`blizzard:`-namespaced) tier. A single harness that cannot map an authored
tier in the list is skipped instead: such an entry was deliberately authored for *some* harness in the tier vocabulary,
never a "maybe this wasn't meant for me" native name, so silently substituting the runner's ambient default would spawn
under a capability nobody asked for.

For a session with a resolved model stamp, Claude Code reasserts that model on every invocation, including judgement and
later resumes: `--resume` can choose the ambient default instead of the previous worker model. A newly minted session
resolves its own pool's model; a session predating model stamps retains an unknown stamp and resumes without an explicit
`--model`, so its model continuity cannot be guaranteed. Claude Code also does not restore a session's effort across
`--resume` (it reverts to the settings-resolved default), so the runner passes `--effort` on every invocation when the
session has an effort stamp.

## Acceptable harness set

A `sessions:` entry's `harnesses:` (and a chunk's `default_harnesses`) name the acceptable set a fresh mint may spawn
under, resolved harness-primary, model-inner: `HarnessSelector` walks the set in declared order, and for whichever
harness this runner can dispatch to, that harness's own model preference resolves as above — never the other way around,
so a later harness resolving an earlier-preferred model still loses to an earlier harness resolving a later one. With
two or more acceptable harnesses, resolution is strict: a harness resolving none of the model preference is skipped
entirely rather than falling back within it, so the single-harness fallback above holds only for that single-member case
— a multi-harness set instead moves on to the next member, and only escalates (`no-acceptable-harness`,
[observability.md](./observability.md)) once every member is exhausted. A retry, and a recovery that starts a fresh
session for an interrupted claim (an adopted same-node or restart entry, a requeue resumed, a reclaimed claim), keep the
prior lease's own owner when that owner is still a member of the current envelope's (possibly since-edited) acceptable
set, and escalate the same way, spawning nothing, when it has fallen out of one; a chunk with no prior owner selects as
any fresh mint does. One adopted claim is not such a recovery: when the last attempt at the node being adopted finished
by transitioning back into that same node, with no gate holding its choice, the runner starts the node as it does any
new arrival, and the node's `session` mode and acceptable set decide the session and harness. At a restart entry the
adopted claim still recovers on the prior owner, as above. A rotated session pool's replacement is a fresh mint instead:
it walks the set from its first member and escalates the same way, whatever owned the session it replaces.

## OpenCode configuration

OpenCode's own knobs sit in `[runner.opencode]`, parallel to `[runner.claude_code]`'s Claude Code table rather than
folded into it — the two harnesses' bindings are independent, and no deployed `winter-host.toml` needs an edit to keep
working when this table is absent (its scaffolded default binds `opencode` on `PATH`). `binary` names the OpenCode
executable, exactly as `harness_binary` does for Claude Code — and, exactly as for Claude Code, naming one that does not
exist or is not executable is caught by the runner's own health evaluation rather than surfacing only at spawn: health
recalculates at daemon start, after an operator-triggered selftest, when the observed binary version changes, and when a
launch is refused because the version changed, and a binding that fails any required check — missing binary, an
incompatible or unknown observed version, failed authentication, a config conflict, an unmapped configured tier, or a
recorded selftest failure — is marked unavailable. `HarnessSelector` skips an unavailable member with its own
`"unhealthy"` reason ([observability.md](./observability.md)) rather than selecting it, so a node whose acceptable set
includes `opencode` falls back to another member instead of failing at spawn, and escalates only once every member is
exhausted. The binding stays visible, with its cause, in this runner's own `GET /runners/{runner_id}/api/harness-health`
diagnostics; the hub sees only the boolean flag, never the cause. Claude Code's own health check is the same evaluation,
membership-only: an incompatible or unobserved version withholds availability exactly as OpenCode's does, but since
Claude Code declares no compatibility corpus, an admitted version is never itself a cause — there is no
`unknown_version` an admitted-but-unclassified Claude Code version could read. `[runner.opencode.models] supported` is
the same list for OpenCode, defaulting to `*/*`; each entry must contain a `/`, since OpenCode takes only a
`provider/model` reference, and one without it fails host-config load. `[runner.opencode.models.aliases]` and
`[runner.opencode.effort.aliases]` mirror `[runner.models.aliases]`/ `[runner.effort.aliases]` in shape but not in
defaults — see "Model and effort tiers" above for why OpenCode's own table carries the whole mapping rather than
overrides to a built-in one. `worker_config_path` names the runner-owned permission/plugin document that
`winter-fleet runner init` scaffolds beside `worker-settings.json` (never inside a project repository); it denies
OpenCode's native, non-interactive `question` tool outright — a headless worker has no one to answer it, and
`winter runner ask` is its lease-authenticated replacement — and names the heartbeat plugin ("Harness identity" above)
for OpenCode to load. Effort reasserts on every OpenCode invocation exactly as it does for Claude Code, for the same
reason: a mint-only value would silently drop across a resume.

The same section drives OpenCode 2: the configured binary's `--version`, read when the harness set is built, chooses the
binding — a binary inside OpenCode 1's range composes OpenCode 1 exactly as above, one inside OpenCode 2's range
composes OpenCode 2, and any other version composes OpenCode 1, whose health refuses it;
[OpenCode compatibility](./opencode-compatibility.md) owns both ranges. To upgrade a binary in place, stop the runner,
upgrade OpenCode, and start it; a changed binary setting can instead rebuild the harness set for new invocations. On
OpenCode 2 every turn is a `winter-fleet runner opencode drive` on the operator's own managed service, under the
operator's own login and configuration: `auth_path` and `worker_config_path` are ignored, the runner writes no worker
config and loads no plugin, and a bundle's `opencode/` directory must be empty. Before each launch the runner checks the
service through `GET /api/info` and, when none answers, starts it with `opencode service start` — unless the operator
has disabled it, or `opencode service get disabled` answers neither `true` nor `false` — and fails the turn as a spawn
failure when none answers within 30 seconds. The version it advertises and records on every spawn is the service's own;
a launch on a service whose version changed since it was advertised is refused, and the runner observes the version
afresh and recalculates the capability's health at once, rather than at the end of its refresh window. The refused
launch is then relaunched once on the version just observed, so a change within OpenCode 2's range costs nothing. A
version the runner cannot hold refuses that relaunch too, and the chunk escalates `harness-version-changed` without
spending a retry ([observability.md](./observability.md)): restart the runner on a supported release, then requeue.

The driver answers each permission request the session's rules leave: `auto` and `dangerous` allow it once, and `normal`
refuses it with a message, so the call fails as a tool error and the turn carries on — OpenCode 2 ends a turn unsettled
on a refusal that carries none.

OpenCode 2's health runs its checks against the service in order and reports the first that fails as a config conflict,
naming it in the runner's log:

- a service seen outside OpenCode 2's range since the runner started, which holds until the runner restarts, even after
  the service returns;
- a managed service the operator has disabled (`opencode service set disabled true`), even one still running, or a
  setting that cannot be read — the runner starts neither;
- no service answering once `opencode service start` has run;
- a binary and service of different major versions, while they differ;
- a tier in `[runner.opencode.models.aliases]` naming a model the service's model listing does not hold, since it lists
  only the models of providers it is signed in to;
- a variant in `[runner.opencode.effort.aliases]` that a tier's model does not offer. Only the launch checks a variant
  [passed through without an alias](./runner-settings.md#runneropencodeeffortaliases).

The runner reads the listing alone, never the service's credentials, and a health check starts a service that is not
running, as a launch does; a version still inside OpenCode 2's range is available again once observed. On OpenCode 1, a
store OpenCode 2 has migrated in place — its `opencode.db` holding the `kv` key `migration.v1-v2` — leaves the
capability unavailable as a config conflict naming the store, since nothing OpenCode 1 writes to it afterward reaches
OpenCode 2; restart the runner on OpenCode 2 to carry on. `winter runner selftest opencode` tests whichever major
version the runner holds.

OpenCode 2's declared limits appear in the runner-local harness-health diagnostics and the runner panel's harness
limits; their details come from the compatibility corpus ([OpenCode compatibility](./opencode-compatibility.md)).

A turn runs on the service, not in the worker, so killing a driver never stops it. Wherever the runner kills a driver,
or a driver exits without a result, it interrupts that session's running tree through the service, best effort and
bounded — except for a forced takeover, whose session the operator is about to attend. Each start of the runner, before
any restart resume, does the same for every session its own records hold unfinished with no live worker and no takeover,
so a turn that outlived a crashed daemon is interrupted before restart resume re-attaches its session, and the start
prints how many turns it stopped. Neither reads a listing of the service's sessions, so neither touches the operator's
own sessions or another runner's.

## Compaction windows

A `sessions:` entry can carry an optional compaction window facet — one of five, alongside model, effort, rotation
bounds, and the harness set — an opaque string passed straight through to Claude Code's `--autocompact` flag on every
fleet-driven invocation (spawn, judge, resume-with-message). Whether a harness restores a resumed session's compaction
window is unmeasured, so the runner never bets on stickiness: it stamps the resolved window on the lease at mint and
reasserts it from that stamp on every resume, as it does effort; an unrecognized or empty value is dropped with one log
line, never failing a spawn. Both OpenCode major versions accept `auto` without overriding native configuration, and
apply a numeric window differently.

For a numeric window, OpenCode 1 resolves the model's local catalog limits and merged worker configuration, then sets
that model's input limit to the window plus the effective compaction reserve. The per-model override also carries the
effective context and output limits, using the catalog values when no model override supplies them. An explicit
`compaction.reserved` wins; otherwise the reserve is the lesser of 20,000 and the effective output limit. Output limits
and the automatic-compaction switch are not changed. If the model, catalog limits or effective configuration cannot be
resolved, the runner warns and launches unchanged; inspect the runner log rather than assuming the threshold was
applied.

For a numeric window, OpenCode 2's driver asks the service to compact once a turn's context reaches the window, even
when your compaction configuration has compaction disabled; `auto` leaves the service's own compaction alone. It watches
and compacts only the worker's own session, so the window does not compact a subagent's session. It needs no input
limit, so there is no fallback warning, and it does not change the model's output cap.

The window-versus-rotation ordering is the whole authoring decision: set below `rotate.max_context_tokens` — the only
rotation bound a window is commensurable with — the window fires repeatedly inside one long node, costing the worker its
working context each firing; set above it, rotation ends an ordinary lineage first and the window remains a ceiling on
the one invocation that outgrows it. advanced-development-workflow sets one window on every pool, above that bound;
neither number comes from measured compaction data — none exists yet.

## The worker environment

Agent-mode inline `checks:` run from the worker's spawn cwd: the workspace provider's spawn root when nonempty,
otherwise the single binding's workdir. A node's relative `checks_cwd` is applied beneath that root; graph mint refuses
absolute paths and paths that escape it. For commands that run directly in a worktree or environment root, see
[named runner checks](../runner-checks.md).

`[runner.worker]` `env_passthrough` in `winter-host.toml` widens the fixed base allowlist (`PATH`, `HOME`, `USER`,
`LANG`, `LC_*`, `TERM`, `TMPDIR`) every child the runner launches is built from: worker, judge, and resume sessions, and
also the runner's own `git` and `winter` calls, harness version probes, and agent-mode inline checks. Empty (the
scaffold default) means base allowlist only, and a daemon credential such as the host's `WR_HOST_TOKEN` is absent from
every child by construction unless deliberately named there. `runner init` seeds the list from `WR_ENV_PASSTHROUGH`
(comma-separated names), the way it seeds `WR_GATES`.

The runner's own tool children carry the same allowlist, passthrough, and `path_prepend` as a worker, but none of a
worker's per-spawn variables — no lease identity, lease token, scratch directory, or tracing exporter. A tool that needs
a variable from the daemon's environment, such as `SSH_AUTH_SOCK` for a `git` remote over SSH, must be named in
`env_passthrough`; nothing else is inherited.

Named shell checks apply an additional filter even to explicit `env_passthrough` entries. They exclude every worker
identity variable below in both spellings, and the deprecated `BLIZZARD_LEASE_*`, `BLIZZARD_SESSION_*`,
`BLIZZARD_ROUTE_*`, `BLIZZARD_RUNNER_*` and `BLIZZARD_CHUNK_*` families, names ending in `_API_KEY`, `_PRIVATE_KEY` or
`_ACCESS_KEY`, and names with an underscore-separated part equal to `TOKEN`, `AUTH`, `SECRET`, `PASSWORD`, `CREDENTIAL`
or `CREDENTIALS`. For example, `SSH_AUTH_SOCK` can reach the runner's own Git calls but not a shell check.

Every worker, judge, resume, and takeover environment carries the worker identity variables, each under its Winter name
and its deprecated Blizzard name with the same value: `WR_WORKER_URL` (`BLIZZARD_RUNNER_URL`), `WR_LEASE_ID`,
`WR_LEASE_TOKEN`, `WR_SESSION_ID`, `WR_CHUNK_ID`, `WR_ENV_IDS`, `WR_ENV_WORKDIRS`, `WR_TMPDIR`, `WR_ELICITATION`,
`WR_ASK_CMD` (`BLIZZARD_RUNNER_ASK_CMD`) and `WR_TRACEPARENT`; each other Blizzard name is the Winter one with
`BLIZZARD_` for `WR_`. The Blizzard names are deprecated and removed in 0.9. A client reads either spelling and refuses,
before any request, when the two disagree. These names are enumerated: filters never match the `WR_` prefix, which the
runner's own settings share, and no runner setting or secret, such as `WR_HOST_TOKEN`, reaches a worker.

Among them, `WR_WORKER_URL` is its runner's base on the host's TCP door: `http://<host>:<port>/runners/<runner_id>`. A
worker reaches its own runner's hooks and OTLP receiver under it — `$WR_WORKER_URL/api/heartbeat`,
`$WR_WORKER_URL/v1/traces` — never the host's root, so a worker alive across a host restart is resumed with the address
of the runner whose lease token it carries; an open takeover keeps the address it was opened with.

With `[tracing] harness_telemetry` on, a Claude Code worker's environment also carries the variables that point its
metrics, logs and traces at the runner; [tracing.md](./tracing.md#harness-telemetry) owns them.

While the hub's `agent-access` flag is on, everything a step launches — worker, judge and resumed sessions, inline
checks and shell steps — carries `WR_FLEET=1` and none of `WH_TOKEN`, `WH_URL`, `WH_TENANT`, `BZ_HUB_URL` and
`BZ_HUB_TENANT`, even one named in `env_passthrough` or stated in `env` or `env_file`: a step does not inherit your
sign-in or the hub it points at. On OpenCode 2 a turn gives the same environment to every subagent, those of earlier
turns included, but only once the driver reaches it: until then a new subagent's tools run without the mark, so a hub
command among its first ones uses the machine's own sign-in. With the flag off, nothing is marked or removed, and an
OpenCode 2 subagent's tools run without the step's environment.

`[runner.worker]` `env` and `env_file` add values to a worker, judge, or resumed session's environment alone: the
runner's own `git` and `winter` calls, version probes, and checks never see them. Use them for a value only a worker's
own commands read, such as the test parallelism its checks run under:

```toml
[runner.worker]
env = { PYTEST_XDIST_AUTO_NUM_WORKERS = "4" }
env_file = "/etc/blizzard/worker.env"   # KEY=VALUE lines, '#' comments, no expansion
```

`env` wins a name both state. The file is read at each worker launch, so a session launched after an edit takes the new
value and a running one keeps its own. Neither may state a name the runner writes itself, nor the `ANTHROPIC_MODEL`
family; [the accounts](./runner-settings.md#runnerworkerenv) name the refusals.

For Claude Code a worker must never see the `ANTHROPIC_MODEL` family: absent from the base allowlist by construction,
dropped from `env_passthrough` with a startup warning, and refused in `env` and `env_file`; the guarantee covers
daemon-spawned children only — a shell exporting `ANTHROPIC_MODEL` can override a takeover session's model, so unset it
before taking over.

An operator takeover session inverts this: your shell is the base with only a bounded daemon-side set on top — the
lease's `BLIZZARD_*` identity vars plus the daemon's `PATH` and `HOME`; `env_passthrough` is not forwarded, neither is
`WR_FLEET` nor a hub token or address, and no allowlist filters your shell
([chunk-operations/takeover.md](./chunk-operations/takeover.md) owns the verb).

`[runner.worker]` `path_prepend` leads every one of those same child environments' `PATH` with the listed absolute
directories — a mise shims directory, say — ahead of the daemon's own, so a spawned worker resolves the same
version-manager tools an operator's shell does; entries repeat the daemon's own if already present rather than
duplicating, and an empty list leaves `PATH` exactly as the daemon's. Each entry may use `~` for the operator's home,
expanded once at config load; anything still relative after that fails config load, naming the key. A configured
directory absent on disk does not fail startup — `runner host` warns about it once and still starts, and that entry
simply never reaches a child's `PATH` until it exists. Because the takeover's own forwarded `PATH` above is the
daemon's, an operator taking over a worker's session resolves the same prepended tools that worker did.

`[tools]` is the host's own profile for the children that belong to the host rather than to a runner — workspace
provisioning and credential renewal. It holds `path_prepend` and `env_passthrough`, with the same meaning and `~`
expansion as under `[runner.worker]`. Without a `[tools]` table the host takes the runners' own values when every runner
declares the same `path_prepend` and `env_passthrough`, which a single-runner host always does. Runners that disagree
make `runner host --check` and `runner host` refuse, naming `[tools]`; declare it to resolve the conflict. Without an
explicit `[tools]`, a host's start seeds this implicit profile into its settings record where the record holds none, and
the stored profile then stands against later file edits and disagreeing runners
([the host's settings](./runner-settings.md#the-hosts-settings)). `[runner.worker]` `shell` has no host counterpart:
only a worker's own environment reads it.

`[runner.worker]` `shell` names the absolute shell (`~` allowed) a worker's Bash tool runs under, `/bin/bash` when
unset. A Claude Code worker's environment carries it as `CLAUDE_CODE_SHELL` — the supported override, which the
allowlist's absent `SHELL` would otherwise leave to Claude Code's own detection, preferring zsh wherever installed — and
an OpenCode worker's runner-owned config (`opencode-worker-config.json`, refreshed by `runner init`) carries it as
`"shell"`. `runner host` refuses to start, naming the runner, when the path does not exist or is not executable.

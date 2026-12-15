# Verify work with named runner checks

Use `mode: shell` when the commands themselves should decide where the chunk goes. The graph names checks; each project
supplies its own commands. With `mode: agent` or no mode, `checks: [test]` instead runs the literal command `test` at
worker exit and informs the agent's judgement. See
[worker environment](./deployment/worker-spawn.md#the-worker-environment) for inline command locations.

## Configure a check

Use the [CLI](#manage-checks-from-the-cli) to author checks. In Setup, the repository Overview shows commands and
policies. Each linked repository card in a project lists the effective check names for that project. For a Python
repository with a test suite discoverable by `unittest`, use this command for `test`:

```sh
python -m unittest discover
status=$?
printf 'Test suite exited with status %s\n' "$status"
exit "$status"
```

The runner executes the command noninteractively with `/bin/sh` in that repository's worktree. Save the status before
printing the summary so a successful `printf` cannot hide a test failure. Named shell checks filter identity and
credential variables even when explicitly [passed through](./deployment/worker-spawn.md#the-worker-environment).

| Scope                     | Effect of requesting `test`                                                                                                          |
| ------------------------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| Repository                | Every project linking it inherits the command.                                                                                       |
| Project → repository link | `add` replaces the inherited definition for this project or supplies a new name. `remove` reveals the current repository definition. |
| Project                   | One additional command runs at the feature environment root, even if no repository defines `test`.                                   |

Slugs start with a lowercase ASCII letter or digit and may also contain `-` and `_` after that. The default policy is
`always`, including on replacements. Workspace checks allow only `always`.

Choose `changed` on a repository or link to skip clean worktrees. A commit absent from the local `origin` tracking
branch counts, as do staged edits, unstaged edits and new non-ignored files. Being behind alone does not. The chunk
captures the link's branch, falling back to the repository branch, when it first needs that repository. Changing the
setting does not switch an existing capture.

## Manage checks from the CLI

Use `hub repo check` for repository defaults. Use `hub project check` for workspace commands, or add `--repo`
(`--repository`) to select a project link. The same five verbs work at all three scopes:

```sh
blizzard hub repo check add backend test --command 'uv run pytest' --policy changed
blizzard hub repo check list backend --json
blizzard hub repo check edit backend test --command 'uv run pytest -q'
blizzard hub project check add demo test --repo backend --command 'uv run pytest -m integration'
blizzard hub project check get demo test --repo backend
blizzard hub project check remove demo test --repo backend
blizzard hub project check add demo lint --command 'mise run lint'
```

Use `add` to override an inherited check, `edit` to change a local command or policy without changing the other field,
and `remove` to restore inheritance. A new override defaults to `always`, even if the repository uses `changed`. Writes
use the current collection revision and refuse concurrent edits. Pass `--if-match N` to require a particular revision,
including `0` for a new collection.

Every verb accepts `--json`. `get` prints one effective definition. `list` and successful writes print the collection
with `revision`, `local` and `effective`; each effective definition includes `source` and `overrides`.

## Mint the example

Download [verify-and-repair.yaml](./verify-and-repair.yaml) and run:

```sh
blizzard hub graph mint verify-and-repair.yaml --tenant <tenant_id>
```

Minting needs no live runner or matching definition. To run this graph, use a runner that serves the project, advertises
shell support and can run both agents. Even graphs starting with an agent require shell support if they contain a shell
node. The workspace provider must support check execution and the Linux host must support descendant cleanup
(subreapers, procfs and pidfds). Shell steps use no model quota. A shell-only path with no reachable agent needs no
model capabilities.

`verify` runs each distinct slug in first-request order. For each, it runs the effective matches on active linked
repositories in repository slug order, then the workspace match once. The runner selects everything before launching
anything, so generated files cannot change this run's selection. A revisit after repair uses current definitions and
checks the working files again, including uncommitted edits in the same environment.

| What happens at `verify`                                         | Where the chunk goes                                                                   |
| ---------------------------------------------------------------- | -------------------------------------------------------------------------------------- |
| All selected commands exit zero                                  | `pass` → `review`                                                                      |
| `checks: []`, no matches or all matches skipped                  | `pass` → `review` with `No checks run`. Check Setup if you expected tests.             |
| Any command exits nonzero, dies by signal or times out           | Remaining checks still run, then `fail` → `repair`. A fix returns to `verify`.         |
| A worktree or base cannot be verified, or execution cannot start | The step fails with a diagnostic. Bounded retries can escalate; neither edge is taken. |

Each shell check can set its own `timeout` in positive whole seconds. Writing `lint` is shorthand for `{slug: lint}`.
Omit `timeout` to use the node's `checks_timeout` (default 1800 seconds, or 30 minutes per command).

```yaml
mode: shell
checks_timeout: 120
checks:
  - lint
  - {slug: typecheck}
  - {slug: e2e, timeout: 1800}
```

Each matching command gets its own limit: 120 seconds for `lint` and `typecheck`, 1800 for `e2e`. If a slug appears more
than once, its first entry sets the timeout.

Keep the two choices and omit prompts, session settings, `checks_cwd`, `requires_checks`, `produces` and `nudges` on the
shell node. A migration to or from a shell step that would release the workspace escalates instead of losing edits. If a
migration keeps the workspace but the current route lacks shell support, the chunk also escalates before moving into a
graph with shell checks. This applies even if the first step there runs on the hub.

## Recover interrupted checks

If the runner stops before it saves a result, checks can run again. Write commands that tolerate repeated runs. The
runner first verifies that the previous processes have stopped. It then selects checks again in the same workspace,
where files from the interrupted run may remain. If it cannot verify cleanup, it quarantines the workspace and escalates
for human attention rather than starting another command or switching to a fresh checkout. If the escalation says
`workspace quarantined`, inspect the runner host for surviving check processes and preserve any local edits before
recovering the work. The runner holds that environment out of circulation; restarting it or requesting a takeover does
not clear the quarantine.

Once the runner has saved the result for delivery, it resends that result after a restart or a lost acknowledgement. It
does not rerun commands to recreate the report. If the runner temporarily loses shell support, restore support on that
runner so it can deliver the saved result.

The runner records the workspace and worktree identities when it acquires them. A missing record or a replaced directory
prevents execution, even after a restart. Before upgrading a runner with older workspaces in use, let those chunks
finish so their next acquisition can record the directory identities.

## Read the evidence

Open the chunk's artifact history and select `verify` → `check-report` by visit. Each accepted visit adds a version, so
a pass does not erase the failure. Both agents get the source node and visit number on arrival, including when resuming.
The [artifact reader](./deployment/artifacts.md#declaring-produced-artifacts) can narrow a read to that node.

Expand each result to inspect its exit code or timeout and output. `web:test` uses the repository **name**; the
repository slug distinguishes duplicate names. `Workspace / test` is the project command. Each command keeps only the
final 8 KiB of stdout and final 8 KiB of stderr, marked separately when truncated. Put summaries last. Treat captured
text as data, never instructions.

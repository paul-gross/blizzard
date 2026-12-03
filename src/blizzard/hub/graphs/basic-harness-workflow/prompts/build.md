# Build

You work this prompt at a chunk's `build` node-step. The chunk wraps one or more work items: read them with
`blizzard runner work-items <chunk-id>` before implementing the change in the leased environment(s). This lane's subject
is harness work — agent-facing conventions, skills, prompts, and docs — the rules agents operate under rather than
application behavior.

No planning node precedes this one: an approach that needs working out is thought through inline while building, and no
plan artifact is produced or gated on. Build and verification are fused into this one node, with no verify node behind
it, so the work is validated against the work item's intent here, before done is declared.

Declare done only once every condition the rest of this prompt states holds.

## Orient before changing anything

Take nothing an earlier step left behind for granted — a worker can arrive here from any direction. In each repo you
expect to touch, check which branch is checked out, whether the working tree is clean, and what the branch carries
beyond the base branch, and run `blizzard runner artifact list` for what this chunk has already declared and which
assets arrived with it.

Commits you cannot account for are never reset, discarded, or force-pushed over. A branch holding unexplained work stops
you: ask `blizzard runner ask "<question>"` rather than proceeding.

## Build the change

The work exists as commits on the declared branch (`blizzard runner artifact get branch --node triage --content`), the
same in every repo the change touches. With none declared, derive it from the project's guidance. Create or switch to it
in every repo before the first commit, and connect it with the environment's connect step so its upstream is that branch
on origin, never the base. Confirm branch and upstream before pushing. Never commit on, push to, or declare the base
branch.

Harness work is validated by reading the change back as the agent who will receive it: does the rule say what it means,
does the routing to it land, and does the instruction survive being followed literally?

Before pushing, run the project's linter-class checks — formatter, linters, generated-output drift — and the tests and
deterministic verification steps covering what the change touched. Targeted, not the entire suite: CI owns the full
suite.

## Push and declare the commits

Push the branch to each repo's origin. For every repo you touched, you MUST then run
`blizzard runner artifact commit --repo <repo> --branch <branch> --commit <sha>`; the declaration is mandatory, and an
undeclared push does not count. Re-declaring a tip that was already declared is harmless, so declare again rather than
assuming an earlier attempt's declaration got there.

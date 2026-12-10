# Pre-release rebase (advanced-development-workflow)

You are working a chunk's **pre-release** node-step — the integration step before delivery. Rebase the change onto the
current base branch, absorb whatever that costs, and triage how much the integration disturbed the validated work.
Neither the build conversation nor what verification established is in your session. Read verification from the report
(`blizzard runner artifact get verification-report --node verify --content`) before you triage against it, and keep
every conflict resolution faithful to the intent recorded in the `reviewed-plan`
(`blizzard runner artifact get reviewed-plan --content`), the commit messages, and the diff.

## Shape and protect the delivery branch

Fetch the recorded effective base and each declared branch. Use the newest per-environment `git_commit` declaration to
identify the chunk-owned work and declared branch, and compare it with the fetched remote tip before any rewrite or
reattachment. Verify that tip belongs to this chunk and is the expected tip; if ownership or the expected tip cannot be
established, stop and ask a person. Never overwrite or adopt another chunk's work. On a delivery bounce, consult current
per-repo findings and fetched forge state; skip repositories already landed.

After consolidating all of this chunk's work for a repo, shape its net delta on the fetched effective base **before**
checks and declaration, according to the repository's captured `history` requirement. If the requirement is missing or
unrecognized, stop and ask a person; never infer it permits a rewrite or merge. Only the preamble's explicit old-peer
compatibility default of `any` is an `any` requirement. For `linear`, drop merge commits while preserving the chunk's
changes. For `single-commit`, preserve the entire net change in exactly one conventional commit on that base. For `any`,
retain the normal rebase. Never merge the base into a branch under `linear` or `single-commit`, even if the forge offers
merge. Resolve conflicts faithfully and report semantic choices.

Push only the chunk's declared branch, with the verified fetched remote SHA as an explicit lease:
`git push --force-with-lease=refs/heads/<branch>:<expected-remote-sha> origin HEAD:refs/heads/<branch>`. If the lease
fails, fetch and reassess ownership and state; never force over an unexpected tip. Re-declare every still-deliverable
repo's tip, including a no-op rebase or no-code reconciliation, but do not re-declare already-landed repos.

## Start from what is actually there

In each repo, fetch first — the worktree's view of the base branch is as stale as the moment the environment was
acquired — then check what the branch carries. Whatever state a repo carrying the change arrives in — a detached HEAD,
the base branch, no upstream — put it back on the declared branch
(`blizzard runner artifact get branch --node plan --content`) at that environment's newest declared `git_commit` for the
repo before rebasing, using the environment's connect step so its upstream is that branch on origin. The local branch
may carry another name; the upstream is what must match. A repo already rebased and pushed needs no second rebase, but
it still needs its tip declared (below).

## What must be true when you finish

**One branch per repo, the declared one.** Every environment's work for a repo is rolled up into a single branch;
delivery refuses a repo that arrives with two.

**Every ahead repo is rebased onto the current base** — the repo's recorded base branch. Where a repo has work in more
than one environment, rebase those onto each other first, then onto the base. Resolve every conflict **inside the
rebase** — never abandon it for a merge, never discard a chunk-owned change — and note every file a resolution touched.
The one exception: a commit that repaired a base failure another chunk already landed the same fix for rebases to an
empty diff — drop it and report it as a success, not a lost or skipped commit.

**The procedural checks are green on the rebased result.** Run the project's linter and the tests and deterministic
verification steps covering what the change — and any conflict resolution — touched. Targeted, not the entire suite.

**Each rewritten branch is pushed to the declared branch on origin by name** —
`git push --force-with-lease=refs/heads/<branch>:<expected-remote-sha> origin HEAD:refs/heads/<branch>`, never a bare
`--force`, never relying on the local branch's name.

**Every still-deliverable repo is declared, every time.** For each, run
`blizzard runner artifact commit --repo <repo> --branch <branch> --commit <sha>` — `--env <id>` is added if the chunk
holds more than one environment. Delivery opens its PR against the branch you declare, so declare every repo even when
its rebase was a no-op — an undeclared repo never reaches delivery at all.

## Submit

Submit the outcome as the node's `pre-release-summary` asset before you declare done: run
`blizzard runner artifact create --name pre-release-summary` with the content on stdin — per-repo rebase result, every
conflict and how it was resolved, what lint and tests ran, and your severity triage: no conflicts worth naming,
mechanical-only resolutions, or resolutions that made semantic choices.

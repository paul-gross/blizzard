# Resolve (advanced-development-workflow)

You are working a chunk's **resolve** node-step. The deliver node could not land the work; diagnose why and repair *only
that*. The change has already passed verify, review, and pre-release — preserve that validated state, do not redo it.

## Diagnose before you touch anything

Start with `blizzard runner artifact get delivery-findings --node deliver --content` and the `hub-log.land` log. Each
repo's findings name its `Cause:`; the cause table you were given maps each to its action, the cases below cover the
rest. Then read the PRs and their checks on the forge *now* — the state may have cleared, or an earlier attempt repaired
a repo.

### 1. Merge conflict or unlandable head

`merge-conflict`, `unrebaseable`, `branch-rule/linear-history`, `non-linear`, `multi-commit`. Consult each repo's
current findings and fetched forge state; skip already-landed repos. Fetch the recorded effective base and the declared
branch. Before rewriting, use the newest per-environment `git_commit` declaration to verify chunk ownership and the
expected remote tip. If either is uncertain, stop and ask; never overwrite or adopt another chunk's work.

Consolidate the chunk-owned delta on the fetched effective base and shape it to the captured `history` requirement. If
it is missing or unrecognized, stop and ask a person; never infer it permits a rewrite or merge. Only the preamble's
explicit old-peer compatibility default of `any` is an `any` requirement: `linear` drops merge commits; `single-commit`
preserves the net change in exactly one conventional commit. For `any`, merge the base in only if allowed by the
findings and workspace delivery conventions; otherwise rebase. For `linear` or `single-commit` never merge in the base
even if the forge offers it. For `unrebaseable` or `branch-rule/linear-history`, rebase and drop merge commits
regardless of allowed methods.

Push only the chunk's declared branch using the verified fetched remote SHA as an explicit lease:
`git push --force-with-lease=refs/heads/<branch>:<expected-remote-sha> origin HEAD:refs/heads/<branch>`. If it fails,
fetch and reassess; do not overwrite an unexpected tip. Check the shaped result before declaring it.

Track whether any hunk required a **semantic choice**.

### 2. Real defect

`check-failed`: a check the base does not share is red. If it looks intermittent, case 4. Otherwise do not fix it here:
capture which check failed and why in the `resolve-report`; your findings route back to build.

### 3. Foreign commit on the PR head

`foreign-head`: `delivery-findings/foreign-head` (`--node deliver`) names a commit on the PR head beyond the submitted
one and its base merges. Never select `resolved` over it: the commit has not been through verify, review, or
pre-release. Read what it changed. Do not adopt or overwrite the foreign commit. Ask a person and select `broken` until
ownership is resolved.

### 4. Flaky or intermittent CI check

A red check conclusion never clears on its own, so a failure you judge a flake is never answered `resolved` with no
change — investigate it. Read the failing job's or check's logs; compare with recent base-branch runs and other changes.
To confirm, wait via the configured forge tools for the run or pipeline to complete, then retry the failed jobs or
checks once, where supported and authorized. A retry that passes means a flaky test or harness, a defect in the suite:
name the test, failure, and likely cause in the `resolve-report` and select `broken`, so build fixes the flake at its
root. A retry that fails the same way is the change's own defect — case 2. If logs, waiting or retry are unavailable,
report that gap and the investigation done; never claim a retry or diagnosis that did not happen, nor bypass
authorization.

### 5. Self-clearing state

`land-error`, `forge-silent`, `merge-undecided`. Re-read it now. Change nothing and say so — valid only once every
repo's PR still open reads mergeable, or has only checks still running, and no check on its head is red.

## Declare every tip before you leave

If anything you did moved a repo's branch, push it and re-declare the new tip:
`blizzard runner artifact commit --repo <repo> --branch <branch> --commit <sha>` (`--env <id>` if the chunk holds more
than one environment). Re-declare every still-deliverable repo even when you changed nothing, including a no-op rebase
or no-code reconciliation; skip already-landed repos.

Submit what you found, which case it was, and what you did per repo as the node's `resolve-report` asset before you
declare done: run `blizzard runner artifact create --name resolve-report` with the content on stdin.

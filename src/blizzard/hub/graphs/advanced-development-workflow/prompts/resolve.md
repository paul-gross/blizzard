Preserve validated work; do not repeat verify, review or pre-release.

Read `blizzard runner artifact get delivery-findings --node deliver --content` and the `hub-log.land` log. Fetch each
repo’s effective base and declared branch. Reconcile findings with forge state; exclude already-landed repos. Follow the
`Cause:` mapping; inspect PRs and checks for clearance or earlier repairs.

Before any reattachment, rewrite or declaration, verify the newest per-environment `git_commit` declaration, expected
remote tip and chunk ownership, including tips just pushed. If uncertain, stop and ask; never adopt or overwrite foreign
work. Before any rewrite, including re-signing or merge removal, verify history is recognized; if missing or
unrecognized, stop and ask. Only the preamble’s old-peer default counts as `any`.

1. **Repair the branch.** Consolidate owned changes on fetched effective base according to captured history.

   - `linear`: Remove merge commits.
   - `single-commit`: Keep a nonempty delta in exactly one conventional commit.
   - `any`: Merge base only if both findings and workspace delivery conventions permit it; otherwise rebase.

   Never merge in base for constrained histories, even if offered. For `unrebaseable` or `branch-rule/linear-history`,
   always rebase without merges regardless of allowed methods. Record semantic choices in resolved hunks.

2. **Return a failing check to build.** Report a red `check-failed` not shared by base and its reason in
   `resolve-report`; do not fix it here. Use case 4 for suspected flakes.

3. **Establish ownership.** For `delivery-findings/foreign-head` (`--node deliver`), inspect the unvalidated commit
   beyond submitted head and its base merges. Never adopt or overwrite it. Ask a person; select `broken` until ownership
   is settled.

4. **Investigate a suspected flake.** A red conclusion cannot be `resolved` unchanged. Inspect failing logs and compare
   recent base-branch runs and other changes. Through forge tools, wait for the run to complete, then retry failed jobs
   or checks once if supported and authorized. If unavailable, report the gap and investigation; never claim a retry or
   diagnosis not made or bypass authorization. Same failure: case 2. Classify a different failure on its evidence.
   Passing retry: name the flaky test, failure and likely cause in `resolve-report`, select `broken` for build to
   repair.

5. **Recheck landing state.** Except verified base-contained no-code repos, report no change only if every open PR is
   mergeable or waiting only on running checks and none has a red head check.

Before publication, check strict history shape of every nonempty result against freshly fetched effective base,
including already-pushed branches and signature recovery. If base moves, re-fetch and reassess. For `single-commit`,
assess head-only shape; being behind base alone is not a shape violation.

If base contains all owned changes, do not create an empty commit. For no-code, re-declare the verified prior SHA only
if the declared remote branch points to that verified base-contained commit; otherwise lease-push the verified
base-contained result there only on a rewrite-authorizing route, verify the remote tip, then declare. Never move held
repos; otherwise ask if moving is unauthorized.

Push moved branches only to their declared destinations using the verified fetched SHA:
`git push --force-with-lease=refs/heads/<branch>:<expected-remote-sha> origin HEAD:refs/heads/<branch>`. If it fails,
fetch and reassess without overwriting unexpected work. Except held repos, re-declare the surviving pointer per repo,
including no-op rebases and no-code reconciliations; for a no-op use the verified prior SHA, never a foreign tip:
`blizzard runner artifact commit --repo <repo> --branch <branch> --commit <sha>`. Add `--env <id>` for multiple
environments.

Send each repo’s findings, case and action on stdin to `blizzard runner artifact create --name resolve-report`.

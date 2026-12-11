Skip already-landed repos. Route each remaining repo by its `Cause: <slug>` in `delivery-findings`, using the
accompanying forge response and links rather than the overall outcome.

- `held`: Leave this repo alone; another repo determined the outcome.
- `merge-conflict`: Update against base under case 1.
- `behind-base`: Inspect live state. Use case 1 if still behind, let deliver retry if cleared, otherwise ask.
- `unrebaseable`, `branch-rule/linear-history`: Use case 1: rebase owned commits without merge commits regardless of
  offered methods.
- `non-linear`, `multi-commit`: Use case 1 to reshape the consolidated owned delta on fetched effective base to the
  captured history.
- `check-failed`: Use case 2 unless the failure looks intermittent (case 4).
- `check-inherited`: Retry on head if the base check has recovered; otherwise ask.
- `checks-pending`, `branch-rule/required-check`: Investigate missing or unfinished checks and re-trigger where
  permitted; otherwise ask. These are not failures; never choose `broken` for them.
- `foreign-head`: Use case 3.
- `forge-silent`, `land-error`, `merge-undecided`: Use case 5. Inspect live state and let deliver retry only if cleared;
  otherwise ask.
- `branch-rule/signatures`: If workspace signing is available, re-sign owned commits, push and re-declare, subject to
  the history and ownership checks for every rewrite and declaration. Otherwise ask.
- `branch-rule/review`, `branch-rule/other`, `method-refused`: Ask a human to intervene on repo settings or rules.
- `credential`: Ask for human help with the unknown or retired credential or secret.
- `visit-refused`: If repo commits failed to converge, re-declare each surviving still-deliverable pointer; otherwise
  ask.

Give `blizzard runner ask` the repo, cause and forge response. Include the answer in `resolve-report`; never mark an
outstanding question `resolved`.

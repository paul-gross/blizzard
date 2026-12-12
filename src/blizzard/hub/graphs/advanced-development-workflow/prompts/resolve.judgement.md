# Resolve — judgement

Render your verdict on the delivery blocker. The `resolve-report` asset must be published before it — the diagnosis per
repo, what you changed, and whether any conflict hunk required a semantic choice.

Select `resolved` only when the change's semantics are untouched: every conflict was mechanical, or there was nothing to
fix at all — and only once every repo's PR still open reads mergeable, or its only blocker is checks now running with
none red, and no check on the head sha is red. A red check never clears on its own, so a check you judge flaky is never
`resolved` with no change. Exception to PR mergeability and head-check requirements: an affirmatively verified
base-contained no-code repo can proceed to deliver; do not apply this exception to other repos. Checks that never
finished or reported (`checks-pending`, `branch-rule/required-check`) are no defect: never `broken` for them alone. A
cause only a person can clear is never `resolved` until they have. A `check-inherited` check is `resolved` once its
retry, after the base's own check turned green, reads green; one the base still fails once a person is asked, and they
cannot clear, is `broken`, naming the base's check, so build repairs the base. This routes straight back to deliver,
skipping re-verification — only honest if no behavioral decision was made here. Entering from `retrospective`, the same
standard applies: select `resolved` once every repo needing an update is genuinely brought up to date with the base.

Select `substantive` when resolving required a semantic choice: the update is pushed, but the change re-earns its
verification before delivering again.

Select `broken` when the PR never went clean because CI exposed a defect — in the change itself, or a flaky test or
harness the re-run cleared; your `resolve-report` findings ride back into the build node.

Alongside your verdict, submit this node's retrospective: run `blizzard runner artifact create --name retrospective`
with a few honest lines on stdin — what went well, what didn't, and what the next node or run should know.

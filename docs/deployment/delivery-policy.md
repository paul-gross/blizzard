# Choosing a landing policy

Each repository selects its own policy; a delivery visit keeps the policy and project landing order it took at its first
turn. Configure it with `blizzard hub repo edit <repository> --policy <policy>`; see [repositories](./repositories.md)
for repository management and capability discovery.

| Policy            | Choose it when                                                                                                                                                    |
| ----------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `merge-on-checks` | The hub should open and update a pull request and merge it when its checks permit landing. This is the default.                                                   |
| `fast-forward`    | The hub should prove checks on a revision and advance the base without a pull request. A diverged base needs a proven merge candidate on `<work-branch>-landing`. |
| `park`            | A person should decide and merge a pull request. The hub observes the result rather than merging it.                                                              |

For fast-forward, configure push-triggered CI on ordinary work branches **and** `-landing` branches. Pull-request-only
CI cannot establish green checks on the revision the policy must prove. Branch protection must permit the hub's required
ref operations; a protection refusal escalates rather than bypassing it. A diverged candidate also needs forge support
for creating and deleting refs and merging into a branch. Configuration refuses a policy whose mandatory capabilities
are missing; a missing capability discovered during delivery escalates. Consult the forge capabilities before selecting
the policy.

## Required history

Set `blizzard hub repo edit <repository> --history linear` (or `--history single-commit`) to opt in; `--history any`
removes the requirement. A configuration document may set the same `history` field. `any` is the default and places no
additional history constraint. `linear` forbids merge commits among the head's commits not on the base; `single-commit`
requires exactly one such commit, with no merge commit.

The hub enforces these requirements on an unmerged pull request under `merge-on-checks`, not on `fast-forward` or
`park`, nor retroactively on an already merged pull request. `linear` uses rebase merge only, and `single-commit` uses
squash only. If the required method is disabled, delivery escalates `forge-config`, naming the configured methods,
without falling back to another method. The hub updates a behind strict-history branch by rebase. It waits when it
cannot establish a complete comparison or the base moves during the check, rather than treating incomplete evidence as
conforming.

Before merging a strict-history pull request, the hub rechecks the base and waits if it moved. An already merged pull
request can still be recovered.

The requirement is captured with each chunk's repository target, not with each delivery visit. Editing it does not
change a target already captured, even after a retry or restart; an uncaptured target takes the current setting at claim
or first delivery ([repositories](./repositories.md#how-delivery-uses-a-record)).

## Automatic pull request landing

With `history: any` on GitHub, `merge-on-checks` chooses among the repository's allowed merge methods: merge commit
first, then rebase merge, then squash. If a method is specifically refused as incompatible, it tries the next allowed
method at the same checked head. Repository settings govern availability; they are not additional Blizzard policy
settings or changes to the forge's capabilities.

With `history: any`, when a PR is behind, the hub updates it by merge when merge commits are enabled, otherwise by
rebase, including for a squash-only repository. An automatic rebase is admitted only when the hub can prove the
rewritten commits correspond to the authorized work; an unsupported or unprovable rewrite does not land. The hub reads
checks for the rewritten head independently; it does not reuse the prior head's results. Its checks must pass or be
neutral, or a successful empty read must be permitted by `allow_no_ci`, before landing. Rebase merge and squash can
produce a different landed revision; the hub records that actual revision without running checks again on it.

The first allowed method is the one the repository lands by, and no later method stands in for it on a head it cannot
land. When that method is rebase merge and GitHub reads the PR as not rebaseable — typically a branch that carries merge
commits — the hub bounces it through `conflict` at once with the cause `unrebaseable`, rather than waiting out the poll
timeout or squashing; a rebase merge GitHub refuses with "This branch can't be rebased" bounces the same way. When the
hub bounces a PR it judged — dirty, unlandable, a foreign head, failing checks — or reaches the poll timeout on a pass
that read the PR, `delivery-findings` names the repository's allowed merge methods, so the repair can bring the branch
up to date by a method that lands; a repair that finds no such line rebases.

With `history: any`, if no allowed method can be used, or none is allowed, the attempt ends at once with the cause
`method-refused`, whose findings name the allowed set and each method's refusal; inspect them and the repository's
GitHub settings. Earlier releases escalated this as `merge-method-refused`, which still appears on chunks escalated
then. Permission, protection, mergeability and conflict problems have their own causes and are not treated as method
fallback, except a linear-history refusal of a branch with no merge commit, which refuses only that method. After an
interrupted update or merge, delivery recovers using durable evidence and verifies the head rather than assuming the
operation succeeded. Inspect the PR and its findings before intervening.

## Why an attempt did not land

Every attempt that returns a chunk to an agent writes its own `delivery-findings`. Each repository that did not land has
a section opening with one line, `` Cause: `<slug>` ``, followed by the forge's sanitized answer and links. The agent
acts on that cause; some only a person can clear, and the agent asks one.

| Cause                                              | Meaning                                                                                                      | The hub                                                                                                                  |
| -------------------------------------------------- | ------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------ |
| `merge-conflict`                                   | The change, its update, or its candidate merge conflicts with the base.                                      | Ends the attempt through `conflict`.                                                                                     |
| `non-linear`                                       | The head contains a merge commit forbidden by the captured history requirement.                              | Ends the attempt through `conflict`; rebase the work and declare its new tip.                                            |
| `multi-commit`                                     | A `single-commit` target has more than one head-only commit.                                                 | Ends the attempt through `conflict`; consolidate the work and declare its new tip.                                       |
| `unrebaseable`                                     | The landing method cannot land the head; names the branch's merge commits when it read them all.             | Ends the attempt through `conflict`.                                                                                     |
| `branch-rule/linear-history`                       | A linear-history rule refused a branch carrying merge commits, or whose commits could not be read in full.   | Ends the attempt through `conflict`; through `failure` when the refusal named no rule and the branch's rules explain it. |
| `branch-rule/signatures`, `branch-rule/other`      | A signature rule, or another or unrecognised protection rule, refused the merge.                             | Ends the attempt through `failure`; a protected branch under `fast-forward` escalates `branch-protected`.                |
| `method-refused`                                   | No allowed merge method is usable, or none is allowed.                                                       | Ends the attempt through `failure`.                                                                                      |
| `check-failed`                                     | A check this change owns is red.                                                                             | Ends the attempt through `failure`.                                                                                      |
| `check-inherited`                                  | A red check the base shares, including one whose re-run was refused.                                         | Re-runs it once, then `inherited-failure`; a refused re-run ends the attempt through `failure`.                          |
| `foreign-head`                                     | The head carries a commit beyond the submitted one and its own base merges.                                  | Ends the attempt through `failure`.                                                                                      |
| `visit-refused`                                    | A repository was unresolved, unlinked or ambiguous, its commits never converged, or its action unknown.      | Ends the attempt through `failure`.                                                                                      |
| `credential`                                       | The forge refused the credential, or the credential or secret is unknown or retired.                         | Escalates if refused; `failure` if unavailable.                                                                          |
| `land-error`                                       | The land pass raised, overran, or could not record.                                                          | Ends the attempt through `failure`.                                                                                      |
| `branch-rule/review`, `branch-rule/required-check` | A required review, or a required check that never reported.                                                  | Waits; named if the poll timeout expires.                                                                                |
| `checks-pending`                                   | Reported checks unfinished, or none reported yet.                                                            | Waits; named if the poll timeout expires.                                                                                |
| `behind-base`, `merge-undecided`                   | Still behind the base; or a draft, mergeability not computed, or a refusal the hub cannot classify.          | Waits; named if the poll timeout expires.                                                                                |
| `forge-silent`                                     | No answer from the forge.                                                                                    | Waits; named if the final pass gets no answer.                                                                           |
| `held`                                             | Another repository decided the outcome, or its own escalation has no cause here (for example a closed park). | —                                                                                                                        |

A refusal at merge ends the attempt on the pass that sees it when only a change to the branch or the repository's
settings can clear it: the next poll could see nothing different. A linear-history refusal of a branch with no merge
commit is a refusal of that method, so under `history: any` the next allowed method is tried; if the forge does not
answer the read of the branch's commits, the attempt waits as `forge-silent`. A refusal naming several rules ends the
attempt if any one of them would. Repositories already landed stay landed.

## Checks and missing CI

`merge-on-checks` reads checks on the admitted PR head; `fast-forward` reads them on the revision to advance. By
default, both require at least one check, with every check passed or neutral. GitHub check runs and commit statuses both
count. Pending checks wait and failing checks follow the failure path; an unavailable or refused check read is not
evidence that CI is absent. Ensure the repository's forge token can read both kinds of GitHub result
([forge token](./repositories.md#the-forge-token)).

By default `allow_no_ci` is false, including on existing repositories migrated to this version. If a successful read
finds no checks, the hub records the first observation for that repository and SHA, then waits the repository's
[`no_ci_grace_seconds`](./repositories.md#no_ci_grace_seconds), 600 seconds when it sets none, for CI to register. If a
later read still finds no checks after that grace, it escalates `missing-checks`, identifying the repository, policy,
SHA, first observation time and the grace in force. A new SHA has its own grace period.

The node's overall pending deadline (`poll_timeout`) may expire first. Delivery then takes one final pass before giving
up: checks that have turned green land, and a parked change waiting on a person is not timed out. Work still pending
after that pass bounces as `poll-timeout`, and its findings open with the time waited, then say that no check failed
when that is what the pass read, or else which checks are red or that no check state was read, and list each unfinished
check. The exception is an empty observation with no later read that found checks: it escalates `missing-checks`, naming
that observation and saying the deadline expired before any check appeared. The final pass may not have read the forge
again, so inspect the forge and token permissions before deciding whether CI is missing.

For a repository intentionally without CI, explicitly opt in with `blizzard hub repo edit <repository> --allow-no-ci` or
`allow_no_ci: true` in its configuration document. Reverse it with `--no-allow-no-ci` or `allow_no_ci: false`. This
permits a successful empty check read for either automatic policy; it does not turn failed, pending, or unreadable
checks green. `park` leaves the merge decision to a person.

The delivery visit snapshots the policy, this setting, the no-CI grace and landing order on its first turn, and retains
them across retries and hub restarts. Editing a repository does not change an already waiting visit. After fixing CI or
enabling the opt-in, requeue the escalated chunk for a fresh visit that takes the current settings. Alternatively,
inspect and merge the pull request manually where appropriate, then requeue so delivery can observe the result. See
[chunk control verbs](./control-verbs.md#notes-to-later-sessions) for requeue and notes; verify what actually landed
before using hand-completion.

Parked changes remain `delivering` while the hub polls and yields the branch between polls. Merge the linked pull
request on the forge; the hub records the revision the merge actually produced and continues, even if the pull request's
final head differs from the worker's commit. A differing head is noted as changed-head evidence, not attributed to
anyone. Closing it without merging escalates. Set `--park-timeout <hours>` on a `park` repository to bound human review;
the default is 168 hours. A review timeout escalates to a person. The node's ordinary pending poll timeout applies to
consecutive pending work, not the parked review wait.

Before rolling back to a build that cannot understand these policies or parked waits, settle affected deliveries and
restore repository policies to ones that build supports. Inspect open parked changes and decide their disposition rather
than assuming a rollback merges or closes them. Fast-forward candidate cleanup is best effort after the landing record:
inspect orphan `<work-branch>-landing` refs and prune them only after confirming no active delivery needs them.

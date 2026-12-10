# Resolve — entry from a deliver bounce

Each repository's section of `delivery-findings` opens with a line `` Cause: `<slug>` ``, followed by the forge's own
answer and links. Act on each repository's cause, not on the outcome name alone:

| Cause                                                       | Action                                                                                                                                                                |
| ----------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `merge-conflict`                                            | Case 1: bring the branch up to date with the base.                                                                                                                    |
| `unrebaseable`, `branch-rule/linear-history`                | Case 1 by rebase: rebase the chunk's own commits onto the base, dropping every merge commit, whatever methods are allowed.                                            |
| `non-linear`, `multi-commit`                                | Case 1: shape the consolidated chunk-owned delta on the fetched effective base to the captured history requirement.                                                   |
| `check-failed`                                              | Case 2, or case 4 if it looks intermittent.                                                                                                                           |
| `check-inherited`                                           | The base is red, which this change cannot fix: if its check has since turned green, retry it on the head; else ask a person.                                          |
| `foreign-head`                                              | Case 3.                                                                                                                                                               |
| `checks-pending`, `branch-rule/required-check`              | Nothing failed — never select `broken` for this. Find out why the checks never finished or never reported, re-trigger them where the forge allows, else ask a person. |
| `branch-rule/signatures`                                    | Re-sign the chunk's commits where the workspace signs commits, push, and re-declare the tip; else ask a person.                                                       |
| `branch-rule/review`, `branch-rule/other`, `method-refused` | Only a person can change the repository's rules or settings: ask one.                                                                                                 |
| `credential`                                                | A credential or secret is unknown or retired: ask a person.                                                                                                           |
| `visit-refused`                                             | If the repositories' commits never converged, re-declare every tip; else ask a person.                                                                                |
| `forge-silent`, `land-error`, `merge-undecided`             | Case 5: re-read the state now; if it has cleared, deliver retries; else ask a person.                                                                                 |
| `behind-base`                                               | Re-read the state now; if the branch is still behind, case 1; if it has cleared, deliver retries; else ask a person.                                                  |
| `held`                                                      | Nothing to do in that repository: another repository decided the outcome.                                                                                             |

Ask a person with `blizzard runner ask`, naming the repository, the cause, and the forge's answer; carry their reply
into the `resolve-report`. A cause asked about and still unresolved is never `resolved`.

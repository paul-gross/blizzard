# Contributing

## Read first

- [winter-fleet-context](https://github.com/c5xlabs/winter-fleet-context/blob/master/index.md): the domain model, the
  architecture and the standards a change is written and reviewed against
- [changes/README.md](./changes/README.md): when a change owes a change note, and how to write one

## Delivery

- **Landing**: pull request. Every change to `master` arrives through one, a maintainer's included, because deployed
  fleets and the next release are cut from this branch. Most are opened and landed by the fleet itself.
- **History**: merge commits, on a protected branch that refuses force pushes and deletion. A change keeps the exact
  commits its agents tested, and `master` records where it was joined. A maintainer may rebase a short change instead.
- **Required checks**: the merge gate, the upper test tiers, the store baseline and the upgrade rehearsal, enforced on
  pull requests. No approval is required: the workflow graph reviews a change before it is opened.

## Commit messages

Conventional Commits with the part of the application as the scope, such as `hub`, `runner`, `web`, `cli` or `tests`.

## Checks

A change passes the verification methods in the
[verifiability matrix](https://github.com/c5xlabs/winter-fleet-context/blob/master/verification/blizzard.md) before it
lands. `mise run gate` runs the merge gate locally, and [docs/ci.md](./docs/ci.md) explains it.

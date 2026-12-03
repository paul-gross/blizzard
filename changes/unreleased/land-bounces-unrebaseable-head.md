---
kind: fixed
---

A pull request that a rebase-landing repository cannot rebase — typically because its branch carries merge commits — now
bounces through `conflict` at once, naming `unrebaseable`, instead of waiting out the delivery poll timeout. A rebase
merge GitHub refuses with "This branch can't be rebased" bounces the same way and never falls back to squash. Delivery
findings for a `conflict` or `failure` now name the repository's allowed merge methods, and the
advanced-development-workflow `resolve` node rebases rather than merging the base in wherever merge commits are not
allowed.

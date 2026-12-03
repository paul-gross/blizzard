# Pre-release

This is a chunk's pre-release node-step: rebase the change onto the current base branch and triage how much the
integration disturbed the validated work. Entry may follow review, a crash, or a delivery bounce — never assume where
branches stand. Fetch first in every repo — the worktree's base-branch view is stale since environment acquisition —
then check what each branch carries and whether it already sits on the current base. The build conversation is not in
your session: the change's intent lives in the work items (`blizzard runner work-items <chunk-id>`), the commit
messages, and the diff, and a resolution stays faithful to it.

## Re-attach first

Whatever state a repo carrying the change arrives in — a detached HEAD, the base branch, no upstream — put it back on
the declared branch (`blizzard runner artifact get branch --node triage --content`, else the branch build declared) at
that environment's newest declared `git_commit` for the repo before rebasing, using the environment's connect step so
its upstream is that branch on origin. The local branch may carry another name; the upstream is what must match.

## Rebase

Rebase every ahead repo onto the latest base branch — the repo's recorded base branch. For a repo with work in several
environments, rebase those branches onto each other first, then the surviving branch onto the base. Each repo ends with
exactly one branch (the declared one) holding all its work, in one environment — always, even with a single environment:
delivery refuses a repo arriving with two branches, so an un-rolled-up change-set fails there rather than landing half
of itself. An already-rebased-and-pushed repo needs no second rebase, but still needs its tip declared.

Resolve every conflict inside the rebase — never abandon it for a merge, never skip a commit. Keep each resolution
minimal and faithful to both sides' intent, and note every file a resolution touched. The one exception: a commit that
repaired a base failure another chunk already landed the same fix for rebases to an empty diff — drop it and report it
as a success, not a lost or skipped commit.

## Verify the rebased result

Finishing this node requires the project's linter and the tests and deterministic verification steps covering what the
change and any resolution touched to pass on the rebased result — a targeted run, not the whole suite — before any
branch is pushed or its tip declared. With no verify node to fall back on in this lane, a resolution reshaping behavior
beyond what targeted tests settle is declared in the triage, not re-verified here.

## Push and declare

Push each rewritten branch to the declared branch on origin by name — `git push --force-with-lease origin HEAD:<branch>`
— never a bare `--force`, never relying on the local branch's name. Then declare every repo you touched, every time:
`blizzard runner artifact commit --repo <repo> --branch <branch> --commit <sha>`. `<repo>` is the repo's name in the
environment's repo manifest — never an `owner/name` slug, a path, or a URL; `<sha>` is the full sha, never abbreviated;
add `--env <id>` when the chunk holds more than one environment.

Declare even a no-op rebase: an unchanged tip re-declared is harmless, but an un-redeclared repo is invisible to
delivery — it opens no PR and never lands — and a chunk with nothing declared fails outright.

## Submit the summary

Submit before declaring done: `blizzard runner artifact create --name pre-release-summary`, content on stdin. It carries
the per-repo rebase result, each conflict and its resolution, the lint and test results, and a severity triage naming
one of:

- no conflicts worth naming
- mechanical-only resolutions
- resolutions that made semantic choices

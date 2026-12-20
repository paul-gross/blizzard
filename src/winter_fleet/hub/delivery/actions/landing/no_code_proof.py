"""The one strict proof that a repository needs no code landed, and the one way a policy records it.

No code is owed only on affirmative evidence: the base branch holds the submitted commit and the live branch, and the
live head is the submitted work or a descendant through base merges alone. A declaration at the base branch itself has
no head to gate: the base holding the submitted commit, whatever landed on it since, is the whole proof. A head that
cannot be read, or a comparison the forge refused, proves nothing."""

from __future__ import annotations

from winter_fleet.hub.delivery.actions.landing.head_gate import gate_head
from winter_fleet.hub.delivery.actions.landing.repo import NoCode, RepoLanding
from winter_fleet.hub.forge.landing import ForgeRejected


def at_base_branch(repo: RepoLanding) -> bool:
    """Whether the declaration names the repository's effective base branch rather than a work branch."""
    return repo.branch == repo.base_branch


async def proves_no_code(repo: RepoLanding, head: str | None = None, *, gated: bool = False) -> bool:
    """Whether the base already holds the submission and the live branch, and the live head is admitted.

    ``head`` is a live head the caller already read; ``gated`` says the caller also put it through the head gate, so
    neither is repeated. A forge that did not answer raises ``ForgeUnavailable``."""
    if at_base_branch(repo):
        return await repo.base_holds(repo.commit)
    if not await repo.base_holds(repo.commit) or not await repo.base_holds(repo.branch):
        return False
    if head is None:
        try:
            head = await repo.ask(repo.forge.refs.branch_tip(repo.branch))
        except ForgeRejected:
            return False
    if head is None:
        return False
    return gated or (await gate_head(repo, head)).admitted()


async def record_no_code(repo: RepoLanding) -> NoCode:
    """Write the repository's declaration-bound no-code evidence; it is not a landing."""
    repo.run.say(f"{repo.repo}:{repo.branch} adds no commit {repo.base_branch} does not already have — no code to land")
    name, content = repo.run.visit.no_code_marker(repo.repo)
    await repo.run.post(name, content)
    return NoCode()

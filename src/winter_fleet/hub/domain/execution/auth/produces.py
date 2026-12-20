"""Produces-artifact authorization — the hub-side backstop on a node's ``produces:``
declaration.

The backstop against a submission carrying no explicit attachment and no covering git
commit for a declared name. Its coverage predicate is shared via
:class:`~winter_fleet.foundation.completion_gates.Coverage`, so the two models cannot drift."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from winter_fleet.foundation.completion_gates import Coverage
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.roles import domain_model
from winter_fleet.hub.domain.execution.submissions import CompletionArtifact
from winter_fleet.hub.domain.graph.model import Node

_log = get_logger("winter_fleet.hub.produces_auth")

# The produces-artifact rollout brake, separate from the route-token brake — `warn`
# logs a `produces:` name with no attachment and proceeds; `enforce` rejects it.
PRODUCES_WARN = "warn"
PRODUCES_ENFORCE = "enforce"


@domain_model
@dataclass(frozen=True)
class Produces:
    """A node's ``produces:`` declaration judged against one submission's artifacts —
    already-loaded values only (``bzh:domain-takes-objects``)."""

    node: Node
    artifacts: Sequence[CompletionArtifact]

    def rejection(self, *, mode: str) -> str | None:
        """A failure detail to reject with under ``enforce``, naming every spec the
        submission does not cover per its declared kind, or ``None`` to
        proceed — under ``warn`` a gap is logged and proceeds."""
        if not self.node.produces:
            return None
        missing = [spec.name for spec in Coverage(self.artifacts).unmet(self.node.produces)]
        if not missing:
            return None
        if mode == PRODUCES_ENFORCE:
            return (
                f"node `{self.node.name}` declares produces {missing} with no explicit "
                f"`winter runner artifact create` and no covering git commit"
            )
        _log.warning(
            "produces check failed: missing explicit attachment or covering commit",
            node=self.node.name,
            missing=missing,
        )
        return None

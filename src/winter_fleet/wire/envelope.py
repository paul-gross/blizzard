"""The node envelope and the apply-response.

The **envelope** is what a node-step is worked from: the pre-prompt (base prompt + any arrival
addendum, already inlined), the node's config, the chunk's work refs, node-scope artifacts resolved
latest-by-epoch, and the mint's immutable graph-scope declarations. The **apply-response** is a
completion's reply — the next envelope, a hub-node takeover signal, or a failure."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel

from winter_fleet.foundation.artifacts import ArtifactKind, ArtifactScope
from winter_fleet.foundation.flags import FlagGuarded
from winter_fleet.foundation.node_steps import ApplyOutcome, Executor, JudgedBy, RunnerMode, SessionMode
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.base import WireModel
from winter_fleet.wire.graph import ProducesEntry, RotatePolicyView
from winter_fleet.wire.vocabulary import OPEN, DeclaredClosed

#: A runner that cannot read how a node-step runs would run it wrongly, so a gained value stays a break.
DISPATCH_CLOSED = DeclaredClosed("the runner dispatches the node-step on it")
#: A runner materializes an envelope artifact by its kind; an unknown kind has no materialization to fall back on.
ARTIFACT_CLOSED = DeclaredClosed("the runner materializes the artifact by its kind")


class EnvelopeArtifact(WireModel):
    """One artifact carried into a node-step, resolved latest-by-epoch."""

    name: str
    kind: Annotated[ArtifactKind, ARTIFACT_CLOSED]
    node_name: str
    epoch: int
    # git_commit variant
    repo: str | None = None
    branch_name: str | None = None
    commit_hash: str | None = None
    # asset variant
    content: str | None = None


class GraphArtifact(BaseModel):
    """One graph-scoped artifact baked into the mint — the inlined content of a graph's
    ``artifacts:`` entry, carried alongside every envelope for that graph."""

    name: str
    kind: Annotated[ArtifactKind, ARTIFACT_CLOSED]
    content: str


class WorkerArtifact(WireModel):
    """One artifact, node- or graph-scoped. A node-scope row names its producing node and
    epoch — the newest epoch unless the read named one or asked for every epoch; a graph-scope
    row is one of the pinned graph mint's own baked-in declarations and carries neither, since
    no node-step produced it."""

    scope: Annotated[ArtifactScope | Unrecognized, OPEN]
    name: str
    kind: Annotated[ArtifactKind | Unrecognized, OPEN]
    node_name: str | None = None
    epoch: int | None = None
    # git_commit variant
    repo: str | None = None
    branch_name: str | None = None
    commit_hash: str | None = None
    # asset variant
    content: str | None = None


class EnvelopeChoice(WireModel):
    """A selectable outcome the worker's judgement may emit."""

    name: str
    description: str
    # Whether this choice is gated on green checks; `False` leaves it ungated.
    requires_checks: bool = False


class NodeConfig(WireModel):
    """The node's invariant identity for this step."""

    node_id: str
    node_name: str
    executor: Annotated[Executor, DISPATCH_CLOSED]
    mode: Annotated[RunnerMode | None, DISPATCH_CLOSED] = None
    session: Annotated[SessionMode, DISPATCH_CLOSED]
    # The session reference target; ``None`` means bare ``resume`` or ``fresh``.
    session_source: str | None = None
    # The declared pool this node-step belongs to; ``None`` for a node that names its session by node or bare.
    session_name: str | None = None
    # The prioritized model preference list and the effort, already merged — opaque preference strings
    # an adapter resolves (`bzh:pluggable-seams`). Empty / ``None`` *expresses no preference*.
    session_model: list[str] = []
    session_effort: str | None = None
    # The resolved acceptable harness set, `session_model`'s shape.
    session_harnesses: list[str] = []
    # The pool's rotation bounds; ``None`` when none were authored — nothing bounds the lineage.
    session_rotate: RotatePolicyView | None = None
    # The declared pool's compaction window, opaque like ``session_effort`` — ``None`` expresses no
    # preference. Declaration-only, like ``session_rotate``: no chunk-level default fallback.
    session_compaction_window: str | None = None
    judged_by: Annotated[JudgedBy, DISPATCH_CLOSED]
    checks: list[str] = []
    # Where this node's checks run, relative to the leased env's workdir, and the per-check
    # timeout.
    checks_cwd: str | None = None
    checks_timeout: int | None = None
    # The wall-clock bound on one attempt, in seconds; null defers to the runner's default.
    time_limit_seconds: int | None = None
    produces: list[ProducesEntry] = []
    retries_max: int | None = None
    # Nudges per attempt for unmet ``produces:``; ``None`` leaves it to the runner's setting.
    nudges: int | None = None
    # Whether this node's agent acts on the hub.
    acts_on_hub: Annotated[bool, FlagGuarded("agent-access")] = False
    choices: list[EnvelopeChoice] = []


class NodeEnvelope(WireModel):
    """Everything needed to work one node-step."""

    chunk_id: str
    graph_id: str
    # The pinned graph's name; an envelope that names none parses as ``None``.
    graph_name: str | None = None
    epoch: int
    node: NodeConfig
    # The pre-prompt: base prompt + inlined arrival addendum. ``None`` where there is no worker prompt.
    prompt: str | None
    judgement_prompt: str | None
    # Each entry carries ``source`` and ``ref``, plus the source-native ``label`` when a configured source renders one.
    work_refs: list[dict[str, str]] = []
    artifacts: list[EnvelopeArtifact] = []
    # The pinned mint's graph-scoped `artifacts:` declarations, empty for a graph that
    # declares none.
    graph_artifacts: list[GraphArtifact] = []


class ApplyResponse(WireModel):
    """The response to a completion submission. Exactly one of ``next_envelope`` (when ``outcome ==
    next``) or ``detail`` (on a non-advancing outcome) is meaningful; ``outcome`` discriminates."""

    outcome: Annotated[ApplyOutcome | Unrecognized, OPEN]
    next_envelope: NodeEnvelope | None = None
    detail: str | None = None

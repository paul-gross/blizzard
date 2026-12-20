"""The review-findings delivery node-step's use case — short-circuit a replay, read the
chunk's review-finding delta, validate, and materialize. Every decision is
`src/winter_fleet/hub/domain/garden/review/validation.py`'s or
`src/winter_fleet/hub/domain/garden/review/materialize.py`'s; this module only orders the reads and the write."""

from __future__ import annotations

from winter_fleet.hub.domain.chunk.model import Chunk
from winter_fleet.hub.domain.chunk.ports.artifacts import IReadChunkArtifactsRepository
from winter_fleet.hub.domain.garden.formats import IGardenFormats
from winter_fleet.hub.domain.garden.review.materialize import (
    ReviewFindingsMaterialize,
    ReviewFindingsOutcome,
    review_replay_outcome,
)
from winter_fleet.hub.domain.garden.review.validation import (
    require_review_delta,
    validate_review_findings,
)
from winter_fleet.hub.domain.graph.actions import REVIEW_FINDING_DELTA_ARTIFACT
from winter_fleet.hub.domain.graph.model import Node


class ReviewFindingsRecorder:
    """Records a chunk's review-findings delivery. Raises
    :class:`~winter_fleet.hub.domain.garden.review.validation.ReviewFindingsRejected` when the
    chunk carries no review-finding delta or it fails validation, nothing written."""

    def __init__(
        self,
        *,
        artifacts: IReadChunkArtifactsRepository,
        materialize: ReviewFindingsMaterialize,
        formats: IGardenFormats,
    ) -> None:
        self._artifacts = artifacts
        self._materialize = materialize
        self._formats = formats

    def record(self, *, chunk: Chunk, node: Node, epoch: int) -> ReviewFindingsOutcome:
        """Deliver `chunk`'s newest review-finding delta from `(node, epoch)`. The replay
        check comes first, so a recorded chunk answers ``ALREADY_RECORDED`` without
        re-reading its artifact."""
        replay = review_replay_outcome(recorded=self._materialize.already_delivered(chunk=chunk))
        if replay is not None:
            return replay
        artifact = require_review_delta(
            self._artifacts.latest_artifact(chunk.chunk_id, REVIEW_FINDING_DELTA_ARTIFACT), chunk_id=chunk.chunk_id
        )
        validated = validate_review_findings(self._formats.review_delta(REVIEW_FINDING_DELTA_ARTIFACT, artifact.data))
        return self._materialize.deliver(validated, chunk=chunk, node=node, epoch=epoch)

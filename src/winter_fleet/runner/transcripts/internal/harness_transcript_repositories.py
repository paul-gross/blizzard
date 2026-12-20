"""Adapts the harness registry to the transcript service's per-owner repository seam
(``bzh:dependency-inversion``) — the internal construction of
:class:`~winter_fleet.runner.transcripts.internal.projected_transcript_repository.ProjectedTranscriptRepository`
belongs here, at the composition root's own wiring, never inside ``src/winter_fleet/runner/transcripts/service.py``."""

from __future__ import annotations

from winter_fleet.runner.harness.registry import IHarnessTranscriptSourceRegistry
from winter_fleet.runner.transcripts.internal.projected_transcript_repository import ProjectedTranscriptRepository
from winter_fleet.runner.transcripts.repository import IReadTranscriptRepository, ITranscriptRepositoryResolver


class HarnessTranscriptRepositories:
    """Implements :class:`ITranscriptRepositoryResolver` over an injected
    :class:`IHarnessTranscriptSourceRegistry` — resolving an owner projects its raw transcript source
    through :class:`ProjectedTranscriptRepository` fresh on every call."""

    def __init__(self, harnesses: IHarnessTranscriptSourceRegistry, root: str | None = None) -> None:
        self._harnesses = harnesses
        self._root = root

    def transcript_repository(self, harness_id: str) -> IReadTranscriptRepository:
        return ProjectedTranscriptRepository(self._harnesses.transcript_source(harness_id).at_root(self._root))


# Typecheck-time Protocol/adapter conformance sentinel
# (`exemplars/python/exemplar/hub/store/internal/permit_store.py`).
_transcript_repository_resolver_conforms: type[ITranscriptRepositoryResolver] = HarnessTranscriptRepositories

"""The transcripts area's aliases onto the runner store adapters it is handed, and its service's host-free
declaration."""

from __future__ import annotations

from winter_fleet.foundation.registry.interface import Lifetime, Ref, Registry, port, unsupplied
from winter_fleet.runner.transcripts.invocation_boundaries import (
    IReadInvocationBoundaryRepository,
    IWriteInvocationBoundaryRepository,
)
from winter_fleet.runner.transcripts.ledger import IReadTranscriptLedgerRepository, IWriteTranscriptLedgerRepository
from winter_fleet.runner.transcripts.service import TranscriptService


def register_runner_store_ports(
    registry: Registry,
    invocation_boundaries: Ref[IWriteInvocationBoundaryRepository],
    transcript_ledger: Ref[IWriteTranscriptLedgerRepository],
) -> None:
    """Alias this area's runner ports onto the runner's adapters handed by the process root."""
    registry.alias(port(IReadInvocationBoundaryRepository), invocation_boundaries)
    registry.alias(port(IWriteInvocationBoundaryRepository), invocation_boundaries)
    registry.alias(port(IReadTranscriptLedgerRepository), transcript_ledger)
    registry.alias(port(IWriteTranscriptLedgerRepository), transcript_ledger)


def register_host_free(registry: Registry) -> None:
    """Declare each runner child's transcript service unsupplied, for the host-free graph."""
    registry.factory(unsupplied(TranscriptService, label="transcript service"), lifetime=Lifetime.RUNNER)

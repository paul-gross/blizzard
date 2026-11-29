"""The transcripts area's aliases onto the runner store adapters it is handed."""

from __future__ import annotations

from blizzard.foundation.registry.interface import Ref, Registry, port
from blizzard.runner.transcripts.invocation_boundaries import (
    IReadInvocationBoundaryRepository,
    IWriteInvocationBoundaryRepository,
)
from blizzard.runner.transcripts.ledger import IReadTranscriptLedgerRepository, IWriteTranscriptLedgerRepository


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

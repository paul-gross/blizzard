"""The byte bounds a Claude Code transcript read stays within — ``[claude_code.transcript]``."""

from __future__ import annotations

from dataclasses import dataclass

from winter_fleet.foundation.roles import domain_model


@domain_model
@dataclass(frozen=True)
class TranscriptLimits:
    """How far one transcript read may reach; each field's default is its key's declared default."""

    #: The tail cap on any ONE file a cold read touches. **Not** a bound on peak in-memory
    #: footprint: normalization multiplies raw bytes read by a measured 4-5x.
    max_file_bytes: int = 64 * 1024 * 1024
    #: One forward read's total bytes, also spent as a cold read's sidecar fan-out gate —
    #: checked before admitting a sidecar, not debited as it reads.
    max_batch_bytes: int = 8 * 1024 * 1024
    #: The first tail window a context read scans before it widens.
    context_tail_bytes: int = 1024 * 1024


#: The limits every key declares by default.
DEFAULT_TRANSCRIPT_LIMITS = TranscriptLimits()

__all__ = ["DEFAULT_TRANSCRIPT_LIMITS", "TranscriptLimits"]

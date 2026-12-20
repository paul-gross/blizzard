"""A production-shaped lease mint for test seeds — the one way a test writes a lease.

``record_mint`` commits the lease, its mint owner and its rendered ``lease.minted`` fact together; a test seeds
through it so no lease is ever half-written. The lease's capability token is the token store's, recorded apart.
"""

from __future__ import annotations

import json

from winter_fleet.foundation.fact_kinds import LEASE_MINTED
from winter_fleet.runner.harness.claude_code.section import CLAUDE_CODE_HARNESS_ID
from winter_fleet.runner.hub.outbound_buffer import lease_minted_payload
from winter_fleet.runner.leases.model import NewLease, NewMint


def new_mint(
    lease: NewLease,
    *,
    harness_id: str | None = CLAUDE_CODE_HARNESS_ID,
    route_token: str | None = None,
) -> NewMint:
    """The full mint of ``lease``: the ordinary mint's owner (``None`` only for an escalation-only mint) and the
    ``lease.minted`` fact production's renderer produces."""
    payload = lease_minted_payload(lease.chunk_id, lease.lease_id, epoch=lease.epoch, route_token=route_token)
    return NewMint(
        lease=lease,
        harness_id=harness_id,
        fact_kind=LEASE_MINTED,
        fact_payload=json.dumps(payload),
    )

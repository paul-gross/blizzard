"""The operator area's host-free declarations."""

from __future__ import annotations

from blizzard.foundation.registry.interface import Lifetime, Registry, unsupplied
from blizzard.runner.operator.attachments import AttachmentService
from blizzard.runner.operator.requeue import RequeueService


def register_host_free(registry: Registry) -> None:
    """Declare each runner child's attachment and requeue services unsupplied, for the host-free graph."""
    registry.factory(unsupplied(AttachmentService, label="attachment service"), lifetime=Lifetime.RUNNER)
    registry.factory(unsupplied(RequeueService, label="requeue service"), lifetime=Lifetime.RUNNER)

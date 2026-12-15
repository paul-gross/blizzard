"""The decoding of an external-subscription usage fact's payload, shared by the runner lane and the host lane."""

from __future__ import annotations

import json
import re

from blizzard.foundation import fact_payloads as bodies
from blizzard.foundation.logging import get_logger
from blizzard.hub.domain.runners.registration import ExternalSubscriptionUsageWindow

_log = get_logger("blizzard.hub.usage_facts")
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")


def external_usage_windows_json(raw: list[object], *, owner_id: str, slug: str) -> str:
    """The complete usage windows from a fact; malformed entries are omitted at intake.

    Instants are normalized to UTC here, so a naive or offset ``resets_at`` is stored
    already-UTC rather than repaired on every later read (``bzh:utc-instants``)."""
    windows: list[dict[str, object]] = []
    for entry in raw:
        window = ExternalSubscriptionUsageWindow.admitted(entry)
        if isinstance(window, str):
            _log.warning("dropped malformed external usage window", owner_id=owner_id, slug=slug, reason=window)
            continue
        windows.append(window.stored)
    return json.dumps(windows)


def subscription_identity(fact: bodies.UsageSampled | bodies.UsageMissed) -> tuple[str, str] | None:
    """An external-subscription usage fact's ``(slug, name)`` — ``None`` without a non-empty
    string slug; the name defaults to the slug."""
    slug = fact.slug
    if not isinstance(slug, str) or not slug:
        return None
    return slug, fact.name or slug


def usage_fingerprint(fact: bodies.UsageSampled) -> str | None:
    """A usage sample's account fingerprint — ``None`` unless a 64-character lowercase hex string, so a missing or
    malformed value stores nothing while the sample itself still lands."""
    fingerprint = fact.fingerprint
    if not isinstance(fingerprint, str) or _FINGERPRINT.fullmatch(fingerprint) is None:
        return None
    return fingerprint


def usage_miss_reason(fact: bodies.UsageMissed) -> str | None:
    """A usage miss's reason, kept raw whether or not the hub recognizes it; ``None`` unless a non-blank string."""
    reason = fact.reason
    if not isinstance(reason, str) or not reason.strip():
        return None
    return reason

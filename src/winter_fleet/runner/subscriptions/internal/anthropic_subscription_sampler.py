"""The Anthropic (Claude Code) subscription-sampler binding (``bzh:pluggable-seams``).

Implements :class:`~winter_fleet.runner.subscriptions.subscription_sampler.ISubscriptionSampler`
against Claude Code's own OAuth usage endpoint, independent of the coding-harness adapter."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import httpx2

from winter_fleet.foundation.clock import IClock
from winter_fleet.foundation.instants import epoch_millis_instant, iso_utc
from winter_fleet.foundation.logging import get_logger
from winter_fleet.foundation.subscription_miss import SampleMissReason
from winter_fleet.foundation.untyped import as_table
from winter_fleet.runner.subscriptions.internal.account_fingerprint import anthropic_fingerprint
from winter_fleet.runner.subscriptions.internal.reset_instants import reset_instant
from winter_fleet.runner.subscriptions.subscription_sampler import (
    ANTHROPIC_DEFAULT_CREDENTIALS_PATH,
    ExternalSubscriptionUsageSnapshot,
    ExternalSubscriptionUsageWindow,
    ISubscriptionSampler,
    SampleMiss,
    credential_lapsed,
)

_log = get_logger("winter_fleet.runner.harness")

# The subscription-usage seam — the API host and the shared credential file
# the harness's own login writes. Both overridable via the constructor.
DEFAULT_USAGE_API_BASE = "https://api.anthropic.com"

_USAGE_PATH = "/api/oauth/usage"
_USAGE_OAUTH_BETA_HEADER = "oauth-2025-04-20"
_USAGE_TIMEOUT_SECONDS = 5.0

# The label and fixed length each source-body key maps to, so no caller has
# to hardcode the window -> seconds mapping itself.
_USAGE_WINDOW_SPECS: tuple[tuple[str, str, int], ...] = (
    ("five_hour", "5h", 18_000),
    ("seven_day", "7d", 604_800),
)


class AnthropicSubscriptionSampler:
    """Samples a Claude Code OAuth subscription's rate-limit utilization. Never raises."""

    def __init__(
        self,
        *,
        credentials_path: str | None = None,
        usage_api_base: str = DEFAULT_USAGE_API_BASE,
        http_client: Callable[[], httpx2.Client],
        clock: IClock,
    ) -> None:
        # `credentials_path` is read-only here; the caller supplies the (shared) client.
        self._credentials_path = credentials_path or ANTHROPIC_DEFAULT_CREDENTIALS_PATH
        self._usage_api_base = usage_api_base
        self._http_client = http_client
        self._clock: IClock = clock

    @property
    def credentials_path(self) -> str:
        return self._credentials_path

    @property
    def http_client(self) -> Callable[[], httpx2.Client]:
        return self._http_client

    def sample(self) -> ExternalSubscriptionUsageSnapshot | SampleMiss:
        credential = self._read_credential()
        if isinstance(credential, SampleMiss):
            return credential
        access_token, fingerprint = credential
        try:
            resp = self._http_client().get(
                f"{self._usage_api_base}{_USAGE_PATH}",
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "anthropic-beta": _USAGE_OAUTH_BETA_HEADER,
                    "Content-Type": "application/json",
                },
                timeout=_USAGE_TIMEOUT_SECONDS,
            )
        except httpx2.HTTPError as exc:
            # Covers both a timeout and a connection failure: a best-effort diagnostic
            # sample, never a spawn/resume failure.
            _log.warning("external subscription usage sample failed: request error", detail=str(exc))
            return SampleMiss(SampleMissReason.ENDPOINT_UNREACHABLE)
        if not resp.is_success:
            _log.warning("external subscription usage sample failed: non-2xx response", status_code=resp.status_code)
            # A 401 here is the token-lapsed-mid-flight path: the file's own `expiresAt`
            # hadn't caught up yet, but the provider has already refused it.
            if resp.status_code == 401:
                return SampleMiss(SampleMissReason.CREDENTIAL_LAPSED)
            return SampleMiss(SampleMissReason.ENDPOINT_UNREACHABLE)
        try:
            payload = resp.json()
        except ValueError as exc:
            _log.warning("external subscription usage sample failed: unparseable response body", detail=str(exc))
            return SampleMiss(SampleMissReason.RESPONSE_UNPARSEABLE)
        body = as_table(payload)
        if body is None:
            _log.warning(
                "external subscription usage sample failed: unexpected response shape",
                body_type=type(payload).__name__,
            )
            return SampleMiss(SampleMissReason.RESPONSE_UNPARSEABLE)
        windows = self._parse_usage_windows(body)
        not_started = self._not_started_windows(body)
        if not windows and not not_started:
            _log.warning("external subscription usage sample failed: no parseable windows in response")
            return SampleMiss(SampleMissReason.RESPONSE_UNPARSEABLE)
        return ExternalSubscriptionUsageSnapshot(
            sampled_at=self._clock.now(),
            windows=tuple(windows),
            unlimited=self._unlimited_windows(body),
            not_started=not_started,
            fingerprint=fingerprint,
        )

    @staticmethod
    def _unlimited_windows(body: dict[str, object]) -> tuple[str, ...]:
        """The label of every window ``body`` carries as an explicit ``null`` — the plan imposes no such limit, as the
        top plan reports ``five_hour: null``. An absent key is not one: it says nothing about the plan."""
        return tuple(label for key, label, _ in _USAGE_WINDOW_SPECS if key in body and body[key] is None)

    @staticmethod
    def _not_started_windows(body: dict[str, object]) -> tuple[str, ...]:
        """The label of every window ``body`` reports with a numeric ``utilization`` and an explicit ``null``
        ``resets_at`` — a limit the plan imposes whose period has not started. An absent ``resets_at`` key is not
        one: it says nothing about the window."""
        labels: list[str] = []
        for key, label, _ in _USAGE_WINDOW_SPECS:
            entry = as_table(body.get(key))
            if entry is None or "resets_at" not in entry or entry["resets_at"] is not None:
                continue
            if isinstance(entry.get("utilization"), int | float):
                labels.append(label)
        return tuple(labels)

    def _read_credential(self) -> tuple[str, str | None] | SampleMiss:
        """The OAuth token and account fingerprint, from one read, or why not; a missing fingerprint never fails it.

        Read-only, always: renewal is the renewer seam's job (Anthropic binds none — its own
        workers refresh this file), and a second writer risks corrupting the shared file
        mid-refresh. An expired token is ``CREDENTIAL_LAPSED``, never a refresh trigger."""
        try:
            raw = Path(self._credentials_path).read_text()
        except OSError as exc:
            _log.warning(
                "external subscription usage sample failed: could not read credentials file",
                path=self._credentials_path,
                detail=str(exc),
            )
            return SampleMiss(SampleMissReason.CREDENTIAL_UNREADABLE)
        try:
            data = as_table(json.loads(raw))
        except json.JSONDecodeError as exc:
            _log.warning(
                "external subscription usage sample failed: malformed credentials JSON",
                path=self._credentials_path,
                detail=str(exc),
            )
            return SampleMiss(SampleMissReason.CREDENTIAL_UNREADABLE)
        oauth = as_table(data.get("claudeAiOauth")) if data is not None else None
        if oauth is None:
            _log.warning(
                "external subscription usage sample failed: no claudeAiOauth block in credentials",
                path=self._credentials_path,
            )
            return SampleMiss(SampleMissReason.CREDENTIAL_UNREADABLE)
        access_token = oauth.get("accessToken")
        if not isinstance(access_token, str) or not access_token:
            _log.warning(
                "external subscription usage sample failed: no access token in credentials",
                path=self._credentials_path,
            )
            return SampleMiss(SampleMissReason.CREDENTIAL_UNREADABLE)
        expires_at = epoch_millis_instant(oauth.get("expiresAt"))
        if expires_at is None:
            _log.warning(
                "external subscription usage sample failed: missing/unparseable token expiry",
                path=self._credentials_path,
            )
            return SampleMiss(SampleMissReason.CREDENTIAL_UNREADABLE)
        if credential_lapsed(expires_at, self._clock.now()):
            _log.warning(
                "external subscription usage sample failed: access token expired",
                path=self._credentials_path,
                expires_at=iso_utc(expires_at),
            )
            return SampleMiss(SampleMissReason.CREDENTIAL_LAPSED)
        return access_token, anthropic_fingerprint(oauth)

    def _parse_usage_windows(self, body: dict[str, object]) -> list[ExternalSubscriptionUsageWindow]:
        """Every window ``body`` reports usable data for. A window whose key is absent, or
        whose ``utilization``/``resets_at`` is null or unparseable, is skipped rather than
        fabricated as a zero entry."""
        windows: list[ExternalSubscriptionUsageWindow] = []
        for key, label, seconds in _USAGE_WINDOW_SPECS:
            entry = as_table(body.get(key))
            if entry is None:
                continue
            utilization = entry.get("utilization")
            resets_at_raw = entry.get("resets_at")
            if utilization is None or resets_at_raw is None or not isinstance(utilization, int | float):
                continue
            resets_at = reset_instant(resets_at_raw)
            if resets_at is None:
                continue
            windows.append(
                ExternalSubscriptionUsageWindow(
                    window=label, utilization_pct=float(utilization), resets_at=resets_at, window_seconds=seconds
                )
            )
        return windows


_subscription_sampler_conforms: type[ISubscriptionSampler] = AnthropicSubscriptionSampler

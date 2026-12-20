"""``AnthropicSubscriptionSampler.sample``.

Driven with an injected ``httpx2.Client`` (an ``httpx2.MockTransport``-backed fake) and an injected
``FixedClock`` — no real credential file location, no real network. Each failure path returns a
``SampleMiss`` and logs exactly one warning, never raising; the credential file is asserted read-only."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

import httpx2
import pytest
from structlog.testing import capture_logs

from winter_fleet.foundation.clock import FixedClock
from winter_fleet.foundation.subscription_miss import SampleMissReason
from winter_fleet.runner.subscriptions.internal.anthropic_subscription_sampler import AnthropicSubscriptionSampler
from winter_fleet.runner.subscriptions.subscription_sampler import ExternalSubscriptionUsageSnapshot, SampleMiss

_NOW = datetime(2026, 8, 1, 12, 0, 0, tzinfo=UTC)
_ORGANIZATION = "org-5d2f0a17"
_ACCOUNT = "acct-91be4c03"


def _credentials_text(
    *,
    access_token: str | None = "tok-live",
    expires_at_ms: float | None,
    organization: str | None = _ORGANIZATION,
    account: str | None = _ACCOUNT,
) -> str:
    oauth: dict[str, object] = {}
    if organization is not None:
        oauth["organizationUuid"] = organization
    if account is not None:
        oauth["accountUuid"] = account
    if access_token is not None:
        oauth["accessToken"] = access_token
    if expires_at_ms is not None:
        oauth["expiresAt"] = expires_at_ms
    return json.dumps({"claudeAiOauth": oauth})


def _write_credentials(
    path: Path,
    *,
    access_token: str | None = "tok-live",
    expires_at_ms: float | None,
    organization: str | None = _ORGANIZATION,
    account: str | None = _ACCOUNT,
) -> Path:
    path.write_text(
        _credentials_text(
            access_token=access_token, expires_at_ms=expires_at_ms, organization=organization, account=account
        )
    )
    return path


def _future_expiry_ms(clock: FixedClock, hours: float = 1) -> float:
    from datetime import timedelta

    return (clock.instant + timedelta(hours=hours)).timestamp() * 1000


def _past_expiry_ms(clock: FixedClock, hours: float = 1) -> float:
    from datetime import timedelta

    return (clock.instant - timedelta(hours=hours)).timestamp() * 1000


def _sampler(
    credentials_path: Path,
    handler: Callable[[httpx2.Request], httpx2.Response],
    *,
    clock: FixedClock | None = None,
) -> AnthropicSubscriptionSampler:
    transport = httpx2.MockTransport(handler)
    return AnthropicSubscriptionSampler(
        credentials_path=str(credentials_path),
        usage_api_base="https://api.anthropic.test",
        http_client=lambda: httpx2.Client(transport=transport),
        clock=clock or FixedClock(_NOW),
    )


def _unreachable_handler(request: httpx2.Request) -> httpx2.Response:
    raise AssertionError("the usage endpoint should not have been called")


def _guard_against_writes(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    """Fail the test if anything opens ``path`` in a write-capable mode."""
    original_open = Path.open

    def guarded_open(
        self: Path,
        mode: str = "r",
        buffering: int = -1,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> IO[str] | IO[bytes]:
        if self == path and any(flag in mode for flag in "wax+"):
            raise AssertionError(f"credentials file opened in a write-capable mode: {mode!r}")
        return original_open(self, mode, buffering, encoding, errors, newline)

    monkeypatch.setattr(Path, "open", guarded_open)


# Happy path.


def test_happy_path_parses_both_windows_with_correct_scale_and_units(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(_NOW)
    creds = _write_credentials(tmp_path / ".credentials.json", expires_at_ms=_future_expiry_ms(clock))
    _guard_against_writes(monkeypatch, creds)

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/api/oauth/usage"
        assert request.headers["Authorization"] == "Bearer tok-live"
        assert request.headers["anthropic-beta"] == "oauth-2025-04-20"
        assert request.headers["Content-Type"] == "application/json"
        return httpx2.Response(
            200,
            json={
                "five_hour": {"utilization": 42.0, "resets_at": "2026-08-01T18:00:00Z"},
                "seven_day": {"utilization": 8.25, "resets_at": 1785700800},
            },
        )

    sampler = _sampler(creds, handler, clock=clock)
    before_mtime = creds.stat().st_mtime_ns

    snapshot = sampler.sample()

    assert isinstance(snapshot, ExternalSubscriptionUsageSnapshot)
    assert snapshot.sampled_at == _NOW
    by_window = {w.window: w for w in snapshot.windows}
    assert set(by_window) == {"5h", "7d"}

    five_hour = by_window["5h"]
    # A wrong `*100` misreading would land here as 4200.0; a wrong /100 read would
    # land as 0.42 — neither survives this assertion.
    assert five_hour.utilization_pct == 42.0
    assert five_hour.window_seconds == 18_000
    assert five_hour.resets_at == datetime(2026, 8, 1, 18, 0, 0, tzinfo=UTC)
    assert five_hour.resets_at.tzinfo is not None

    seven_day = by_window["7d"]
    assert seven_day.utilization_pct == 8.25
    assert seven_day.window_seconds == 604_800
    assert seven_day.resets_at.tzinfo is not None

    assert creds.stat().st_mtime_ns == before_mtime


def test_a_window_absent_from_the_response_is_an_absent_entry_not_a_fabricated_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(_NOW)
    creds = _write_credentials(tmp_path / ".credentials.json", expires_at_ms=_future_expiry_ms(clock))
    _guard_against_writes(monkeypatch, creds)

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200, json={"five_hour": {"utilization": 10.0, "resets_at": "2026-08-01T18:00:00Z"}, "seven_day": None}
        )

    snapshot = _sampler(creds, handler, clock=clock).sample()

    assert isinstance(snapshot, ExternalSubscriptionUsageSnapshot)
    assert [w.window for w in snapshot.windows] == ["5h"]


def test_a_window_reported_as_null_is_a_limit_the_plan_does_not_impose(tmp_path: Path) -> None:
    clock = FixedClock(_NOW)
    creds = _write_credentials(tmp_path / ".credentials.json", expires_at_ms=_future_expiry_ms(clock))

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200, json={"five_hour": None, "seven_day": {"utilization": 87.0, "resets_at": "2026-08-01T18:00:00Z"}}
        )

    snapshot = _sampler(creds, handler, clock=clock).sample()

    assert isinstance(snapshot, ExternalSubscriptionUsageSnapshot)
    assert [w.window for w in snapshot.windows] == ["7d"]
    assert snapshot.unlimited == ("5h",)


@pytest.mark.parametrize(
    "five_hour",
    [{"utilization": None, "resets_at": "2026-08-01T18:00:00Z"}, {"utilization": 5.0, "resets_at": "soon"}],
)
def test_an_unparseable_or_absent_window_says_nothing_about_the_plan(tmp_path: Path, five_hour: object) -> None:
    clock = FixedClock(_NOW)
    creds = _write_credentials(tmp_path / ".credentials.json", expires_at_ms=_future_expiry_ms(clock))
    seven_day = {"utilization": 87.0, "resets_at": "2026-08-01T18:00:00Z"}

    def unparseable(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"five_hour": five_hour, "seven_day": seven_day})

    def absent(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"seven_day": seven_day})

    for handler in (unparseable, absent):
        snapshot = _sampler(creds, handler, clock=clock).sample()
        assert isinstance(snapshot, ExternalSubscriptionUsageSnapshot)
        assert [w.window for w in snapshot.windows] == ["7d"]
        assert snapshot.unlimited == ()


def test_a_window_with_utilization_and_a_null_reset_is_not_started_and_not_a_running_window(tmp_path: Path) -> None:
    clock = FixedClock(_NOW)
    creds = _write_credentials(tmp_path / ".credentials.json", expires_at_ms=_future_expiry_ms(clock))

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "five_hour": {"utilization": 0, "resets_at": None},
                "seven_day": {"utilization": 12.0, "resets_at": "2026-08-01T18:00:00Z"},
            },
        )

    snapshot = _sampler(creds, handler, clock=clock).sample()

    assert isinstance(snapshot, ExternalSubscriptionUsageSnapshot)
    assert [w.window for w in snapshot.windows] == ["7d"]
    assert snapshot.not_started == ("5h",)


def test_a_body_whose_only_window_is_not_started_is_a_sample_not_a_miss(tmp_path: Path) -> None:
    clock = FixedClock(_NOW)
    creds = _write_credentials(tmp_path / ".credentials.json", expires_at_ms=_future_expiry_ms(clock))

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"five_hour": {"utilization": 0, "resets_at": None}, "seven_day": None})

    snapshot = _sampler(creds, handler, clock=clock).sample()

    assert isinstance(snapshot, ExternalSubscriptionUsageSnapshot)
    assert snapshot.windows == ()
    assert snapshot.not_started == ("5h",)


@pytest.mark.parametrize(
    "five_hour",
    [{"utilization": 0}, {"utilization": None, "resets_at": None}, {"utilization": "0", "resets_at": None}],
    ids=["no-reset-key", "null-utilization", "non-numeric-utilization"],
)
def test_a_window_without_a_null_reset_beside_numeric_utilization_is_not_not_started(
    tmp_path: Path, five_hour: object
) -> None:
    clock = FixedClock(_NOW)
    creds = _write_credentials(tmp_path / ".credentials.json", expires_at_ms=_future_expiry_ms(clock))
    seven_day = {"utilization": 87.0, "resets_at": "2026-08-01T18:00:00Z"}

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"five_hour": five_hour, "seven_day": seven_day})

    snapshot = _sampler(creds, handler, clock=clock).sample()

    assert isinstance(snapshot, ExternalSubscriptionUsageSnapshot)
    assert [w.window for w in snapshot.windows] == ["7d"]
    assert snapshot.not_started == ()


# resets_at: epoch seconds and ISO-8601 coerce to the same instant.


def test_resets_at_epoch_seconds_and_iso_string_parse_to_the_same_instant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(_NOW)
    creds = _write_credentials(tmp_path / ".credentials.json", expires_at_ms=_future_expiry_ms(clock))
    _guard_against_writes(monkeypatch, creds)
    instant = datetime(2026, 8, 1, 18, 0, 0, tzinfo=UTC)

    def handler_epoch(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"five_hour": {"utilization": 1.0, "resets_at": instant.timestamp()}})

    def handler_iso(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"five_hour": {"utilization": 1.0, "resets_at": instant.isoformat()}})

    snap_epoch = _sampler(creds, handler_epoch, clock=clock).sample()
    snap_iso = _sampler(creds, handler_iso, clock=clock).sample()

    assert isinstance(snap_epoch, ExternalSubscriptionUsageSnapshot)
    assert isinstance(snap_iso, ExternalSubscriptionUsageSnapshot)
    assert snap_epoch.windows[0].resets_at == snap_iso.windows[0].resets_at == instant


@pytest.mark.parametrize("expires_at", [True, 1e30, 1e300, "soon", 10**400])
def test_an_unreadable_expires_at_is_a_credential_miss_not_a_raise(tmp_path: Path, expires_at: object) -> None:
    creds = tmp_path / ".credentials.json"
    creds.write_text(json.dumps({"claudeAiOauth": {"accessToken": "tok-live", "expiresAt": expires_at}}))

    result = _sampler(creds, _unreachable_handler).sample()

    assert isinstance(result, SampleMiss)
    assert result.reason == SampleMissReason.CREDENTIAL_UNREADABLE


@pytest.mark.parametrize("resets_at", [True, 1e18, 1e30, 10**400])
def test_an_absurd_resets_at_drops_its_window_not_the_sample(tmp_path: Path, resets_at: object) -> None:
    clock = FixedClock(_NOW)
    creds = _write_credentials(tmp_path / ".credentials.json", expires_at_ms=_future_expiry_ms(clock))

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "five_hour": {"utilization": 1.0, "resets_at": resets_at},
                "seven_day": {"utilization": 2.0, "resets_at": "2026-08-01T18:00:00Z"},
            },
        )

    snapshot = _sampler(creds, handler, clock=clock).sample()

    assert isinstance(snapshot, ExternalSubscriptionUsageSnapshot)
    assert [w.window for w in snapshot.windows] == ["7d"]


# Failure paths: every one returns None, logs exactly one warning, raises nothing.


def test_missing_credentials_file_returns_credential_unreadable_and_warns_once(tmp_path: Path) -> None:
    sampler = _sampler(tmp_path / "does-not-exist.json", _unreachable_handler)

    with capture_logs() as logs:
        result = sampler.sample()

    assert isinstance(result, SampleMiss)
    assert result.reason == SampleMissReason.CREDENTIAL_UNREADABLE
    assert len([entry for entry in logs if entry["log_level"] == "warning"]) == 1


def test_malformed_json_returns_credential_unreadable_and_warns_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    creds = tmp_path / ".credentials.json"
    creds.write_text("{not json")
    _guard_against_writes(monkeypatch, creds)
    sampler = _sampler(creds, _unreachable_handler)

    with capture_logs() as logs:
        result = sampler.sample()

    assert isinstance(result, SampleMiss)
    assert result.reason == SampleMissReason.CREDENTIAL_UNREADABLE
    assert len([entry for entry in logs if entry["log_level"] == "warning"]) == 1


def test_missing_access_token_returns_credential_unreadable_and_warns_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(_NOW)
    creds = _write_credentials(
        tmp_path / ".credentials.json", access_token=None, expires_at_ms=_future_expiry_ms(clock)
    )
    _guard_against_writes(monkeypatch, creds)
    sampler = _sampler(creds, _unreachable_handler, clock=clock)

    with capture_logs() as logs:
        result = sampler.sample()

    assert isinstance(result, SampleMiss)
    assert result.reason == SampleMissReason.CREDENTIAL_UNREADABLE
    assert len([entry for entry in logs if entry["log_level"] == "warning"]) == 1


def test_expired_token_returns_credential_lapsed_warns_once_and_never_writes_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(_NOW)
    creds = _write_credentials(tmp_path / ".credentials.json", expires_at_ms=_past_expiry_ms(clock))
    _guard_against_writes(monkeypatch, creds)
    before_mtime = creds.stat().st_mtime_ns
    sampler = _sampler(creds, _unreachable_handler, clock=clock)

    with capture_logs() as logs:
        result = sampler.sample()

    assert isinstance(result, SampleMiss)
    assert result.reason == SampleMissReason.CREDENTIAL_LAPSED
    assert len([entry for entry in logs if entry["log_level"] == "warning"]) == 1
    assert creds.stat().st_mtime_ns == before_mtime


def test_non_2xx_401_response_returns_credential_lapsed_and_warns_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(_NOW)
    creds = _write_credentials(tmp_path / ".credentials.json", expires_at_ms=_future_expiry_ms(clock))
    _guard_against_writes(monkeypatch, creds)

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(401, json={"error": "invalid token"})

    sampler = _sampler(creds, handler, clock=clock)

    with capture_logs() as logs:
        result = sampler.sample()

    assert isinstance(result, SampleMiss)
    assert result.reason == SampleMissReason.CREDENTIAL_LAPSED
    assert len([entry for entry in logs if entry["log_level"] == "warning"]) == 1


def test_timeout_returns_endpoint_unreachable_and_warns_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = FixedClock(_NOW)
    creds = _write_credentials(tmp_path / ".credentials.json", expires_at_ms=_future_expiry_ms(clock))
    _guard_against_writes(monkeypatch, creds)

    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.TimeoutException("timed out", request=request)

    sampler = _sampler(creds, handler, clock=clock)

    with capture_logs() as logs:
        result = sampler.sample()

    assert isinstance(result, SampleMiss)
    assert result.reason == SampleMissReason.ENDPOINT_UNREACHABLE
    assert len([entry for entry in logs if entry["log_level"] == "warning"]) == 1


def test_connection_error_returns_endpoint_unreachable_and_warns_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(_NOW)
    creds = _write_credentials(tmp_path / ".credentials.json", expires_at_ms=_future_expiry_ms(clock))
    _guard_against_writes(monkeypatch, creds)

    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused", request=request)

    sampler = _sampler(creds, handler, clock=clock)

    with capture_logs() as logs:
        result = sampler.sample()

    assert isinstance(result, SampleMiss)
    assert result.reason == SampleMissReason.ENDPOINT_UNREACHABLE
    assert len([entry for entry in logs if entry["log_level"] == "warning"]) == 1


def test_unexpected_response_shape_returns_response_unparseable_and_warns_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(_NOW)
    creds = _write_credentials(tmp_path / ".credentials.json", expires_at_ms=_future_expiry_ms(clock))
    _guard_against_writes(monkeypatch, creds)

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=["not", "an", "object"])

    sampler = _sampler(creds, handler, clock=clock)

    with capture_logs() as logs:
        result = sampler.sample()

    assert isinstance(result, SampleMiss)
    assert result.reason == SampleMissReason.RESPONSE_UNPARSEABLE
    assert len([entry for entry in logs if entry["log_level"] == "warning"]) == 1


def test_unparseable_response_body_returns_response_unparseable_and_warns_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(_NOW)
    creds = _write_credentials(tmp_path / ".credentials.json", expires_at_ms=_future_expiry_ms(clock))
    _guard_against_writes(monkeypatch, creds)

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=b"not json at all")

    sampler = _sampler(creds, handler, clock=clock)

    with capture_logs() as logs:
        result = sampler.sample()

    assert isinstance(result, SampleMiss)
    assert result.reason == SampleMissReason.RESPONSE_UNPARSEABLE
    assert len([entry for entry in logs if entry["log_level"] == "warning"]) == 1


def test_zero_parseable_windows_returns_response_unparseable_and_warns_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FixedClock(_NOW)
    creds = _write_credentials(tmp_path / ".credentials.json", expires_at_ms=_future_expiry_ms(clock))
    _guard_against_writes(monkeypatch, creds)

    def handler(request: httpx2.Request) -> httpx2.Response:
        # Both windows null, and a null utilization inside an otherwise-present entry —
        # neither carries usable data, so the parse yields zero windows.
        return httpx2.Response(
            200, json={"five_hour": None, "seven_day": {"utilization": None, "resets_at": "2026-08-01T18:00:00Z"}}
        )

    sampler = _sampler(creds, handler, clock=clock)

    with capture_logs() as logs:
        result = sampler.sample()

    assert isinstance(result, SampleMiss)
    assert result.reason == SampleMissReason.RESPONSE_UNPARSEABLE
    assert len([entry for entry in logs if entry["log_level"] == "warning"]) == 1


# Account fingerprint.


def _ok_body(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, json={"five_hour": {"utilization": 10.0, "resets_at": _NOW.timestamp() + 3600}})


def _sampled(path: Path, clock: FixedClock) -> ExternalSubscriptionUsageSnapshot:
    result = _sampler(path, _ok_body, clock=clock).sample()
    assert isinstance(result, ExternalSubscriptionUsageSnapshot)
    return result


def test_two_credential_files_for_one_account_share_a_fingerprint(tmp_path: Path) -> None:
    clock = FixedClock(_NOW)
    one = _write_credentials(tmp_path / "a.json", access_token="tok-a", expires_at_ms=_future_expiry_ms(clock))
    other = _write_credentials(tmp_path / "b.json", access_token="tok-b", expires_at_ms=_future_expiry_ms(clock, 3))
    first = _sampled(one, clock).fingerprint
    assert first is not None
    assert first == _sampled(other, clock).fingerprint


def test_different_accounts_have_different_fingerprints(tmp_path: Path) -> None:
    clock = FixedClock(_NOW)
    one = _write_credentials(tmp_path / "a.json", expires_at_ms=_future_expiry_ms(clock))
    other = _write_credentials(tmp_path / "b.json", expires_at_ms=_future_expiry_ms(clock), account="acct-other")
    assert _sampled(one, clock).fingerprint != _sampled(other, clock).fingerprint


@pytest.mark.parametrize("missing", ["organization", "account"])
def test_a_credential_without_its_identity_samples_with_no_fingerprint_and_logs_nothing(
    tmp_path: Path, missing: str
) -> None:
    clock = FixedClock(_NOW)
    creds = _write_credentials(
        tmp_path / "c.json",
        expires_at_ms=_future_expiry_ms(clock),
        organization=None if missing == "organization" else _ORGANIZATION,
        account=None if missing == "account" else _ACCOUNT,
    )
    with capture_logs() as logs:
        result = _sampled(creds, clock)
    assert result.fingerprint is None
    assert result.windows
    assert logs == []


def test_the_raw_identity_never_reaches_a_log_line(tmp_path: Path) -> None:
    clock = FixedClock(_NOW)
    creds = _write_credentials(tmp_path / "c.json", expires_at_ms=_future_expiry_ms(clock))

    def failing(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(500)

    with capture_logs() as logs:
        _sampler(creds, failing, clock=clock).sample()
    assert logs
    assert _ORGANIZATION not in repr(logs) and _ACCOUNT not in repr(logs)

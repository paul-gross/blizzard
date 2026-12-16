"""``blizzard runner external-usage probe`` — the diagnostic CLI's SLUG argument.

SLUG is optional, defaulting to the legacy ``anthropic`` declaration every scaffolded runner
still carries, so every pre-existing invocation with no positional argument keeps working."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import httpx2
import pytest
from click.testing import CliRunner, Result

from blizzard.cli.main import blizzard
from blizzard.foundation.subscription_miss import SampleMissReason
from blizzard.runner.host_layout import HOST_CONFIG_FILENAME
from tests.support.runner_init_fakes import init_runner
from tests.support.worker_http import Bound, bind_transport


def _runtime(tmp_path: Path) -> Path:
    root = tmp_path / "runner"
    root.mkdir()
    result = init_runner().invoke(blizzard, ["runner", "init", str(root)])
    assert result.exit_code == 0, result.output
    return root


def _probe(root: Path, *args: str, bound: Bound | None = None) -> Result:
    runner = bound.runner if bound is not None else CliRunner()
    return runner.invoke(blizzard, ["runner", "external-usage", "probe", *args, "--dir", str(root)])


def test_no_slug_argument_resolves_the_legacy_anthropic_declaration(tmp_path: Path) -> None:
    root = _runtime(tmp_path)

    result = _probe(root)

    assert result.exit_code == 0, result.output
    assert "no known sampler binding" not in result.output


def test_an_unknown_slug_still_errors_by_name(tmp_path: Path) -> None:
    root = _runtime(tmp_path)

    result = _probe(root, "mystery")

    assert result.exit_code != 0
    assert "mystery" in result.output


_FAR_FUTURE_MILLIS = 4_102_444_800_000


def _declare_credentials(root: Path, credentials: Path) -> None:
    config = root / HOST_CONFIG_FILENAME
    config.write_text(
        config.read_text().replace(
            'provider = "anthropic"\n', f'provider = "anthropic"\ncredentials_path = "{credentials}"\n'
        )
    )


def _credentials(tmp_path: Path, name: str, expires_at_millis: int) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps({"claudeAiOauth": {"accessToken": "tok", "expiresAt": expires_at_millis}}))
    return path


def _unreachable(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("refused", request=request)


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        (SampleMissReason.CREDENTIAL_LAPSED, "no sample: credential lapsed: log in again"),
        (SampleMissReason.CREDENTIAL_UNREADABLE, "no sample: credential unreadable"),
        (SampleMissReason.ENDPOINT_UNREACHABLE, "no sample: endpoint unreachable"),
        (SampleMissReason.RESPONSE_UNPARSEABLE, "no sample: response unparseable"),
    ],
)
def test_a_miss_prints_its_own_distinguishable_reason(tmp_path: Path, reason: SampleMissReason, expected: str) -> None:
    root = _runtime(tmp_path)
    live = _credentials(tmp_path, "live.json", _FAR_FUTURE_MILLIS)

    def answers(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200)

    def answers_unparseable(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=b"not json")

    cases: dict[SampleMissReason, tuple[Path, Callable[[httpx2.Request], httpx2.Response]]] = {
        SampleMissReason.CREDENTIAL_LAPSED: (_credentials(tmp_path, "lapsed.json", 1_000), answers),
        SampleMissReason.CREDENTIAL_UNREADABLE: (tmp_path / "absent.json", answers),
        SampleMissReason.ENDPOINT_UNREACHABLE: (live, _unreachable),
        SampleMissReason.RESPONSE_UNPARSEABLE: (live, answers_unparseable),
    }
    credentials, handler = cases[reason]
    _declare_credentials(root, credentials)

    result = _probe(root, bound=bind_transport(handler))

    assert result.exit_code == 0, result.output
    assert expected in result.output


def test_a_not_started_window_prints_by_label_beside_a_running_one(tmp_path: Path) -> None:
    root = _runtime(tmp_path)
    _declare_credentials(root, _credentials(tmp_path, "live.json", _FAR_FUTURE_MILLIS))
    body = {
        "five_hour": {"utilization": 0, "resets_at": None},
        "seven_day": {"utilization": 12, "resets_at": "2099-01-01T00:00:00+00:00"},
    }

    def answers(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=body)

    result = _probe(root, bound=bind_transport(answers))

    assert result.exit_code == 0, result.output
    assert "  5h: not started" in result.output
    assert "  7d: 12.0% used" in result.output
    assert "(no windows reported)" not in result.output

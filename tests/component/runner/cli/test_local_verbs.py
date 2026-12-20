"""The local verbs with no running host and no worker session — ``prompt list`` and ``get``, and ``external-usage
probe`` — answer from their own command graph: the packaged sample corpus, and a sampler over a client the command
builds through the carrier's factory and closes once the verb ends."""

from __future__ import annotations

import json
from pathlib import Path

import httpx2
import pytest
from click.testing import CliRunner, Result

from tests.support.runner_init_fakes import init_runner
from tests.support.worker_http import Bound, bind_transport
from winter_fleet.cli.main import services
from winter_fleet.runner.harness.workspace_prompts import PACKAGED
from winter_fleet.runner.host_layout import HOST_CONFIG_FILENAME

_FAR_FUTURE_MILLIS = 4_102_444_800_000


def test_prompt_list_names_each_packaged_sample_and_its_size() -> None:
    result = CliRunner().invoke(services, ["runner", "prompt", "list"])

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [f"{name}\t{len(PACKAGED.text(name))} characters" for name in PACKAGED.names]


def test_prompt_get_prints_the_named_samples_prose() -> None:
    (name, *_) = PACKAGED.names

    result = CliRunner().invoke(services, ["runner", "prompt", "get", name])

    assert result.exit_code == 0, result.output
    assert result.output == f"{PACKAGED.text(name)}\n"


def test_prompt_get_refuses_an_unknown_sample_naming_the_corpus() -> None:
    result = CliRunner().invoke(services, ["runner", "prompt", "get", "no-such-sample"])

    assert result.exit_code == 1
    assert f"no packaged sample named no-such-sample (packaged: {', '.join(PACKAGED.names)})" in result.output


def _runtime(tmp_path: Path, *, provider: str = "anthropic", expires_at_millis: int = _FAR_FUTURE_MILLIS) -> Path:
    root = tmp_path / "runner"
    root.mkdir()
    assert init_runner().invoke(services, ["runner", "init", str(root)]).exit_code == 0
    credentials = tmp_path / "credentials.json"
    credentials.write_text(json.dumps({"claudeAiOauth": {"accessToken": "tok", "expiresAt": expires_at_millis}}))
    config = root / HOST_CONFIG_FILENAME
    config.write_text(
        config.read_text().replace(
            'provider = "anthropic"\n', f'provider = "{provider}"\ncredentials_path = "{credentials}"\n'
        )
    )
    return root


def _usage(request: httpx2.Request) -> httpx2.Response:
    assert request.url.path == "/api/oauth/usage"
    return httpx2.Response(200, json={"five_hour": {"utilization": 42.0, "resets_at": "2026-08-01T18:00:00Z"}})


def _probe(root: Path, bound: Bound, *args: str) -> Result:
    return bound.runner.invoke(services, ["runner", "external-usage", "probe", *args, "--dir", str(root)])


def _all_closed(bound: Bound) -> bool:
    return all(client.is_closed for client in bound.built)


@pytest.mark.parametrize("slug", [(), ("anthropic",)], ids=["implicit", "named"])
def test_the_probe_samples_the_declared_subscription_and_closes_its_client(
    tmp_path: Path, slug: tuple[str, ...]
) -> None:
    root = _runtime(tmp_path)
    bound = bind_transport(_usage)

    result = _probe(root, bound, *slug)

    assert result.exit_code == 0, result.output
    assert result.output.startswith("sampled at ")
    assert "  5h: 42.0% used, resets at 2026-08-01T18:00:00+00:00 (window 18000s)" in result.output
    assert len(bound.built) == 1 and _all_closed(bound)


def test_the_probe_reports_a_sample_miss(tmp_path: Path) -> None:
    root = _runtime(tmp_path, expires_at_millis=1_000)
    bound = bind_transport(_usage)

    result = _probe(root, bound)

    assert result.exit_code == 0, result.output
    assert result.output.endswith("no sample: credential lapsed: log in again\n")
    assert _all_closed(bound)


def test_the_probe_reports_a_provider_with_no_sampler_binding(tmp_path: Path) -> None:
    root = _runtime(tmp_path, provider="nobody")
    bound = bind_transport(_usage)

    result = _probe(root, bound)

    assert result.exit_code == 0, result.output
    assert result.output == "no sample: 'nobody' (slug 'anthropic') has no known sampler binding\n"
    assert _all_closed(bound)


def test_the_probe_refuses_an_unknown_slug(tmp_path: Path) -> None:
    root = _runtime(tmp_path)
    bound = bind_transport(_usage)

    result = _probe(root, bound, "mystery")

    assert result.exit_code == 1
    assert "no declared subscription with slug 'mystery' (declared: ['anthropic'])" in result.output
    assert _all_closed(bound)

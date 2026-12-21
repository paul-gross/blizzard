"""The reference compose deployment (``packaging/docker/``) — the static packaging
contract. No docker required — the stack actually standing up, serving
through the proxy, and surviving a restart is ``blizzard:compose-smoke``
(``mise run compose-smoke``), local-only.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.support.repo_files import repo_root

_REPO_ROOT = repo_root()
_DOCKER_DIR = _REPO_ROOT / "packaging" / "docker"


def _compose() -> dict[str, Any]:
    return yaml.safe_load((_DOCKER_DIR / "compose.yaml").read_text())


def _hub_config_toml() -> dict[str, Any]:
    return tomllib.loads((_DOCKER_DIR / "winter-hub.toml").read_text())


def test_compose_and_companion_files_exist() -> None:
    for name in ("compose.yaml", "Caddyfile", "winter-hub.toml", ".env.example", "README.md", "preflight.sh"):
        assert (_DOCKER_DIR / name).is_file(), f"packaging/docker/{name} is missing"


def test_three_services_declared() -> None:
    services = _compose()["services"]
    assert set(services) == {"postgres", "hub", "caddy"}


def test_every_durable_path_is_a_named_volume() -> None:
    """A named volume, never a host bind-mount, for every path holding state that must
    survive `docker compose down` (no `-v`) + `up` — a host bind drops on a different
    host/CI runner, and #188's non-root image can't write to a fresh host directory."""
    compose = _compose()
    top_level_volumes = set(compose.get("volumes") or {})
    assert {"postgres-data", "hub-data", "caddy-data", "caddy-config"} <= top_level_volumes

    services = compose["services"]
    durable_mounts = {
        "postgres": "postgres-data",
        "hub": "hub-data",
    }
    for service, volume in durable_mounts.items():
        mounts = services[service].get("volumes", [])
        named_volume_mounts = [m for m in mounts if isinstance(m, str) and m.startswith(f"{volume}:")]
        assert named_volume_mounts, f"{service} must mount the named volume {volume!r} for its durable state"

    caddy_mounts = services["caddy"].get("volumes", [])
    for volume in ("caddy-data", "caddy-config"):
        assert any(isinstance(m, str) and m.startswith(f"{volume}:") for m in caddy_mounts), (
            f"caddy must mount the named volume {volume!r}"
        )


def test_hub_waits_on_postgres_health_before_migrating() -> None:
    hub = _compose()["services"]["hub"]
    depends_on: dict[str, Any] | None = hub.get("depends_on")
    assert isinstance(depends_on, dict) and "postgres" in depends_on, (
        "hub must declare a depends_on: postgres condition, not an unconditional dependency"
    )
    assert depends_on["postgres"].get("condition") == "service_healthy", (
        "hub must wait on postgres's healthcheck, not merely on the container starting"
    )


def test_postgres_declares_a_pg_isready_healthcheck() -> None:
    postgres = _compose()["services"]["postgres"]
    healthcheck = postgres.get("healthcheck")
    assert healthcheck, "postgres must declare a healthcheck for hub's depends_on to gate on"
    test: list[str] | str = healthcheck.get("test")
    test_str = " ".join(test) if isinstance(test, list) else str(test)
    assert "pg_isready" in test_str


def test_hub_names_a_postgres_db_url() -> None:
    hub = _compose()["services"]["hub"]
    environment = hub.get("environment", {})
    assert "BZ_HUB_DB_URL" not in environment, "compose passes the store under its Winter name only"
    db_url = environment.get("WH_DB_URL", "")
    assert db_url.startswith("postgresql"), "hub must resolve WH_DB_URL to a postgres URL"
    assert "postgres:5432" in db_url, "the DB URL must name the postgres service by its compose service name"


def test_hub_mounts_the_config_file_read_only_for_trusted_proxies() -> None:
    hub = _compose()["services"]["hub"]
    mounts = hub.get("volumes", [])
    assert not [m for m in mounts if isinstance(m, str) and "blizzard-hub.toml" in m]
    config_mounts = [m for m in mounts if isinstance(m, str) and "winter-hub.toml" in m]
    assert config_mounts, "hub must mount packaging/docker/winter-hub.toml"
    assert config_mounts[0].split(":")[1] == "/var/lib/blizzard/hub/winter-hub.toml"
    assert config_mounts[0].endswith(":ro"), "the mounted config file must be read-only"


def test_hub_has_no_published_ports_only_reachable_through_the_proxy() -> None:
    hub = _compose()["services"]["hub"]
    assert not hub.get("ports"), "the hub must not publish ports directly — only Caddy fronts it"


def test_caddy_publishes_the_configured_http_and_https_ports() -> None:
    caddy = _compose()["services"]["caddy"]
    ports_str = " ".join(str(p) for p in caddy.get("ports", []))
    assert ":80" in ports_str
    assert ":443" in ports_str


def test_network_declares_an_explicit_subnet() -> None:
    """A deterministic literal, not a docker-assigned range — winter-hub.toml's
    trusted_proxies names this subnet, and an undeclared (docker-chosen) range
    would make that trust set nondeterministic across recreations."""
    networks = _compose()["networks"]
    blizzard_net = networks["blizzard"]
    subnets = [c["subnet"] for c in blizzard_net["ipam"]["config"]]
    assert subnets, "the blizzard network must declare an explicit subnet"


def test_trusted_proxies_matches_the_declared_network_subnet() -> None:
    compose_subnets = {c["subnet"] for c in _compose()["networks"]["blizzard"]["ipam"]["config"]}
    hub_config = _hub_config_toml()
    trusted = set(hub_config.get("trusted_proxies", []))
    assert trusted & compose_subnets, (
        f"winter-hub.toml's trusted_proxies {trusted} must include the compose network's "
        f"declared subnet(s) {compose_subnets}"
    )


def test_caddyfile_reverse_proxies_to_the_hub_service() -> None:
    text = (_DOCKER_DIR / "Caddyfile").read_text()
    assert "reverse_proxy hub:8421" in text
    assert "{$WH_SITE_ADDRESS}" in text
    assert "BLIZZARD_SITE_ADDRESS" not in text, "caddy receives the site address under its Winter name only"


def test_env_example_documents_the_required_variables() -> None:
    text = (_DOCKER_DIR / ".env.example").read_text()
    for var in (
        "WH_SITE_ADDRESS",
        "WH_IMAGE",
        "WH_HTTP_PORT",
        "WH_HTTPS_PORT",
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "POSTGRES_DB",
    ):
        assert var in text, f".env.example must document {var}"

    for var in ("BLIZZARD_SITE_ADDRESS", "BLIZZARD_HUB_IMAGE", "BLIZZARD_HTTP_PORT", "BLIZZARD_HTTPS_PORT"):
        assert f"\n{var}=" not in text, f".env.example must not assign the deprecated {var}"


_PAIRS = {
    "WH_IMAGE": "BLIZZARD_HUB_IMAGE",
    "WH_SITE_ADDRESS": "BLIZZARD_SITE_ADDRESS",
    "WH_HTTP_PORT": "BLIZZARD_HTTP_PORT",
    "WH_HTTPS_PORT": "BLIZZARD_HTTPS_PORT",
}


def test_compose_interpolates_each_winter_name_before_its_deprecated_one() -> None:
    text = (_DOCKER_DIR / "compose.yaml").read_text()
    for new, old in _PAIRS.items():
        assert f"${{{new}:-${{{old}:-" in text, f"compose.yaml must interpolate ${{{new}:-${{{old}:-…}}}}"


def _preflight(tmp_path: Path, env_file: str, shell: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    path = tmp_path / "deploy.env"
    path.write_text(env_file)
    environ = {k: v for k, v in os.environ.items() if k not in _PAIRS and k not in _PAIRS.values()}
    environ.update(shell or {})
    return subprocess.run(
        [str(_DOCKER_DIR / "preflight.sh"), "--env-file", str(path)],
        env=environ,
        capture_output=True,
        text=True,
        check=False,
    )


def test_preflight_is_executable() -> None:
    assert os.access(_DOCKER_DIR / "preflight.sh", os.X_OK)


@pytest.mark.parametrize(
    ("env_file", "shell"),
    [
        pytest.param("WH_IMAGE=img:1\nWH_HTTP_PORT=8080\n", {}, id="only-new-names"),
        pytest.param("BLIZZARD_HUB_IMAGE=img:1\nBLIZZARD_HTTP_PORT=8080\n", {}, id="only-old-names"),
        pytest.param(
            "WH_IMAGE=img:1\nBLIZZARD_HUB_IMAGE='img:1'\n",
            {"WH_SITE_ADDRESS": "a", "BLIZZARD_SITE_ADDRESS": "a"},
            id="matching-both",
        ),
        pytest.param(
            "WH_IMAGE=img:1\nBLIZZARD_HUB_IMAGE=img:2\n", {"BLIZZARD_HUB_IMAGE": "img:1"}, id="shell-overrides-env-file"
        ),
        pytest.param("WH_HTTP_PORT=\nBLIZZARD_HTTP_PORT=8080\n", {}, id="empty-counts-as-unset"),
        pytest.param("", {}, id="nothing-set"),
    ],
)
def test_preflight_passes_when_no_pair_disagrees(tmp_path: Path, env_file: str, shell: dict[str, str]) -> None:
    result = _preflight(tmp_path, env_file, shell)
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize(
    ("env_file", "shell", "where"),
    [
        pytest.param(
            "BLIZZARD_HTTPS_PORT=8443\n", {"WH_HTTPS_PORT": "9443"}, "the shell environment", id="shell-vs-env-file"
        ),
        pytest.param("WH_HTTPS_PORT=9443\nBLIZZARD_HTTPS_PORT=8443 # old\n", {}, "both in", id="both-in-env-file"),
    ],
)
def test_preflight_refuses_a_pair_that_disagrees_naming_never_a_value(
    tmp_path: Path, env_file: str, shell: dict[str, str], where: str
) -> None:
    result = _preflight(tmp_path, env_file, shell)
    assert result.returncode != 0
    assert "WH_HTTPS_PORT" in result.stderr and "BLIZZARD_HTTPS_PORT" in result.stderr
    assert where in result.stderr
    assert "9443" not in result.stderr and "8443" not in result.stderr
    assert result.stdout == ""


def _compose_config(tmp_path: Path, env_file: str) -> dict[str, Any]:
    path = tmp_path / "deploy.env"
    path.write_text(env_file)
    environ = {k: v for k, v in os.environ.items() if k not in _PAIRS and k not in _PAIRS.values()}
    out = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            str(path),
            "-f",
            str(_DOCKER_DIR / "compose.yaml"),
            "config",
            "--format",
            "json",
        ],
        env=environ,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return yaml.safe_load(out)


@pytest.mark.skipif(
    shutil.which("docker") is None
    or subprocess.run(["docker", "compose", "version"], capture_output=True, check=False).returncode != 0,
    reason="needs the docker compose plugin",
)
def test_compose_resolves_the_winter_name_over_the_deprecated_one(tmp_path: Path) -> None:
    both = _compose_config(
        tmp_path,
        "WH_IMAGE=new:1\nBLIZZARD_HUB_IMAGE=old:1\nWH_HTTP_PORT=8081\nBLIZZARD_HTTP_PORT=8082\n"
        "WH_SITE_ADDRESS=new.example\nBLIZZARD_SITE_ADDRESS=old.example\n",
    )
    assert both["services"]["hub"]["image"] == "new:1"
    assert both["services"]["caddy"]["environment"]["WH_SITE_ADDRESS"] == "new.example"
    assert {str(p["published"]) for p in both["services"]["caddy"]["ports"]} == {"8081", "443"}

    old_only = _compose_config(tmp_path, "BLIZZARD_HUB_IMAGE=old:1\nBLIZZARD_HTTPS_PORT=8443\n")
    assert old_only["services"]["hub"]["image"] == "old:1"
    assert {str(p["published"]) for p in old_only["services"]["caddy"]["ports"]} == {"80", "8443"}


def test_preflight_refuses_a_deployment_directory_holding_only_the_old_config_file(tmp_path: Path) -> None:
    shutil.copy(_DOCKER_DIR / "preflight.sh", tmp_path / "preflight.sh")
    (tmp_path / "blizzard-hub.toml").write_text("")
    (tmp_path / ".env").write_text("")
    result = subprocess.run(
        [str(tmp_path / "preflight.sh")], capture_output=True, text=True, check=False, env={"PATH": os.environ["PATH"]}
    )
    assert result.returncode == 1
    assert "rename ./blizzard-hub.toml to ./winter-hub.toml" in result.stderr
    (tmp_path / "winter-hub.toml").write_text("")
    renamed = subprocess.run(
        [str(tmp_path / "preflight.sh")], capture_output=True, text=True, check=False, env={"PATH": os.environ["PATH"]}
    )
    assert renamed.returncode == 0, renamed.stderr

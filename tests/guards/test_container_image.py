"""The hub container image (``packaging/docker/``) — the static packaging contract.
No docker required — this is the docker-free static guard that catches
packaging rot even with no docker at all, in the default ``blizzard:unit-test`` tier.
The image actually building and serving is ``blizzard:image-smoke``, local-only.
"""

from __future__ import annotations

import os
import re
import subprocess
import types
from pathlib import Path

import pytest

from tests.support.repo_files import repo_root

_REPO_ROOT = repo_root()
_DOCKER_DIR = _REPO_ROOT / "packaging" / "docker"


def _dockerfile() -> str:
    return (_DOCKER_DIR / "Dockerfile").read_text()


def _entrypoint() -> str:
    return (_DOCKER_DIR / "entrypoint.sh").read_text()


def test_dockerfile_and_entrypoint_exist() -> None:
    assert (_DOCKER_DIR / "Dockerfile").is_file()
    assert (_DOCKER_DIR / "entrypoint.sh").is_file()


def test_image_runs_as_a_non_root_user() -> None:
    text = _dockerfile()
    user_lines = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("USER ")]
    assert user_lines, "Dockerfile declares no USER — the container would run as root"
    user = user_lines[-1].split()[1]
    assert user not in ("root", "0"), f"Dockerfile's last USER directive is {user!r} — must be non-root"


def test_a_system_user_owns_the_runtime_dir() -> None:
    text = _dockerfile()
    assert "useradd" in text, "Dockerfile must create the non-root user it USERs into"
    assert "chown" in text and "/var/lib/blizzard" in text, "the runtime dir must be owned by that user"


def test_image_installs_the_locked_set_with_hashes_then_the_wheel_without_resolving() -> None:
    text = _dockerfile()
    assert re.search(r"pip install .*--require-hashes -r /tmp/requirements\.txt", text), (
        "the image must install its dependencies from the hashed lock export"
    )
    assert re.search(r"pip install .*--no-deps /tmp/winter_fleet-\*\.whl", text), (
        "the wheel goes on top of the locked set without resolving anything"
    )
    assert re.search(r"COPY dist/winter-fleet-\*-requirements-pg\.txt /tmp/requirements\.txt", text), (
        "the requirements file carries the `postgres` extra (bzh:sql-portable — the driver "
        "makes the store URL a real choice, not just a declared one)"
    )


def test_no_image_env_default_shadows_either_name_of_a_setting() -> None:
    """A Dockerfile ``ENV`` under either name would override an operator supplying the other."""
    env_lines = [ln for ln in _dockerfile().splitlines() if ln.strip().startswith("ENV ")]
    for line in env_lines:
        assert not re.search(r"\b(WH|BZ)_", line), f"image ENV declares a dual-named setting: {line}"


def _run_entrypoint(tmp_path: Path, env: dict[str, str], *command: str) -> dict[str, str]:
    """Runs the entrypoint's explicit-command path with ``env``, returning the environment the command saw."""
    environ = {k: v for k, v in os.environ.items() if not k.startswith(("WH_", "BZ_"))}
    environ.update(env)
    out = subprocess.run(
        ["sh", str(_DOCKER_DIR / "entrypoint.sh"), "env", *command],
        env=environ,
        capture_output=True,
        text=True,
        check=True,
        cwd=tmp_path,
    ).stdout
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


def test_entrypoint_applies_its_defaults_under_the_winter_names_when_neither_is_set(tmp_path: Path) -> None:
    seen = _run_entrypoint(tmp_path, {})
    assert seen["WH_DIR"] == "/var/lib/blizzard/hub"
    assert seen["WH_HOST"] == "0.0.0.0"
    assert seen["WH_LOG_FORMAT"] == "json"


def test_entrypoint_never_defaults_a_setting_its_deprecated_name_supplies(tmp_path: Path) -> None:
    seen = _run_entrypoint(tmp_path, {"BZ_HUB_DIR": "/srv/hub", "BZ_HUB_HOST": "127.0.0.1", "BZ_LOG_FORMAT": "text"})
    assert "WH_DIR" not in seen and "WH_HOST" not in seen and "WH_LOG_FORMAT" not in seen
    assert seen["BZ_HUB_DIR"] == "/srv/hub"


def test_healthcheck_resolves_the_port_through_the_listeners_pair() -> None:
    block = _dockerfile()[_dockerfile().index("HEALTHCHECK") :]
    command = re.search(r'python3 -c "(.*)"', block)
    assert command, "the healthcheck is a stdlib python probe"
    for environ, port in (
        ({}, "8421"),
        ({"BZ_HUB_PORT": "9000"}, "9000"),
        ({"WH_PORT": "9100"}, "9100"),
        ({"WH_PORT": "9100", "BZ_HUB_PORT": "9100"}, "9100"),
    ):
        opened: list[str] = []

        def urlopen(url: str, timeout: float, sink: list[str] = opened) -> None:
            sink.append(url)

        fake = types.SimpleNamespace(urlopen=urlopen)
        fake_os = types.SimpleNamespace(environ=environ)
        source = command.group(1).replace("import os, urllib.request as u; ", "")
        exec(source, {"os": fake_os, "u": fake})
        assert opened == [f"http://127.0.0.1:{port}/api/health"], environ


def test_healthcheck_hits_the_health_endpoint_with_no_curl() -> None:
    text = _dockerfile()
    assert "HEALTHCHECK" in text
    healthcheck_block = text[text.index("HEALTHCHECK") :]
    assert "/api/health" in healthcheck_block
    assert "curl" not in healthcheck_block, "no curl in the base image — use the stdlib request"


def test_entrypoint_scaffolds_then_migrates_then_execs_host() -> None:
    text = _entrypoint()
    init_idx = text.index("winter-fleet hub init")
    migrate_idx = text.index("winter-fleet hub migrate")
    host_idx = text.index("winter-fleet hub host")
    assert init_idx < migrate_idx < host_idx, "entrypoint must scaffold (if absent), then migrate, then host"
    host_line = next(ln for ln in text.splitlines() if "winter-fleet hub host" in ln)
    assert host_line.strip().startswith("exec "), "the host step must be `exec`'d — the entrypoint becomes the daemon"


def test_entrypoint_scaffolds_only_when_the_config_file_is_absent() -> None:
    """An unconditional `init` would migrate twice (once inside `init`, once via the
    entrypoint's own explicit `migrate` step) and blur the scaffold->migrate->host
    ordering this file exists to keep literal."""
    text = _entrypoint()
    assert re.search(
        r"if\s+\[\s*!\s*-f\s+\S*winter-hub\.toml\S*\s*\]\s*&&\s*\[\s*!\s*-f\s+\S*blizzard-hub\.toml\S*\s*\]", text
    ), "the `init` call must be behind a conditional on the absence of both config file names"


def _drop_placeholders(hub_dir: Path) -> None:
    """Run the entrypoint's placeholder cleanup alone against ``hub_dir``."""
    text = _entrypoint()
    start = text.index("drop_placeholder() {")
    end = text.index("drop_placeholder blizzard-hub.toml winter-hub.toml\n") + len(
        "drop_placeholder blizzard-hub.toml winter-hub.toml\n"
    )
    subprocess.run(
        ["sh", "-eu", "-c", text[start:end]], env={"hub_dir": str(hub_dir), "PATH": os.environ["PATH"]}, check=True
    )


@pytest.mark.parametrize(
    ("config", "placeholder"), [("winter-hub.toml", "blizzard-hub.toml"), ("blizzard-hub.toml", "winter-hub.toml")]
)
def test_entrypoint_drops_an_empty_placeholder_beside_either_config_name(
    tmp_path: Path, config: str, placeholder: str
) -> None:
    (tmp_path / config).write_text("port = 8421\n")
    (tmp_path / placeholder).write_text("")

    _drop_placeholders(tmp_path)

    assert (tmp_path / config).read_text() == "port = 8421\n"
    assert not (tmp_path / placeholder).exists()


def test_entrypoint_keeps_a_placeholder_it_cannot_remove(tmp_path: Path) -> None:
    (tmp_path / "winter-hub.toml").write_text("port = 8421\n")
    (tmp_path / "blizzard-hub.toml").write_text("")
    tmp_path.chmod(0o500)
    try:
        _drop_placeholders(tmp_path)
    finally:
        tmp_path.chmod(0o700)

    assert (tmp_path / "blizzard-hub.toml").exists()


def test_daemon_startup_path_carries_no_migrate_call() -> None:
    """``hub host``'s CLI command must never call migrate itself — the systemd unit's
    ``ExecStartPre`` owns that step; folding it in would let a concurrent instance race
    a migration against a daemon that just started serving."""
    cli_text = (_REPO_ROOT / "src" / "winter_fleet" / "hub" / "cli" / "runtime.py").read_text()
    match = re.search(r"\ndef host\(.*?(?=\n@|\Z|\ndef )", cli_text, re.DOTALL)
    assert match, "could not locate hub cli's host() command body"
    assert "migrate" not in match.group(0), "hub host's CLI command must not call migrate itself"


def test_readme_documents_the_mount_and_env_vars() -> None:
    readme = (_DOCKER_DIR / "README.md").read_text()
    assert "/var/lib/blizzard/hub" in readme
    for var in ("WH_DB_URL", "WH_HOST", "WH_PORT", "WH_DIR"):
        assert var in readme, f"packaging/docker/README.md must document {var}"

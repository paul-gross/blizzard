"""The daemons and verbs a rehearsal runs under an installation — always as subprocesses.

Nothing here imports the installation: its config comes from its own ``init``, then edits to the
TOML text, so a baseline's directories never carry HEAD's shapes."""

from __future__ import annotations

import functools
import re
import socket
import subprocess
from dataclasses import dataclass
from pathlib import Path

import httpx2

from blizzard.tools.release_install import Installation
from tests.support.fleet_launchers import await_http, terminate
from tests.support.runner_join import runner_spawn_env
from tests.support.scaffolding import (
    LISTENING_FILE,
    await_listening_url,
    listening_args,
    refused_address,
    spawn_daemon,
    write_mock_harness_credentials,
)

#: The mock harness's fence variable, which a worker reaches only through the runner's passthrough list.
FENCE_VAR = "BLIZZARD_MOCK_HARNESS_FENCE"
#: The deprecated variable every host ticks on, and its interval: a supported release reads only it.
TICK_SECONDS_VAR = "BZ_RUNNER_TICK_SECONDS"
TICK_SECONDS = 0.3
_HUB_DB_VAR = "BZ_HUB_DB_URL"
#: The mock harness binaries a shaped host file names, Claude Code's then OpenCode's.
_MOCK_HARNESSES = ("mock-claude-code", "mock-opencode")


def baseline_daemon_port() -> int:
    """A localhost port free at the moment of asking, for a daemon's first start under a baseline release.

    The one test-side port choice the tiers keep (``bzh:daemon-binds-port-zero``): a release older than
    ``--listening-file`` cannot bind ``--port 0`` and say where it landed, so its first start needs a port
    chosen for it. The socket closes before the daemon binds, so another process can take the port in
    between; that race lasts only until every supported release ships the flag."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@functools.cache
def _publishes_listening_file(installation: Installation, daemon: str) -> bool:
    """Whether ``installation``'s ``daemon host`` takes ``--listening-file`` — a candidate does, an older baseline not."""
    return "--listening-file" in installation.run(daemon, "host", "--help").stdout


def _port_args(installation: Installation, daemon: str, listening: Path, port: int) -> tuple[list[str], bool]:
    """The ``host`` flags pinning ``port``, with ``--listening-file`` when the installation publishes one."""
    if _publishes_listening_file(installation, daemon):
        return listening_args(listening, port), True
    return ["--port", str(port)], False


class StepFailure(AssertionError):
    """A rehearsal failure, attributed to the step, the baseline, and the backend it happened under."""


@dataclass(frozen=True)
class Leg:
    """Whose upgrade this is: the attribution every failure carries."""

    baseline: str
    backend: str

    def fail(self, step: str, detail: str) -> StepFailure:
        return StepFailure(f"[{step}, {self.baseline}, {self.backend}] {detail}")


@dataclass
class Hub:
    """One hub directory, hosted by whichever installation is given, always on ``port`` — chosen with
    :func:`baseline_daemon_port` for its first start under the baseline, and pinned on every restart."""

    dir: Path
    db_url: str | None
    port: int = 0
    proc: subprocess.Popen[str] | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def store_url(self) -> str:
        return self.db_url or f"sqlite:///{self.dir / 'data' / 'hub.db'}"

    def _db_env(self) -> dict[str, str]:
        return {_HUB_DB_VAR: self.db_url} if self.db_url else {}

    def _db_flags(self) -> list[str]:
        return ["--allow-external-db"] if self.db_url else []

    def init(self, installation: Installation) -> None:
        done = installation.run(
            "blizzard-hub", "init", str(self.dir), *self._db_flags(), env=installation.env(self._db_env())
        )
        assert done.returncode == 0, f"{installation.label} hub init failed:\n{done.stdout}\n{done.stderr}"

    def migrate(self, installation: Installation, *, down: str | None = None) -> subprocess.CompletedProcess[str]:
        args = [
            "blizzard-hub",
            "migrate",
            "--dir",
            str(self.dir),
            *self._db_flags(),
            *(["--down", down] if down else []),
        ]
        return installation.run(*args, env=installation.env(self._db_env()))

    def start(self, installation: Installation) -> httpx2.Client:
        """Host the directory under ``installation`` and answer a client once ``/api/ready`` does."""
        log, listening = self.dir / "daemon.log", self.dir / LISTENING_FILE
        port_args, publishes = _port_args(installation, "blizzard-hub", listening, self.port)
        self.proc = spawn_daemon(
            [str(installation.bin_dir / "blizzard-hub"), "host", "--dir", str(self.dir), "--host", "127.0.0.1",
             *port_args, *self._db_flags()], env=installation.env(self._db_env()), log=log,
        )  # fmt: skip
        if publishes:
            await_listening_url(self.proc, listening, log=log)
        client = httpx2.Client(base_url=self.url, timeout=30.0)
        await_http(self.proc, client, "/api/ready", log=log)
        return client

    def stop(self) -> None:
        if self.proc is not None:
            terminate(self.proc)
            self.proc = None


@dataclass
class Host:
    """One runner host directory, hosted by whichever installation is given, always on ``port`` — chosen with
    :func:`baseline_daemon_port` for its first start under the baseline (its host file names it), and pinned on
    every restart."""

    dir: Path
    port: int = 0
    proc: subprocess.Popen[str] | None = None

    @property
    def store_url(self) -> str:
        return f"sqlite:///{self.dir / 'data' / 'host.db'}"

    def scaffold(self, installation: Installation) -> None:
        """``runner init`` against a hub nothing answers at: the directory is written, nothing is registered."""
        with refused_address() as dead:
            installation.run(
                "blizzard-runner",
                "init",
                str(self.dir),
                "--hub",
                dead,
                env=runner_spawn_env(dead, base=installation.env()),
            )
        assert (self.dir / "blizzard-host.toml").is_file(), f"{installation.label} runner init wrote no host file"

    def init(self, installation: Installation, hub_url: str) -> None:
        """``runner init``, which registers the host and its runner at ``hub_url`` (or the hub a scaffold names)."""
        env = runner_spawn_env(hub_url, base=installation.env())
        done = installation.run("blizzard-runner", "init", str(self.dir), "--hub", hub_url, env=env)
        assert done.returncode == 0, f"{installation.label} runner init failed:\n{done.stdout}\n{done.stderr}"

    def migrate(self, installation: Installation, *, down: str | None = None) -> subprocess.CompletedProcess[str]:
        return installation.run(
            "blizzard-runner", "migrate", "--dir", str(self.dir), *(["--down", down] if down else [])
        )

    def start(self, installation: Installation, hub_url: str) -> None:
        """Host the directory under ``installation`` until its ``/api/ready`` answers."""
        log, listening = self.dir / "daemon.log", self.dir / LISTENING_FILE
        # A supported release predates the host file's tick_seconds and ticks only on the variable.
        env = runner_spawn_env(hub_url, {TICK_SECONDS_VAR: str(TICK_SECONDS), FENCE_VAR: "1"}, base=installation.env())
        port_args, publishes = _port_args(installation, "blizzard-runner", listening, self.port)
        command = [str(installation.bin_dir / "blizzard-runner"), "host", "--dir", str(self.dir), *port_args]
        if len(str(self.dir.resolve() / "host.sock")) > 107:
            command = [str(installation.bin_dir / "python"), "-I", str(Path(__file__).with_name("host_entry.py")),
                       str(self.dir), "host", "--dir", str(self.dir), *port_args]  # fmt: skip
        self.proc = spawn_daemon(command, env=env, log=log)  # fmt: skip
        if publishes:
            await_listening_url(self.proc, listening, log=log)
        with httpx2.Client(base_url=f"http://127.0.0.1:{self.port}", timeout=30.0) as client:
            await_http(self.proc, client, "/api/ready", log=log)

    def stop(self) -> None:
        if self.proc is not None:
            terminate(self.proc)
            self.proc = None


def shape_host_file(host: Host, *, name: str, hub_url: str, project: str, workspace: Path, mock_bin: Path) -> None:
    """Point a scaffolded host file at the hub, the fixture workspace, and the mock harness, by editing its text."""
    claude, opencode = write_mock_harness_credentials(host.dir)
    origin = workspace.parent / "origins" / "toy-api.git"
    path = host.dir / "blizzard-host.toml"
    text = path.read_text()
    if "[[workspace]]" not in text:
        text = text.replace(
            "[[runner]]",
            '[[workspace]]\nid = "workspace-local"\nroot = ""\nprovider = "basic"\nenvs = ["e1"]\n'
            'max_environments = 10\nbase_branch = "main"\nprompt = ""\nprompt_file = ""\nprompt_package = ""\n\n'
            "[[runner]]",
            1,
        )
    for pattern, replacement in (
        (r'^hub_url = ".*"$', f'hub_url = "{hub_url}"'),
        # No tick_seconds: the host ticks on the deprecated variable alone, which the upgrade seeds into its store.
        (r"^port = \d+$", f"port = {host.port}"),
        (
            r"^sample_interval_seconds = (\d+)$",
            rf'sample_interval_seconds = \1\ncredentials_path = "{host.dir / "no-such-credentials.json"}"',
        ),
        (r'^root = ""$', f'root = "{workspace}"'),
        (
            r'^prompt_package = ""$',
            f'prompt_package = ""\n\n[[workspace.repo]]\nname = "toy-api"\nurl = "file://{origin}"',
        ),
        (r'^name = "runner-local"$', f'name = "{name}"'),
        (r'project = "default"', f'project = "{project}"'),
        (r'^transcripts_root = ""$', f'transcripts_root = "{workspace / ".blizzard-mock-harness" / "transcripts"}"'),
        (r'^(worker_settings_path = ".*")$', rf'\1\nclaude_code_credentials_path = "{claude}"'),
        (r'^binary = "claude"$', f'binary = "{mock_bin / _MOCK_HARNESSES[0]}"'),
        (r'^binary = "opencode"$', f'binary = "{mock_bin / _MOCK_HARNESSES[1]}"\nauth_path = "{opencode}"'),
        (r"^env_passthrough = \[\]$", f'env_passthrough = ["{FENCE_VAR}"]'),
    ):
        text, count = re.subn(pattern, replacement, text, count=1, flags=re.MULTILINE)
        assert count == 1, f"{path} has no line matching {pattern!r}"
    path.write_text(text)


def point_mock_harness(host: Host, mock_bin: Path) -> None:
    """Repoint a shaped host file's mock harness binaries at ``mock_bin``'s.

    A runner speaks its own day's harness CLI, which the baseline's mock may not answer — a worker of a newer
    runner asks for an output format an older mock refuses — so each runner drives the mock of its own day."""
    path = host.dir / "blizzard-host.toml"
    text = path.read_text()
    for name in _MOCK_HARNESSES:
        pattern = rf'^binary = ".*/{re.escape(name)}"$'
        text, count = re.subn(pattern, f'binary = "{mock_bin / name}"', text, count=1, flags=re.MULTILINE)
        assert count == 1, f"{path} has no line matching {pattern!r}"
    path.write_text(text)

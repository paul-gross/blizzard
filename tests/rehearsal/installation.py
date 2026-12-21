"""The daemons and verbs a rehearsal runs under an installation — always as subprocesses.

Nothing here imports the installation: its config comes from its own ``init``, then edits to the
TOML text, so a baseline's directories never carry HEAD's shapes."""

from __future__ import annotations

import functools
import os
import re
import shutil
import socket
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import httpx2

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
from winter_fleet.foundation.setting_names import (
    HOST_CONFIG_FILE,
    HUB_CONFIG_FILE,
    HUB_DB_URL,
    HUB_DIR,
    RUNNER_DIR,
    SettingName,
)
from winter_fleet.tools.release_install import Installation

#: The mock harness's fence variable, which a worker reaches only through the runner's passthrough list.
FENCE_VAR = "BLIZZARD_MOCK_HARNESS_FENCE"
#: The interval every host ticks at, stated in its host file as ``tick_seconds``.
TICK_SECONDS = 0.3
#: What the deprecated aliases of a setting start with.
_LEGACY_PREFIXES = ("BZ_", "BLIZZARD_")
#: The mock harness's own variables, such as :data:`FENCE_VAR`: the mock reads them, the product never does.
_MOCK_PREFIX = "BLIZZARD_MOCK_"
#: The executables a candidate installs under their old names.
DEPRECATED_EXECUTABLES = ("blizzard", "blizzard-hub", "blizzard-runner")
#: The line an old program name prints on stderr before the command it carries runs.
DEPRECATION_NOTICE = re.compile(r"`[^`]+` is deprecated\. Use `[^`]+`\.")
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
def _publishes_listening_file(
    installation: Installation, command: tuple[str, ...], env: frozenset[tuple[str, str]]
) -> bool:
    """Whether ``installation``'s ``command host`` takes ``--listening-file`` — a candidate does, an older baseline not."""
    return "--listening-file" in installation.run(*command, "host", "--help", env=dict(env)).stdout


def _port_args(
    installation: Installation, command: list[str], env: dict[str, str], listening: Path, port: int
) -> tuple[list[str], bool]:
    """The ``host`` flags pinning ``port``, with ``--listening-file`` when the installation publishes one."""
    if _publishes_listening_file(installation, tuple(command), frozenset(env.items())):
        return listening_args(listening, port), True
    return ["--port", str(port)], False


@dataclass(frozen=True)
class Inputs:
    """How a leg names what it hands an installation: each daemon and verb under ``blizzard-hub`` and
    ``blizzard-runner`` with every setting under its deprecated name, or — ``winter`` — under ``winter-fleet hub`` and
    ``winter-fleet runner`` with every setting under its Winter name and no deprecated alias left in the environment.

    ``dir_from_env`` hands a daemon its root through the root's variable rather than ``--dir``, so the variable is the
    one the process must read to find its store. ``path`` replaces the inherited ``PATH``, so a worker finds only the
    clients it names."""

    winter: bool = False
    dir_from_env: bool = False
    path: str | None = None

    def command(self, role: str) -> list[str]:
        """The executable name and leading words that run ``role``'s verbs, relative to an installation's bin dir."""
        return ["winter-fleet", role] if self.winter else [f"blizzard-{role}"]

    def variable(self, setting: SettingName) -> str:
        return setting.name if self.winter else setting.legacy

    def env(self, base: Mapping[str, str], settings: Mapping[SettingName, str]) -> dict[str, str]:
        """``base`` with each of ``settings`` under this leg's name for it; under ``winter``, every deprecated alias
        scrubbed first — inherited ones included — and ``PATH`` replaced."""
        env = dict(base)
        if self.winter:
            env = {key: value for key, value in env.items() if not is_legacy_alias(key)}
        if self.path is not None:
            env["PATH"] = self.path
        env.update({self.variable(setting): value for setting, value in settings.items()})
        return env


def is_legacy_alias(variable: str) -> bool:
    """Whether ``variable`` is a deprecated product spelling: a ``BZ_`` or ``BLIZZARD_`` name the mock does not own."""
    return variable.startswith(_LEGACY_PREFIXES) and not variable.startswith(_MOCK_PREFIX)


#: The baselines' and the supported-old-inputs leg's naming.
LEGACY = Inputs()


def without_deprecated_executables(installation: Installation) -> Installation:
    """``installation`` with its old program names removed, so only ``winter-fleet`` runs it."""
    for name in DEPRECATED_EXECUTABLES:
        (installation.bin_dir / name).unlink()
    return installation


def worker_path(installation: Installation, shims: Path) -> str:
    """A ``PATH`` holding ``installation``'s bin dir, the native ``winter`` client alone in ``shims``, and the system
    directories: no deprecated program name resolves on it."""
    client = shutil.which("winter")
    assert client is not None, "the replacement-only leg's workers need the native `winter` client on PATH"
    shims.mkdir(parents=True, exist_ok=True)
    link = shims / "winter"
    if not link.exists():
        link.symlink_to(client)
    path = os.pathsep.join((str(installation.bin_dir), str(shims), "/usr/local/bin", "/usr/bin", "/bin"))
    for name in DEPRECATED_EXECUTABLES:
        found = shutil.which(name, path=path)
        assert found is None, f"the replacement-only PATH resolves the deprecated {name} at {found}"
    return path


@dataclass(frozen=True)
class Launch:
    """The argv a daemon was spawned with and the environment it was handed."""

    argv: list[str]
    env: dict[str, str]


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
    inputs: Inputs = LEGACY
    launch: Launch | None = field(default=None, repr=False)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def store_url(self) -> str:
        return self.db_url or f"sqlite:///{self.dir / 'data' / 'hub.db'}"

    @property
    def config(self) -> Path:
        """The root's config file under whichever name it holds."""
        return HUB_CONFIG_FILE.resolve(self.dir)

    def _env(self, installation: Installation, *, root: bool) -> dict[str, str]:
        settings = {HUB_DB_URL: self.db_url} if self.db_url else {}
        if root and self.inputs.dir_from_env:
            settings[HUB_DIR] = str(self.dir)
        return self.inputs.env(installation.env(), settings)

    def _dir_flags(self) -> list[str]:
        return [] if self.inputs.dir_from_env else ["--dir", str(self.dir)]

    def _db_flags(self) -> list[str]:
        return ["--allow-external-db"] if self.db_url else []

    def init(self, installation: Installation) -> None:
        done = installation.run(
            *self.inputs.command("hub"),
            "init",
            str(self.dir),
            *self._db_flags(),
            env=self._env(installation, root=False),
        )
        assert done.returncode == 0, f"{installation.label} hub init failed:\n{done.stdout}\n{done.stderr}"

    def migrate(self, installation: Installation, *, down: str | None = None) -> subprocess.CompletedProcess[str]:
        args = [
            *self.inputs.command("hub"),
            "migrate",
            *self._dir_flags(),
            *self._db_flags(),
            *(["--down", down] if down else []),
        ]
        return installation.run(*args, env=self._env(installation, root=True))

    def start(self, installation: Installation) -> httpx2.Client:
        """Host the directory under ``installation`` and answer a client once ``/api/ready`` does."""
        log, listening = self.dir / "daemon.log", self.dir / LISTENING_FILE
        command, env = self.inputs.command("hub"), self._env(installation, root=True)
        port_args, publishes = _port_args(installation, command, env, listening, self.port)
        argv = [str(installation.bin_dir / command[0]), *command[1:], "host", *self._dir_flags(),
                "--host", "127.0.0.1", *port_args, *self._db_flags()]  # fmt: skip
        self.launch = Launch(argv, env)
        self.proc = spawn_daemon(argv, env=env, log=log)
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
    inputs: Inputs = LEGACY
    launch: Launch | None = field(default=None, repr=False)

    @property
    def store_url(self) -> str:
        return f"sqlite:///{self.dir / 'data' / 'host.db'}"

    @property
    def config(self) -> Path:
        """The root's config file under whichever name it holds."""
        return HOST_CONFIG_FILE.resolve(self.dir)

    def _env(self, base: dict[str, str]) -> dict[str, str]:
        settings = {RUNNER_DIR: str(self.dir)} if self.inputs.dir_from_env else {}
        return self.inputs.env(base, settings)

    def _dir_flags(self) -> list[str]:
        return [] if self.inputs.dir_from_env else ["--dir", str(self.dir)]

    def scaffold(self, installation: Installation) -> None:
        """``runner init`` against a hub nothing answers at: the directory is written, nothing is registered."""
        with refused_address() as dead:
            installation.run(
                *self.inputs.command("runner"),
                "init",
                str(self.dir),
                "--hub",
                dead,
                env=self._env(runner_spawn_env(dead, base=installation.env())),
            )
        assert self.config.is_file(), f"{installation.label} runner init wrote no host file"

    def init(self, installation: Installation, hub_url: str) -> None:
        """``runner init``, which registers the host and its runner at ``hub_url`` (or the hub a scaffold names)."""
        env = self._env(runner_spawn_env(hub_url, base=installation.env()))
        done = installation.run(*self.inputs.command("runner"), "init", str(self.dir), "--hub", hub_url, env=env)
        assert done.returncode == 0, f"{installation.label} runner init failed:\n{done.stdout}\n{done.stderr}"

    def migrate(self, installation: Installation, *, down: str | None = None) -> subprocess.CompletedProcess[str]:
        return installation.run(
            *self.inputs.command("runner"), "migrate", *self._dir_flags(), *(["--down", down] if down else []),
            env=self._env(installation.env()),
        )  # fmt: skip

    def start(self, installation: Installation, hub_url: str) -> None:
        """Host the directory under ``installation`` until its ``/api/ready`` answers."""
        log, listening = self.dir / "daemon.log", self.dir / LISTENING_FILE
        env = self._env(runner_spawn_env(hub_url, {FENCE_VAR: "1"}, base=installation.env()))
        command = self.inputs.command("runner")
        port_args, publishes = _port_args(installation, command, env, listening, self.port)
        argv = [str(installation.bin_dir / command[0]), *command[1:], "host", *self._dir_flags(), *port_args]
        if len(str(self.dir.resolve() / "host.sock")) > 107:
            argv = [str(installation.bin_dir / "python"), "-I", str(Path(__file__).with_name("host_entry.py")),
                    str(self.dir), *command, "host", *self._dir_flags(), *port_args]  # fmt: skip
        self.launch = Launch(argv, env)
        self.proc = spawn_daemon(argv, env=env, log=log)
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
    path = host.config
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
        (r'^hub_url = ".*"$', f'hub_url = "{hub_url}"\ntick_seconds = {TICK_SECONDS}'),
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
    path = host.config
    text = path.read_text()
    for name in _MOCK_HARNESSES:
        pattern = rf'^binary = ".*/{re.escape(name)}"$'
        text, count = re.subn(pattern, f'binary = "{mock_bin / name}"', text, count=1, flags=re.MULTILINE)
        assert count == 1, f"{path} has no line matching {pattern!r}"
    path.write_text(text)

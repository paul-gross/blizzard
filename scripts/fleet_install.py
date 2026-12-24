"""Install each staged Fleet client through the pinned Winter launcher in disposable homes, and check the result."""

import hashlib
import json
import os
import subprocess
import tempfile
import threading
import tomllib
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from fleet_archive import ROLES, ArchiveError, Member, archive_name, check
from fleet_launcher import PUBLISHERS, GitHub, Pins, fetch_launcher, launcher_name

REPOSITORIES = PUBLISHERS
FORK, OFFICIAL = REPOSITORIES
_LOCALE = ("LANG", "LC_ALL", "LC_CTYPE")
_COMMAND_SECONDS = 600

# Yields the variables the install process alone needs, and judges what the source saw when it closes.
Source = Callable[[str, str], AbstractContextManager[dict[str, str]]]


@contextmanager
def public(repository: str, role: str) -> Generator[dict[str, str]]:
    """The launcher's own public endpoints."""
    yield {}


def loopback(version: str, target: str, out: Path) -> Source:
    """A release server on 127.0.0.1 holding only the role under test's staged pair."""

    @contextmanager
    def serve(repository: str, role: str) -> Generator[dict[str, str]]:
        name = archive_name(f"winter-{role}", target)
        prefix = f"/{repository}/releases/download/v{version}/"
        files = {prefix + asset: (out / asset).read_bytes() for asset in (name, name + ".sha256")}
        seen: list[tuple[str, str]] = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body = files.get(self.path)
                if body is None:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
                # Every response passes here, refused methods included.
                seen.append((self.command, self.path))

            def log_message(self, format: str, *args: Any) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            origin = f"http://127.0.0.1:{server.server_address[1]}"
            yield {"WINTER_RELEASE_DOWNLOAD_URL": origin, "WINTER_RELEASE_API_URL": origin}
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
        expected = {("GET", path) for path in files}
        if set(seen) != expected:
            raise ArchiveError(name, f"expected requests {sorted(expected)}, observed {sorted(set(seen))}")

    return serve


def _tree(root: Path) -> dict[str, bytes]:
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def _run(role: str, argv: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    what = " ".join([Path(argv[0]).name, *argv[1:]])
    try:
        result = subprocess.run(
            argv, cwd=cwd, env=env, capture_output=True, text=True, errors="replace", timeout=_COMMAND_SECONDS
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ArchiveError(role, f"{what}: {error}") from error
    if result.returncode:
        raise ArchiveError(role, f"{what}: exited {result.returncode}: {result.stderr.strip()}")
    return result


def _check_entry(entry: Path, role: str, version: str, target: str, staged: list[Member]) -> None:
    """The installed entry is the staged archive's files, except for the expanded manifest."""
    executable = f"winter-{role}"
    prefix = f"{executable}-{target}/"
    want = {member.path.removeprefix(prefix): member.data for member in staged if member.data is not None}
    if not entry.is_dir() or entry.is_symlink():
        raise ArchiveError(executable, f"no installed entry at {entry}")
    found = {str(path.relative_to(entry)) for path in entry.rglob("*")}
    if found != set(want):
        raise ArchiveError(executable, f"installed {sorted(found)}, expected {sorted(want)}")
    for name, data in want.items():
        path = entry / name
        if path.is_symlink() or not path.is_file():
            raise ArchiveError(executable, f"installed {name} is not a regular file")
        if name != "component.toml" and path.read_bytes() != data:
            raise ArchiveError(executable, f"installed {name} differs from the staged archive")
    manifest = {"role": role, "version": version, "target": target, "handoff": 1, "executable": executable}
    try:
        installed = tomllib.loads((entry / "component.toml").read_bytes().decode())
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ArchiveError(executable, f"unreadable installed manifest: {error}") from error
    if installed != manifest or type(installed["handoff"]) is not int:
        raise ArchiveError(executable, f"installed manifest is {installed}, expected {manifest}")
    if not (entry / executable).stat().st_mode & 0o100:
        raise ArchiveError(executable, "installed executable is not executable")


def _isolated(cache: Path, home_cache: Path, role: str, fork: bool) -> None:
    other = "runner" if role == "hub" else "hub"
    unwanted = [home_cache / "winter" / "versions" / other]
    unwanted.append(cache / "winter" / ("versions" if fork else "rehearsals"))
    for path in unwanted:
        if path.exists() or path.is_symlink():
            raise ArchiveError(f"winter-{role}", f"unexpected cache {path}")


def _install_role(
    role: str,
    version: str,
    repository: str,
    target: str,
    launcher: Path,
    staged: list[Member],
    source: Source,
    offline: bool,
) -> None:
    executable = f"winter-{role}"
    fork = repository == FORK
    with tempfile.TemporaryDirectory(prefix=f"fleet-install-{role}-") as scratch:
        base = Path(scratch).resolve()
        home, config, cache, work, tools, temp = (
            base / name for name in ("home", "config", "cache", "work", "path", "tmp")
        )
        for directory in (home, config, cache, work, tools, temp):
            directory.mkdir()
        (work / ".winterrc").write_text(f'[versions]\n{role} = "{version}"\n')
        # Built from nothing, so no inherited release, cache or service setting can reach a client.
        env = {
            **{name: os.environ[name] for name in _LOCALE if name in os.environ},
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(config),
            "XDG_CACHE_HOME": str(cache),
            "PATH": str(tools),
            "TMPDIR": str(temp),
        }
        selection = _tree(work), _tree(config)
        home_cache = cache / "winter" / "rehearsals" / repository if fork else cache
        variable = f"WINTER_{role.upper()}_RELEASE_REPO"
        with source(repository, role) as extra:
            override = {variable: repository} if fork else {}
            installed = _run(executable, [str(launcher), "install", role, version], work, {**env, **extra, **override})
        if installed.stdout != f"{role} {version} fetched\n":
            raise ArchiveError(executable, f"install reported {installed.stdout!r}")
        notice = f"winter: {role} rehearsal from {repository}; XDG_CACHE_HOME={home_cache}"
        if fork and notice not in installed.stderr.splitlines():
            raise ArchiveError(executable, f"install did not report {notice!r}: {installed.stderr.strip()!r}")
        entry = home_cache / "winter" / "versions" / role / version / target
        _check_entry(entry, role, version, target, staged)
        _isolated(cache, home_cache, role, fork)
        launched = [str(launcher), *(["--offline"] if offline else []), role]
        for prefix, usage, launch_env in (
            ([str(entry / executable)], f"Usage: {executable} ", env),
            (launched, f"Usage: winter {role} ", {**env, "XDG_CACHE_HOME": str(home_cache)}),
        ):
            stdout = _run(executable, [*prefix, "--help"], work, launch_env).stdout
            if not any(line.startswith(usage) for line in stdout.splitlines()):
                raise ArchiveError(executable, f"--help has no line starting {usage!r}: {stdout[:80]!r}")
            stdout = _run(executable, [*prefix, "--version"], work, launch_env).stdout
            if stdout != f"{executable} {version}\n":
                raise ArchiveError(executable, f"expected {executable} {version}, got {stdout!r}")
        if (_tree(work), _tree(config)) != selection:
            raise ArchiveError(executable, "a launch changed the version selection files")
        _isolated(cache, home_cache, role, fork)


def _record(record: dict[str, str]) -> None:
    line = json.dumps(record)
    print(f"install record {line}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as stream:
            stream.write(f"Fleet client install record\n\n```json\n{line}\n```\n\n")


def _job() -> tuple[str, str]:
    server, repository, run = (
        os.environ.get(name) for name in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID")
    )
    url = f"{server}/{repository}/actions/runs/{run}" if server and repository and run else "local"
    return url, os.environ.get("GITHUB_SHA") or "local"


def clean_install(
    repositories: tuple[str, ...],
    version: str,
    target: str,
    out: Path,
    pins: Pins,
    github: GitHub,
    source: Source,
    mode: str,
) -> None:
    """Install and launch each role from each repository; a role's record is written only once it passed."""
    bundle = check(target, out)
    run_url, commit = _job()
    with tempfile.TemporaryDirectory(prefix="fleet-launcher-") as scratch:
        launcher = fetch_launcher(pins, target, Path(scratch).resolve(), github)
        for repository in repositories:
            for executable in ROLES:
                role = executable.removeprefix("winter-")
                name = archive_name(executable, target)
                try:
                    _install_role(role, version, repository, target, launcher, bundle[name], source, pins.offline)
                except ArchiveError as error:
                    raise ArchiveError(error.subject, f"{mode} from {repository}: {error}") from error
                _record(
                    {
                        "run": run_url,
                        "commit": commit,
                        "version": version,
                        "target": target,
                        "role": role,
                        "launcher": pins.launcher,
                        "launcher_archive": launcher_name(target),
                        "repository": repository,
                        "mode": mode,
                        "archive_sha256": hashlib.sha256((out / name).read_bytes()).hexdigest(),
                        "direct": "passed",
                        "launched": "passed",
                    }
                )

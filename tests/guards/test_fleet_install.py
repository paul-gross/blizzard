"""Run the clean install against a fixture launcher and fixture Fleet bundle that record what they observe."""

import hashlib
import importlib
import io
import json
import socket
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

_VERSION = "1.2.3-rc.1"
_FORK = "paul-gross/blizzard"
_OFFICIAL = "c5xlabs/winter-fleet"

# The launcher and both clients append what they were started with, then act out any requested fault.
_OBSERVE = """\
#!PYTHON
import json, os, subprocess, sys, urllib.request
from pathlib import Path

WORLD = Path("WORLD_DIR")
fault = (WORLD / "fault").read_text() if (WORLD / "fault").exists() else ""
with (WORLD / "log").open("a") as log:
    rc = Path(".winterrc")
    seen = {"argv": sys.argv, "env": dict(os.environ), "cwd": sorted(os.listdir(".")), "winterrc": rc.read_text()}
    seen["path"] = os.listdir(os.environ["PATH"])
    log.write(json.dumps(seen) + "\\n")
"""

_CLIENT = """\
role = "ROLE"
if fault == "direct-exit" and role == "winter-runner":
    sys.exit(3)
if sys.argv[1] == "--help":
    print("Steer it\\n\\nUsage: " + ("someone-else" if fault == "direct-help" else role) + " [OPTIONS] <COMMAND>")
else:
    print(role + " " + ("0.0.0" if fault == "direct-version" else "VERSION"))
"""

_LAUNCHER = """\
args = sys.argv[1:]
env = os.environ
cache = Path(env["XDG_CACHE_HOME"])
if args[0] == "install":
    _, role, version = args
    if fault == "install-exit" or (fault == "runner-exit" and role == "runner"):
        sys.exit("cannot install")
    repo = env.get("WINTER_" + role.upper() + "_RELEASE_REPO")
    home = cache / "winter/rehearsals" / repo if repo else cache
    name = "winter-" + role + "-TARGET.tar.xz"
    base = env.get("WINTER_RELEASE_DOWNLOAD_URL")
    fetched = {}
    for asset in (name,) if fault == "skip-request" else (name + ".sha256", name):
        if base:
            url = base + "/" + (repo or "c5xlabs/winter-fleet") + "/releases/download/v" + version + "/" + asset
            fetched[asset] = urllib.request.urlopen(url).read()
        else:
            fetched[asset] = (Path("BUNDLE_DIR") / asset).read_bytes()
    if fault == "extra-request" and base:
        try:
            urllib.request.urlopen(base + "/repos/other/releases")
        except OSError:
            pass
    import io, tarfile
    entry = home / "winter/versions" / role / version / "TARGET"
    entry.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(fetched[name])) as tar:
        for member in tar.getmembers()[1:]:
            path = entry / member.name.split("/", 1)[1]
            path.write_bytes(tar.extractfile(member).read())
            path.chmod(member.mode)
    manifest = {"role": role, "version": version, "target": "TARGET", "handoff": 1, "executable": "winter-" + role}
    if fault == "manifest":
        manifest["version"] = "0.0.0"
    if fault == "manifest-type":
        manifest["handoff"] = True
    if fault != "declaration":
        (entry / "component.toml").write_text("".join(k + " = " + json.dumps(v) + "\\n" for k, v in manifest.items()))
    if fault == "wrong-binary":
        (entry / ("winter-" + role)).write_text("#!/bin/sh\\n")
    if fault == "extra-file":
        (entry / "extra").write_text("x")
    if fault == "missing-file":
        (entry / "LICENSE").unlink()
    if fault == "not-executable":
        (entry / ("winter-" + role)).chmod(0o644)
    if fault == "official-cache-too" and repo:
        (cache / "winter/versions").mkdir(parents=True)
    if fault == "rehearsal-cache" and not repo:
        (cache / "winter/rehearsals").mkdir(parents=True)
    if fault == "linked-entry":
        entry.rename(entry.with_name("real"))
        entry.symlink_to("real")
    if fault == "linked-file":
        (entry / "LICENSE").rename(home / "LICENSE")
        (entry / "LICENSE").symlink_to(home / "LICENSE")
    if fault == "other-role":
        (home / "winter/versions" / ("runner" if role == "hub" else "hub")).mkdir(parents=True)
    if fault == "selection":
        Path(".winterrc").write_text("[versions]\\n")
    if repo and fault != "no-notice":
        print("winter: " + role + " rehearsal from " + repo + "; XDG_CACHE_HOME=" + str(home), file=sys.stderr)
    print(role + " " + version + (" already-present" if fault == "outcome" else " fetched"))
else:
    offline = args[0] == "--offline"
    role, flag = args[offline:]
    if fault == "launch-absent":
        sys.exit(127)
    entry = cache / "winter/versions" / role / "VERSION" / "TARGET"
    if fault == "launch-config":
        config = Path(env["XDG_CONFIG_HOME"]) / "winter"
        config.mkdir(exist_ok=True)
        (config / "config.toml").write_text("")
    if fault == "launch-cache" and "rehearsals" in str(cache):
        (cache.parents[3] / "winter/versions").mkdir(parents=True, exist_ok=True)
    if flag == "--help":
        print("Steer it\\n\\nUsage: " + ("winter-" + role if fault == "launch-help" else "winter " + role) + " [OPTIONS]")
    elif fault == "launch-version":
        print("winter-" + role + " 0.0.0")
    else:
        sys.stdout.write(subprocess.check_output([str(entry / ("winter-" + role)), flag], text=True))
"""


@dataclass
class World:
    release: Any
    installer: Any
    launcher: Any
    root: Path
    target: str
    out: Path
    pins: Any
    archive: bytes
    checkout: Path
    scratch: Path
    summary: Path

    def download(self, url: str) -> bytes:
        assert url == f"https://github.com/c5xlabs/winter/releases/download/v9.9.9/winter-{self.target}.tar.xz"
        return self.archive

    def rest(self, url: str) -> tuple[Any, str | None]:
        raise AssertionError(url)

    def attested_runs(self, path: Path, tag: str, source_sha: str) -> list[str]:
        raise AssertionError(path)

    def fault(self, name: str) -> None:
        (self.root / "fault").write_text(name)

    def observed(self) -> list[dict[str, Any]]:
        log = self.root / "log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def records(self) -> list[dict[str, Any]]:
        if not self.summary.exists():
            return []
        return [json.loads(line) for line in self.summary.read_text().splitlines() if line.startswith("{")]

    def run(self, stage: str, repository: str = _FORK) -> None:
        self.release.clean_install(
            stage, repository, _VERSION, self.target, self.out, self.root.parent / "launcher.toml"
        )


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> World:
    from tests.support.repo_files import repo_root

    monkeypatch.syspath_prepend(str(repo_root() / "scripts"))  # pyright: ignore[reportUnknownMemberType] -- pytest's untyped path parameter
    release: Any = importlib.import_module("fleet_release")
    installer: Any = importlib.import_module("fleet_install")
    launcher: Any = importlib.import_module("fleet_launcher")
    archives: Any = importlib.import_module("fleet_archive")
    target = release.native_target()
    root = tmp_path / "world"
    checkout, scratch, work, out = (tmp_path / name for name in ("checkout", "scratch", "work", "out"))
    for directory in (root, checkout, scratch, work / "bin", out):
        directory.mkdir(parents=True)

    def script(body: str) -> bytes:
        text = _OBSERVE + body
        for name, value in {
            "PYTHON": sys.executable,
            "WORLD_DIR": str(root),
            "BUNDLE_DIR": str(out),
            "TARGET": target,
            "VERSION": _VERSION,
        }.items():
            text = text.replace(name, value)
        return text.encode()

    for role in archives.ROLES:
        binary = work / "bin" / role
        binary.write_bytes(script(_CLIENT.replace("ROLE", role)))
        binary.chmod(0o755)
    (work / "THIRD-PARTY-NOTICES.md").write_text("notices\n")
    (tmp_path / "LICENSE").write_text("license\n")
    archives.pack(target, work, out, tmp_path / "LICENSE")

    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:xz") as tar:
        data = script(_LAUNCHER)
        info = tarfile.TarInfo(f"winter-{target}/winter")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    digests = dict.fromkeys(archives.TARGETS, "0" * 64)
    digests[target] = hashlib.sha256(raw.getvalue()).hexdigest()
    pins = launcher.Pins("9.9.9", "a" * 40, "https://github.com/c5xlabs/winter/actions/runs/1", False, digests)
    built = World(
        release,
        installer,
        launcher,
        root,
        target,
        out,
        pins,
        raw.getvalue(),
        checkout,
        scratch,
        tmp_path / "summary.md",
    )

    def staged_pins(path: Path) -> Any:
        return built.pins

    monkeypatch.setattr(launcher, "read_pins", staged_pins)
    monkeypatch.setattr(launcher, "PublicGitHub", lambda: built)
    monkeypatch.chdir(checkout)
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    for name in ("LC_ALL", "LC_CTYPE", "GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID", "GITHUB_SHA"):
        monkeypatch.delenv(name, raising=False)
    # Everything a maintainer's shell or a release job might carry that must not reach a client.
    for name, value in {
        "LANG": "C.UTF-8",
        "GITHUB_STEP_SUMMARY": str(built.summary),
        "GITHUB_TOKEN": "secret",
        "BLIZZARD_HUB_URL": "http://service.invalid",
        "WINTER_HUB_RELEASE_REPO": "leaked/fork",
        "WINTER_RUNNER_RELEASE_REPO": "leaked/fork",
        "WINTER_RELEASE_DOWNLOAD_URL": "http://leaked.invalid",
        "WINTER_RELEASE_API_URL": "http://leaked.invalid",
        "WINTER_OFFLINE": "1",
        "XDG_DATA_HOME": "/leaked",
    }.items():
        monkeypatch.setenv(name, value)
    return built


_BASE_ENV = {"LANG", "HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "PATH", "TMPDIR"}
_BASES = {"WINTER_RELEASE_DOWNLOAD_URL", "WINTER_RELEASE_API_URL"}


@pytest.mark.parametrize(("stage", "repository"), [("preflight", _FORK), ("install", _FORK), ("install", _OFFICIAL)])
def test_each_process_sees_only_its_role_version_and_source(world: World, stage: str, repository: str) -> None:
    world.run(stage, repository)

    preflight = stage == "preflight"
    repositories = [_FORK, _OFFICIAL] if preflight else [repository]
    expected = [(repo, role) for repo in repositories for role in ("hub", "runner")]
    calls = world.observed()
    installs = [call for call in calls if call["argv"][1] == "install"]
    assert [call["argv"][1:] for call in installs] == [["install", role, _VERSION] for _, role in expected]
    origins: list[str] = []
    for call, (repo, role) in zip(installs, expected, strict=True):
        override = f"WINTER_{role.upper()}_RELEASE_REPO"
        fork = repo == _FORK
        assert set(call["env"]) == _BASE_ENV | (_BASES if preflight else set()) | ({override} if fork else set())
        assert call["env"].get(override) == (repo if fork else None)
        assert call["winterrc"] == f'[versions]\n{role} = "{_VERSION}"\n' and call["cwd"] == [".winterrc"]
        if preflight:
            origin = call["env"]["WINTER_RELEASE_DOWNLOAD_URL"]
            assert origin == call["env"]["WINTER_RELEASE_API_URL"] and origin.startswith("http://127.0.0.1:")
            origins.append(origin)
    for call in calls:
        assert call["path"] == []
        if call not in installs:
            assert set(call["env"]) == _BASE_ENV
    # Per role: one install, two launches, the client run behind the launched `--version`, and two direct runs.
    assert len(calls) == len(expected) * (1 + 2 + 2 + 1)
    for origin in origins:
        with pytest.raises(OSError), socket.create_connection(("127.0.0.1", int(origin.rsplit(":", 1)[1])), 1):
            pass
    assert not list(world.scratch.iterdir())

    mode = "loopback" if preflight else "published"
    records = world.records()
    assert [(r["repository"], r["role"], r["mode"]) for r in records] == [(*pair, mode) for pair in expected]
    for record in records:
        assert record["run"] == record["commit"] == "local"
        assert (record["version"], record["target"], record["launcher"]) == (_VERSION, world.target, "9.9.9")
        data = (world.out / f"winter-{record['role']}-{world.target}.tar.xz").read_bytes()
        assert record["archive_sha256"] == hashlib.sha256(data).hexdigest()
        assert record["direct"] == record["launched"] == "passed"


def test_an_offline_capable_launcher_is_launched_offline(world: World) -> None:
    pins = world.pins
    world.pins = world.launcher.Pins(pins.launcher, pins.source_sha, pins.run, True, pins.sha256)

    world.run("install")

    launches = [call["argv"][1:] for call in world.observed() if call["argv"][0].endswith("/winter")]
    assert ["--offline", "hub", "--help"] in launches and ["install", "hub", _VERSION] in launches


def test_the_record_names_the_ci_run(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": _FORK,
        "GITHUB_RUN_ID": "42",
        "GITHUB_SHA": "b" * 40,
    }.items():
        monkeypatch.setenv(name, value)

    world.run("install")

    assert world.records()[0]["run"] == f"https://github.com/{_FORK}/actions/runs/42"
    assert world.records()[0]["commit"] == "b" * 40


def test_a_local_run_needs_no_job_summary(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY")

    world.run("install")

    assert capsys.readouterr().out.count("install record {") == 2
    assert not world.summary.exists()


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("install-exit", "exited 1: cannot install"),
        ("outcome", "install reported"),
        ("skip-request", "expected requests"),
        ("extra-request", "expected requests"),
        ("no-notice", "did not report"),
        ("manifest", "installed manifest is"),
        ("manifest-type", "installed manifest is"),
        ("declaration", "installed manifest is"),
        ("wrong-binary", "differs from the staged archive"),
        ("extra-file", "installed "),
        ("missing-file", "installed "),
        ("not-executable", "not executable"),
        ("linked-entry", "no installed entry"),
        ("linked-file", "LICENSE is not a regular file"),
        ("official-cache-too", "unexpected cache"),
        ("launch-cache", "unexpected cache"),
        ("other-role", "unexpected cache"),
        ("selection", "changed the version selection"),
        ("launch-config", "changed the version selection"),
        ("direct-exit", "exited 3"),
        ("direct-help", "has no line starting 'Usage: winter-hub '"),
        ("direct-version", "expected winter-hub"),
        ("launch-absent", "exited 127"),
        ("launch-help", "has no line starting 'Usage: winter hub '"),
        ("launch-version", "expected winter-hub"),
    ],
)
def test_a_wrong_install_or_launch_fails_and_leaves_no_home(world: World, fault: str, reason: str) -> None:
    world.fault(fault)

    with pytest.raises(world.installer.ArchiveError, match=reason) as error:
        world.run("preflight")

    assert "loopback from paul-gross/blizzard" in str(error.value)
    assert not list(world.scratch.iterdir())
    passed = 1 if fault == "direct-exit" else 0  # only the runner's client exits
    assert len(world.records()) == passed


def test_official_mode_refuses_a_rehearsal_cache(world: World) -> None:
    world.fault("rehearsal-cache")

    with pytest.raises(world.installer.ArchiveError, match="unexpected cache"):
        world.run("install", _OFFICIAL)
    assert not list(world.scratch.iterdir()) and not world.records()


def test_only_passing_roles_are_recorded(world: World) -> None:
    world.fault("runner-exit")

    with pytest.raises(world.installer.ArchiveError) as error:
        world.run("preflight")

    assert error.value.subject == "winter-runner"
    assert [record["role"] for record in world.records()] == ["hub"]


def test_an_altered_pin_stops_before_any_process(world: World) -> None:
    pins = world.pins
    altered = {**pins.sha256, world.target: "f" * 64}
    world.pins = world.launcher.Pins(pins.launcher, pins.source_sha, pins.run, False, altered)

    with pytest.raises(world.installer.ArchiveError, match="pinned"):
        world.run("preflight")
    assert not world.observed() and not list(world.scratch.iterdir())


def test_a_stale_staged_bundle_stops_before_any_process(world: World) -> None:
    (world.out / f"winter-hub-{world.target}.tar.xz").write_bytes(b"tampered")

    with pytest.raises(world.installer.ArchiveError, match="stale checksum"):
        world.run("install")
    assert not world.observed()

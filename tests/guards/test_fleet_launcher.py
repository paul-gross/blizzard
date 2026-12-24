"""Check launcher pins and their published evidence against a fake GitHub."""

import hashlib
import http.client
import importlib
import io
import subprocess
import tarfile
import threading
import time
import urllib.request
from collections.abc import Callable, Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from tests.support.repo_files import repo_root

_SHA = "a" * 40
_RUN = "https://github.com/c5xlabs/winter/actions/runs/77"
_REPO = "https://api.github.com/repos/c5xlabs/winter"
_PINS = "fleet-cli-release.toml"


@pytest.fixture
def launcher(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.syspath_prepend(str(repo_root() / "scripts"))  # pyright: ignore[reportUnknownMemberType] -- pytest's untyped path parameter
    return importlib.import_module("fleet_launcher")


def _archive(target: str, script: bytes) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:xz") as tar:
        info = tarfile.TarInfo(f"winter-{target}/winter")
        info.size, info.mode = len(script), 0o755
        tar.addfile(info, io.BytesIO(script))
    return raw.getvalue()


class _GitHub:
    """A complete, passing release; a test breaks one fact of it."""

    def __init__(self, launcher: Any, marker: Path) -> None:
        self.archives = {
            target: _archive(target, f"#!/bin/sh\ntouch {marker}\n# {target}\n".encode()) for target in launcher.TARGETS
        }
        self.files: dict[str, bytes] = {}
        for target, data in self.archives.items():
            name = f"winter-{target}.tar.xz"
            self.files[name] = data
            self.files[name + ".sha256"] = f"{hashlib.sha256(data).hexdigest()} *{name}\n".encode()
        self.files["sha256.sum"] = b"".join(self.files[n] for n in list(self.files) if n.endswith(".sha256")) + b"\n"
        self.run: dict[str, Any] = {
            "repository": {"full_name": "c5xlabs/winter"},
            "path": ".github/workflows/release.yml",
            "event": "push",
            "head_branch": "v1.2.3",
            "head_sha": _SHA,
            "status": "completed",
            "conclusion": "success",
            "run_attempt": 1,
        }
        assets = [{"name": name} for name in self.files]
        page_two = f"{_REPO}/releases/5/assets?per_page=100&page=2"
        self.pages: dict[str, tuple[Any, str | None]] = {
            f"{_REPO}/git/ref/tags/v1.2.3": ({"object": {"type": "tag", "sha": "t" * 40}}, None),
            f"{_REPO}/git/tags/{'t' * 40}": ({"object": {"type": "commit", "sha": _SHA}}, None),
            f"{_REPO}/releases/tags/v1.2.3": ({"id": 5, "tag_name": "v1.2.3", "draft": False}, None),
            f"{_REPO}/releases/5/assets?per_page=100": (assets[:4], page_two),
            page_two: (assets[4:], None),
            f"{_REPO}/actions/runs/77": (self.run, None),
        }
        self.unattested: set[str] = set()
        self.invocation: dict[str, str] = {}
        self.requests = 0

    def rest(self, url: str) -> tuple[Any, str | None]:
        self.requests += 1
        assert self.requests < 50, f"{url}: the listing is never left"
        if url not in self.pages:
            raise ValueError(f"{url}: HTTP Error 404")
        return self.pages[url]

    def download(self, url: str) -> bytes:
        prefix = "https://github.com/c5xlabs/winter/releases/download/v1.2.3/"
        assert url.startswith(prefix)
        return self.files[url.removeprefix(prefix)]

    def attested_runs(self, path: Path, tag: str, source_sha: str) -> list[str]:
        assert (tag, source_sha) == ("v1.2.3", _SHA) and path.read_bytes() == self.files[path.name]
        if path.name in self.unattested:
            raise ValueError("attestation verification failed: no matching attestation")
        return [self.invocation.get(path.name, f"{_RUN}/attempts/1")]


def _pins(launcher: Any, github: _GitHub) -> Any:
    digests = {target: hashlib.sha256(data).hexdigest() for target, data in github.archives.items()}
    return launcher.Pins("1.2.3", _SHA, _RUN, False, digests)


def test_complete_evidence_is_retained_without_running_the_launcher(launcher: Any, tmp_path: Path) -> None:
    github = _GitHub(launcher, tmp_path / "ran")
    pins = _pins(launcher, github)

    evidence = launcher.verify_evidence(pins, github)

    assert evidence[:2] == [f"run {_RUN}", f"commit {_SHA}"]
    assert evidence[2:] == [f"{pins.sha256[target]}  winter-{target}.tar.xz" for target in launcher.TARGETS]
    assert not (tmp_path / "ran").exists()


def test_a_run_published_on_a_later_attempt_is_held_to_that_attempts_provenance(launcher: Any, tmp_path: Path) -> None:
    github = _GitHub(launcher, tmp_path / "ran")
    pins = _pins(launcher, github)
    github.run["run_attempt"] = 2
    github.invocation.update(dict.fromkeys(github.files, f"{_RUN}/attempts/2"))

    assert launcher.verify_evidence(pins, github)[:2] == [f"run {_RUN}", f"commit {_SHA}"]
    github.invocation[_X86] = f"{_RUN}/attempts/1"
    with pytest.raises(launcher.ArchiveError, match="provenance names"):
        launcher.verify_evidence(pins, github)


_X86 = "winter-x86_64-unknown-linux-musl.tar.xz"


_Break = Callable[[_GitHub], object]


def _run_fact(key: str, value: Any) -> _Break:
    def breakage(github: _GitHub) -> None:
        github.run[key] = value

    return breakage


def _page(path: str, body: Any) -> _Break:
    def breakage(github: _GitHub) -> None:
        github.pages[f"{_REPO}/{path}"] = (body, None)

    return breakage


def _linked(path: str, body: Any, following: str) -> _Break:
    def breakage(github: _GitHub) -> None:
        github.pages[f"{_REPO}/{path}"] = (body, f"{_REPO}/{following}")

    return breakage


def _repeat_a_sum(github: _GitHub) -> None:
    github.files["sha256.sum"] += github.files[_X86 + ".sha256"]


def _file(name: str, data: bytes) -> _Break:
    def breakage(github: _GitHub) -> None:
        github.files[name] = data

    return breakage


def _unattested(name: str) -> _Break:
    return lambda github: github.unattested.add(name)


def _drop_last_page(github: _GitHub) -> None:
    del github.pages[f"{_REPO}/releases/5/assets?per_page=100&page=2"]


def _second_attempt(github: _GitHub) -> None:
    github.invocation[_X86] = f"{_RUN}/attempts/2"


@pytest.mark.parametrize(
    ("breakage", "reason"),
    [
        (_run_fact("path", ".github/workflows/ci.yml"), "run path"),
        (_run_fact("event", "workflow_dispatch"), "run event"),
        (_run_fact("head_branch", "v1.2.4"), "run head_branch"),
        (_run_fact("head_sha", "b" * 40), "run head_sha"),
        (_run_fact("conclusion", "failure"), "run conclusion"),
        (_run_fact("run_attempt", 0), "run run_attempt"),
        (_run_fact("run_attempt", "2"), "run run_attempt"),
        (_run_fact("run_attempt", True), "run run_attempt"),
        (_run_fact("repository", {"full_name": "someone/winter"}), "run repository.full_name"),
        (_page(f"git/tags/{'t' * 40}", {"object": {"type": "commit", "sha": "b" * 40}}), "pins name"),
        (_page("releases/tags/v1.2.3", {"id": 5, "tag_name": "v1.2.3", "draft": True}), "no published release"),
        (_page("releases/tags/v1.2.3", {"id": 5, "tag_name": "v1.2.4", "draft": False}), "no published release"),
        (_page("releases/tags/v1.2.3", {"tag_name": "v1.2.3", "draft": False}), "no id"),
        (
            _linked("releases/tags/v1.2.3", {"id": 5, "tag_name": "v1.2.3", "draft": False}, "releases?page=2"),
            "releases/tags/v1.2.3: malformed response",
        ),
        (
            _linked("releases/5/assets?per_page=100", [], "releases/5/assets?per_page=100"),
            "pagination loops",
        ),
        (_page("releases/5/assets?per_page=100", {"name": "sha256.sum"}), "malformed page"),
        (_page("releases/5/assets?per_page=100", [{}]), "no name"),
        (_page("releases/5/assets?per_page=100", [{"name": "sha256.sum"}]), "release is missing"),
        (_drop_last_page, "404"),
        (_page("actions/runs/77", {"id": 77}), "no repository.full_name"),
        (_unattested(_X86), "attestation verification failed"),
        (_unattested(_X86 + ".sha256"), "attestation verification failed"),
        (_unattested("sha256.sum"), "attestation verification failed"),
        (_second_attempt, "provenance names"),
        (_file(_X86 + ".sha256", f"{'0' * 64} *{_X86}\n".encode()), "says 0000"),
        (_file("sha256.sum", f"{'0' * 64} *{_X86}\n".encode()), "says 0000"),
        (_file("sha256.sum", b"not a checksum\n"), "malformed or repeated"),
        (_repeat_a_sum, "malformed or repeated"),
        (_file(_X86, b"other bytes"), "downloaded bytes are"),
    ],
)
def test_broken_evidence_stops_verification_before_any_launcher_runs(
    launcher: Any, tmp_path: Path, breakage: _Break, reason: str
) -> None:
    github = _GitHub(launcher, tmp_path / "ran")
    pins = _pins(launcher, github)
    breakage(github)

    with pytest.raises((launcher.ArchiveError, ValueError), match=reason):
        launcher.verify_evidence(pins, github)
    assert not (tmp_path / "ran").exists()


def test_the_command_line_reports_a_refusal_with_exit_1(
    launcher: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    release: Any = importlib.import_module("fleet_release")
    github = _GitHub(launcher, tmp_path / "ran")
    github.run["conclusion"] = "failure"
    pins = tmp_path / "launcher.toml"
    pins.write_text(_toml(_pins(launcher, github)))
    monkeypatch.setattr(launcher, "PublicGitHub", lambda: github)
    monkeypatch.setattr("sys.argv", ["fleet_release.py", "launcher-pins", str(pins)])

    assert release.main() == 1
    assert capsys.readouterr().err.startswith(f"launcher-pins all-targets {_RUN}: run conclusion")


def _toml(pins: Any) -> str:
    digests = "".join(f'"{target}" = "{digest}"\n' for target, digest in pins.sha256.items())
    return (
        f'schema = 2\npublisher = "c5xlabs/winter-fleet"\nlauncher = "{pins.launcher}"\nsource_sha = "{pins.source_sha}"\n'
        f'run = "{pins.run}"\noffline = false\n[sha256]\n{digests}'
    )


def test_the_committed_pins_parse(launcher: Any) -> None:
    pins = launcher.read_pins(repo_root() / _PINS)
    assert set(pins.sha256) == set(launcher.TARGETS)


def test_the_root_marker_stays_one_tracked_regular_file_with_no_staged_copy() -> None:
    """Removing or retyping the marker would silently turn every later tag back into an unmarked release."""
    listed = subprocess.run(
        ["git", "ls-files", "--stage", "--", _PINS, "packaging/fleet-cli"],
        cwd=repo_root(),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    assert len(listed) == 1 and listed[0].startswith("100644 ") and listed[0].endswith(f"\t{_PINS}")
    assert not (repo_root() / "packaging/fleet-cli").exists()


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        ("offline = false\n", "", "exactly the keys"),
        ("offline = false\n", "offline = false\nextra = 1\n", "exactly the keys"),
        ("offline = false", 'offline = "no"', "offline must be a boolean"),
        ("schema = 2", "schema = 1", "unknown schema"),
        ('publisher = "c5xlabs/winter-fleet"', 'publisher = "someone/else"', "unknown publisher"),
        ("schema = 2", "schema = true", "unknown schema"),
        ('launcher = "0.2.0"', 'launcher = "v0.2.0"', "malformed launcher"),
        ('source_sha = "730d', 'source_sha = "730D', "malformed source_sha"),
        ("c5xlabs/winter/actions", "someone/winter/actions", "malformed run"),
        ('"x86_64-apple-darwin" =', '"riscv64-unknown-linux-musl" =', "exactly"),
        ('"x86_64-apple-darwin" =', '"x86_64-apple-darwin" = "00"\n"extra" =', "exactly"),
        ('"90b33e77', '"90B33E77', "malformed sha256"),
        ("schema = 2", "schema =", "unreadable pins"),
    ],
)
def test_pins_outside_the_schema_are_refused(launcher: Any, tmp_path: Path, old: str, new: str, reason: str) -> None:
    text = (repo_root() / _PINS).read_text()
    assert old in text
    pins = tmp_path / "launcher.toml"
    pins.write_text(text.replace(old, new, 1))

    with pytest.raises(launcher.ArchiveError, match=reason):
        launcher.read_pins(pins)


def test_the_token_stays_on_the_api_host(launcher: Any) -> None:
    request = launcher.api_request(f"{_REPO}/releases", "secret")
    redirected = urllib.request.HTTPRedirectHandler().redirect_request(
        request, io.BytesIO(), 302, "Found", http.client.HTTPMessage(), "https://cdn.example/asset"
    )

    assert request.get_header("Authorization") == "Bearer secret"
    assert redirected is not None and not redirected.has_header("Authorization")
    with pytest.raises(ValueError, match="outside"):
        launcher.api_request("https://cdn.example/repos", "secret")


@contextmanager
def _served(respond: Any) -> Generator[str]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            respond(self)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/asset"
    finally:
        server.shutdown()
        server.server_close()


def _short(handler: BaseHTTPRequestHandler) -> None:
    handler.send_response(200)
    handler.send_header("Content-Length", "100")
    handler.end_headers()
    handler.wfile.write(b"half")


def _trickle(handler: BaseHTTPRequestHandler) -> None:
    handler.send_response(200)
    handler.send_header("Content-Length", "1000")
    handler.end_headers()
    try:
        for _ in range(100):
            handler.wfile.write(b".")
            handler.wfile.flush()
            time.sleep(0.1)
    except OSError:
        pass


def test_a_transfer_that_ends_early_or_outlasts_its_bound_fails(launcher: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    with _served(_short) as url, pytest.raises(ValueError, match="incomplete"):
        launcher.fetch(urllib.request.Request(url))
    monkeypatch.setattr(launcher, "TOTAL_SECONDS", 1)
    with _served(_trickle) as url, pytest.raises(ValueError, match="exceeded 1 s"):
        launcher.fetch(urllib.request.Request(url))


def test_an_oversized_body_fails(launcher: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launcher, "ARCHIVE_LIMIT", 3)
    with _served(_short) as url, pytest.raises(ValueError, match="exceeds 3 bytes"):
        launcher.fetch(urllib.request.Request(url))


def test_only_a_pinned_launcher_archive_is_extracted(launcher: Any, tmp_path: Path) -> None:
    github = _GitHub(launcher, tmp_path / "ran")
    target = "x86_64-unknown-linux-musl"
    pins = _pins(launcher, github)
    altered = launcher.Pins(pins.launcher, pins.source_sha, pins.run, False, {**pins.sha256, target: "0" * 64})

    with pytest.raises(launcher.ArchiveError, match="pinned 0000"):
        launcher.fetch_launcher(altered, target, tmp_path, github)
    assert not (tmp_path / "winter").exists()

    binary = launcher.fetch_launcher(pins, target, tmp_path, github)
    assert binary.read_bytes().startswith(b"#!/bin/sh") and binary.stat().st_mode & 0o100

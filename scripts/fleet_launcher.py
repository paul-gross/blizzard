"""Read the Winter launcher pins, check their published evidence and fetch a pinned launcher."""

import hashlib
import http.client
import io
import json
import os
import re
import signal
import subprocess
import tarfile
import tempfile
import tomllib
import urllib.request
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import FrameType
from typing import Any, Protocol, cast

from fleet_archive import ARCHIVE_LIMIT, TARGETS, ArchiveError

REPOSITORY = "c5xlabs/winter"
WORKFLOW = ".github/workflows/release.yml"
API = "https://api.github.com"
WEB = "https://github.com"
CONNECT_SECONDS = 10
TOTAL_SECONDS = 120
SUMS = "sha256.sum"
# The repository before its transfer, then after it: each signs the tags whose marker names it.
PUBLISHERS = ("paul-gross/blizzard", "c5xlabs/winter-fleet")
_KEYS = {"schema", "publisher", "launcher", "source_sha", "run", "offline", "sha256"}
_NUMBER = r"(?:0|[1-9][0-9]*)"
_VERSION = re.compile(rf"{_NUMBER}\.{_NUMBER}\.{_NUMBER}(?:-rc\.[1-9][0-9]*)?")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_RUN = re.compile(rf"{WEB}/{REPOSITORY}/actions/runs/([1-9][0-9]*)")
_SUM_LINE = re.compile(r"([0-9a-f]{64}) [ *]([^/\s]+)")
_NEXT = re.compile(r'<([^<>]+)>\s*;\s*rel="next"')


@dataclass(frozen=True)
class Pins:
    launcher: str
    source_sha: str
    run: str
    offline: bool
    sha256: dict[str, str]

    @property
    def tag(self) -> str:
        return f"v{self.launcher}"


def read_pins(path: Path) -> Pins:
    """Parse the pin file, refusing anything but exactly the schema-2 keys, a known publisher and the four targets."""

    def refuse(reason: str) -> ArchiveError:
        return ArchiveError(path.name, reason)

    try:
        table = tomllib.loads(path.read_bytes().decode())
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise refuse(f"unreadable pins: {error}") from error
    if set(table) != _KEYS:
        raise refuse(f"expected exactly the keys {sorted(_KEYS)}, found {sorted(table)}")
    if type(table["schema"]) is not int or table["schema"] != 2:
        raise refuse(f"unknown schema {table['schema']!r}")
    if table["publisher"] not in PUBLISHERS:
        raise refuse(f"unknown publisher {table['publisher']!r}")
    for key, pattern in (("launcher", _VERSION), ("source_sha", _COMMIT), ("run", _RUN)):
        if not isinstance(table[key], str) or not pattern.fullmatch(table[key]):
            raise refuse(f"malformed {key}: {table[key]!r}")
    if not isinstance(table["offline"], bool):
        raise refuse(f"offline must be a boolean, got {table['offline']!r}")
    digests = cast("dict[str, object]", table["sha256"])
    if not isinstance(table["sha256"], dict) or set(digests) != set(TARGETS):
        raise refuse(f"sha256 must name exactly {sorted(TARGETS)}")
    for target, digest in digests.items():
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise refuse(f"malformed sha256 for {target}")
    return Pins(
        table["launcher"],
        table["source_sha"],
        table["run"],
        table["offline"],
        {target: str(digest) for target, digest in digests.items()},
    )


def launcher_name(target: str) -> str:
    return f"winter-{target}.tar.xz"


def asset_url(pins: Pins, name: str) -> str:
    return f"{WEB}/{REPOSITORY}/releases/download/{pins.tag}/{name}"


class GitHub(Protocol):
    """The only way this module reaches GitHub."""

    def rest(self, url: str) -> tuple[Any, str | None]:
        """One JSON page and the next page's URL, or None after the last page."""
        ...

    def download(self, url: str) -> bytes:
        """A public asset's whole body."""
        ...

    def attested_runs(self, path: Path, tag: str, source_sha: str) -> list[str]:
        """Verify `path`'s build provenance and return the run invocation URIs its certificates name."""
        ...


@contextmanager
def _deadline(seconds: int, url: str) -> Generator[None]:
    """Bound one whole transfer; a socket timeout alone never ends a trickling response."""

    def expired(signum: int, frame: FrameType | None) -> None:
        raise TimeoutError(f"{url}: transfer exceeded {seconds} s")

    previous = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def fetch(request: urllib.request.Request) -> tuple[bytes, http.client.HTTPMessage]:
    """One bounded GET; a short or oversized body is a failure, never a partial result."""
    url = request.full_url
    try:
        with _deadline(TOTAL_SECONDS, url), urllib.request.urlopen(request, timeout=CONNECT_SECONDS) as response:
            body = response.read(ARCHIVE_LIMIT + 1)
            if len(body) > ARCHIVE_LIMIT:
                raise ValueError(f"{url}: response exceeds {ARCHIVE_LIMIT} bytes")
            # A sized read returns short, without raising, when the peer closes early.
            if response.length:
                raise ValueError(f"{url}: incomplete response, {response.length} bytes missing")
            return body, response.headers
    except http.client.HTTPException as error:
        raise ValueError(f"{url}: incomplete or malformed response: {error!r}") from error
    except OSError as error:
        raise ValueError(f"{url}: {error}") from error


def api_request(url: str, token: str | None) -> urllib.request.Request:
    if not url.startswith(API + "/"):
        raise ValueError(f"refusing a REST URL outside {API}: {url}")
    request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
    if token:
        # An unredirected header is never re-sent to the host a redirect names.
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    return request


class PublicGitHub:
    def rest(self, url: str) -> tuple[Any, str | None]:
        body, headers = fetch(api_request(url, os.environ.get("GITHUB_TOKEN")))
        following = _NEXT.search(headers.get("Link", ""))
        try:
            return json.loads(body), following.group(1) if following else None
        except ValueError as error:
            raise ValueError(f"{url}: malformed JSON: {error}") from error

    def download(self, url: str) -> bytes:
        return fetch(urllib.request.Request(url))[0]

    def attested_runs(self, path: Path, tag: str, source_sha: str) -> list[str]:
        result = subprocess.run(
            [
                "gh", "attestation", "verify", str(path),
                "--repo", REPOSITORY,
                "--signer-workflow", f"{REPOSITORY}/{WORKFLOW}",
                "--source-ref", f"refs/tags/{tag}",
                "--source-digest", source_sha,
                "--format", "json",
            ],
            capture_output=True,
            timeout=TOTAL_SECONDS,
        )  # fmt: skip
        if result.returncode:
            raise ValueError(f"attestation verification failed: {result.stderr.decode(errors='replace').strip()}")
        try:
            return [
                entry["verificationResult"]["signature"]["certificate"]["runInvocationURI"]
                for entry in json.loads(result.stdout)
            ]
        except (ValueError, KeyError, TypeError) as error:
            raise ValueError(f"malformed attestation result: {error!r}") from error


def _object(github: GitHub, path: str) -> object:
    body, following = github.rest(f"{API}/repos/{REPOSITORY}/{path}")
    if not isinstance(body, dict) or following:
        raise ValueError(f"{path}: malformed response")
    return cast("object", body)


def _field(body: object, *keys: str) -> Any:
    for key in keys:
        table = cast("dict[str, object]", body)
        if not isinstance(body, dict) or key not in table:
            raise ValueError(f"incomplete response: no {'.'.join(keys)}")
        body = table[key]
    return body


def _asset_names(github: GitHub, release: int) -> set[str]:
    url: str | None = f"{API}/repos/{REPOSITORY}/releases/{release}/assets?per_page=100"
    names: set[str] = set()
    seen: set[str] = set()
    while url:
        if url in seen:
            raise ValueError("release assets: pagination loops")
        seen.add(url)
        page, url = github.rest(url)
        if not isinstance(page, list):
            raise ValueError("release assets: malformed page")
        names.update(_field(asset, "name") for asset in cast("list[object]", page))
    return names


def _peel(github: GitHub, tag: str) -> str:
    target = _field(_object(github, f"git/ref/tags/{tag}"), "object")
    for _ in range(5):
        kind, sha = _field(target, "type"), _field(target, "sha")
        if kind == "commit":
            return sha
        if kind != "tag":
            break
        target = _field(_object(github, f"git/tags/{sha}"), "object")
    raise ValueError(f"tag {tag} does not peel to a commit")


def _check_release(github: GitHub, pins: Pins) -> set[str]:
    commit = _peel(github, pins.tag)
    if commit != pins.source_sha:
        raise ArchiveError(pins.tag, f"tag is at {commit}, pins name {pins.source_sha}")
    release = _object(github, f"releases/tags/{pins.tag}")
    if _field(release, "tag_name") != pins.tag or _field(release, "draft") is not False:
        raise ArchiveError(pins.tag, "no published release for the tag")
    return _asset_names(github, _field(release, "id"))


def _check_run(github: GitHub, pins: Pins) -> int:
    match = _RUN.fullmatch(pins.run)
    assert match is not None
    run = _object(github, f"actions/runs/{match.group(1)}")
    expected: tuple[tuple[tuple[str, ...], Any], ...] = (
        (("repository", "full_name"), REPOSITORY),
        (("path",), WORKFLOW),
        (("event",), "push"),
        (("head_branch",), pins.tag),
        (("head_sha",), pins.source_sha),
        (("status",), "completed"),
        (("conclusion",), "success"),
    )
    for keys, want in expected:
        got = _field(run, *keys)
        if got != want:
            raise ArchiveError(pins.run, f"run {'.'.join(keys)} is {got!r}, expected {want!r}")
    attempt = _field(run, "run_attempt")
    if type(attempt) is not int or attempt < 1:
        raise ArchiveError(pins.run, f"run run_attempt is {attempt!r}, not a run attempt")
    # A successful run ends on the attempt that pushed and published the release: every later attempt refuses and
    # fails. That attempt's `build` made the provenance.
    return attempt


def _sums(name: str, data: bytes) -> dict[str, str]:
    entries: dict[str, str] = {}
    for line in data.decode(errors="replace").splitlines():
        if not line:
            continue
        match = _SUM_LINE.fullmatch(line)
        if not match or match.group(2) in entries:
            raise ArchiveError(name, f"malformed or repeated checksum line {line!r}")
        entries[match.group(2)] = match.group(1)
    return entries


def verify_evidence(pins: Pins, github: GitHub) -> list[str]:
    """Check the pins against the published release over bytes only; return the evidence lines to retain."""
    listed = _check_release(github, pins)
    invocation = f"{pins.run}/attempts/{_check_run(github, pins)}"
    names = [name for target in TARGETS for name in (launcher_name(target), launcher_name(target) + ".sha256")]
    missing = sorted({SUMS, *names} - listed)
    if missing:
        raise ArchiveError(pins.tag, f"release is missing {missing}")
    sums_data = github.download(asset_url(pins, SUMS))
    combined = _sums(SUMS, sums_data)
    evidence = [f"run {pins.run}", f"commit {pins.source_sha}"]
    with tempfile.TemporaryDirectory(prefix="fleet-launcher-evidence-") as scratch:

        def attest(name: str, data: bytes) -> None:
            path = Path(scratch) / name
            path.write_bytes(data)
            try:
                runs = github.attested_runs(path, pins.tag, pins.source_sha)
            except ValueError as error:
                raise ArchiveError(name, str(error)) from error
            if invocation not in runs:
                raise ArchiveError(name, f"provenance names {runs}, not {invocation}")

        attest(SUMS, sums_data)
        for target in TARGETS:
            name = launcher_name(target)
            archive = github.download(asset_url(pins, name))
            sidecar = github.download(asset_url(pins, name + ".sha256"))
            digest = hashlib.sha256(archive).hexdigest()
            sources = {
                "pin": pins.sha256[target],
                SUMS: combined.get(name),
                f"{name}.sha256": _sums(f"{name}.sha256", sidecar).get(name),
            }
            for source, claimed in sources.items():
                if claimed != digest:
                    raise ArchiveError(name, f"{source} says {claimed}, downloaded bytes are {digest}")
            attest(name, archive)
            attest(name + ".sha256", sidecar)
            evidence.append(f"{digest}  {name}")
    return evidence


def verify_launcher(pins: Pins, target: str, data: bytes) -> None:
    """Refuse archive bytes that miss the pinned hash."""
    digest = hashlib.sha256(data).hexdigest()
    if digest != pins.sha256[target]:
        raise ArchiveError(launcher_name(target), f"downloaded bytes are {digest}, pinned {pins.sha256[target]}")


def download_launcher(pins: Pins, target: str, github: GitHub) -> bytes:
    """Download the pinned archive and verify it."""
    data = github.download(asset_url(pins, launcher_name(target)))
    verify_launcher(pins, target, data)
    return data


def read_launcher(data: bytes, target: str) -> bytes:
    """The one executable inside a verified archive."""
    name = launcher_name(target)
    member = f"winter-{target}/winter"
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as tar:
            info = tar.getmember(member)
            extracted = tar.extractfile(info) if info.isreg() else None
            if extracted is None:
                raise ArchiveError(name, f"{member} is not a regular file")
            return extracted.read()
    except (tarfile.TarError, KeyError, EOFError) as error:
        raise ArchiveError(name, f"no usable {member}: {error}") from error


def fetch_launcher(pins: Pins, target: str, dest: Path, github: GitHub) -> Path:
    """Download the pinned archive, check its hash, and only then extract the one executable into `dest`."""
    executable = read_launcher(download_launcher(pins, target, github), target)
    binary = dest / "winter"
    binary.write_bytes(executable)
    binary.chmod(0o755)
    return binary

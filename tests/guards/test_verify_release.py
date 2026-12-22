from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support.repo_files import repo_root

_SCRIPT = repo_root() / "scripts" / "verify-release.sh"
_TAG = "v0.2.0"
_VERSION = "0.2.0"
_REPO = "paul-gross/blizzard"

_GH = """\
#!/usr/bin/env bash
echo "gh $*" >> "$STUB_LOG"
case "$1 $2" in
  "--version "*) echo "gh version 2.102.0" ;;
  "attestation verify")
    [ -z "${STUB_NO_ATTESTATION:-}" ] || exit 1
    [ "$3" != "--help" ] || { [ -n "${STUB_OLD_GH:-}" ] || echo "--source-digest string --source-ref string"; exit 0; }
    [ -z "${STUB_FAIL_ATTEST:-}" ] || [[ "$*" != *"$STUB_FAIL_ATTEST"* ]] || exit 1
    # The attestations the stub holds: one signer, one source commit, one tag.
    while [ "$#" -gt 0 ]; do
      case "$1" in
        --owner) [ "$2" = "$STUB_ATTEST_OWNER" ] || exit 1 ;;
        --cert-identity) [ "$2" = "$STUB_ATTEST_IDENTITY" ] || exit 1 ;;
        --source-digest) [ "$2" = "$STUB_ATTEST_SOURCE" ] || exit 1 ;;
        --source-ref) [ "$2" = "$STUB_ATTEST_REF" ] || exit 1 ;;
      esac
      shift
    done ;;
  "api repos/"*)
    case "$2" in
      */compare/*)
        [ -z "${STUB_FAIL_COMPARE:-}" ] || exit 1
        echo "${STUB_COMPARE_STATUS:-ahead}" ;;
      */commits/*) [ -z "${STUB_FAIL_COMMIT:-}" ] || exit 1; cat "$STUB_DIR/commit.json" ;;
      */git/trees/*) [ -z "${STUB_FAIL_TREE:-}" ] || exit 1; cat "$STUB_DIR/tree.json" ;;
      */git/blobs/*) [ -z "${STUB_FAIL_BLOB:-}" ] || exit 1; cat "$STUB_DIR/blob.json" ;;
      */releases/tags/*) [ -f "$STUB_DIR/release.json" ] || exit 1; cat "$STUB_DIR/release.json" ;;
      *) exit 1 ;;
    esac ;;
  "release view") cat "$STUB_DIR/page.txt" ;;
  "release download")
    pattern=""; dir=""
    while [ "$#" -gt 0 ]; do
      case "$1" in --pattern) pattern="$2"; shift ;; --dir) dir="$2"; shift ;; esac
      shift
    done
    for f in "$STUB_DIR"/files/*; do
      [ -z "$pattern" ] || [ "$(basename "$f")" = "$pattern" ] || continue
      cp "$f" "$dir/"
    done ;;
esac
"""

_COSIGN = """\
#!/usr/bin/env bash
echo "cosign $*" >> "$STUB_LOG"
[ -z "${STUB_FAIL_COSIGN:-}" ] || exit 1
"""

_UV = """\
#!/usr/bin/env bash
echo "uv $*" >> "$STUB_LOG"
case "$1" in
  run) while [ "$1" != "python" ]; do shift; done; shift; exec "$STUB_PYTHON" "$@" ;;
  venv)
    for last; do :; done
    mkdir -p "$last/bin"
    printf '#!/usr/bin/env bash\\necho "%s, version %s"\\n' "$STUB_DIST" "$STUB_REPORTED_VERSION" > "$last/bin/$STUB_DIST"
    chmod +x "$last/bin/$STUB_DIST" ;;
  pip) [ -z "${STUB_FAIL_SYNC:-}" ] || exit 1 ;;
esac
"""

_CURL = """\
#!/usr/bin/env bash
echo "curl $*" >> "$STUB_LOG"
case "$*" in
  *ghcr.io/token*) echo '{"token": "t"}' ;;
  *" -I "*) printf 'HTTP/2 200\\r\\nDocker-Content-Digest: %s\\r\\n' "$STUB_TAG_DIGEST" ;;
  *manifests/sha256:*) cat "$STUB_DIR/index.json" ;;
  *) exit 1 ;;
esac
"""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


_SOURCE = "5" * 40
_ROOT_TREE = "7" * 40
_MARKER_BLOB = "9" * 40
_TARGETS = ("x86_64-unknown-linux-musl", "aarch64-unknown-linux-musl", "x86_64-apple-darwin", "aarch64-apple-darwin")
_CLIENTS = tuple(f"{role}-{target}.tar.xz" for target in _TARGETS for role in ("winter-hub", "winter-runner"))
_PIN = """\
schema = {schema}
{publisher}launcher = "0.9.0"
source_sha = "{sha}"
run = "https://github.com/c5xlabs/winter/actions/runs/1"
offline = true
[sha256]
"x86_64-unknown-linux-musl" = "{sha64}"
"""


class _Release:
    def __init__(self, root: Path, version: str = _VERSION, dist: str = "blizzard", publisher: str = _REPO) -> None:
        self.version = version
        self.dist = dist
        self.pep440 = version.replace("-rc.", "rc")
        self.dir = root / "stub"
        self.files = self.dir / "files"
        self.files.mkdir(parents=True)
        self.bin = root / "bin"
        self.bin.mkdir()
        self.log = root / "calls.log"
        self.log.touch()

        index = json.dumps(
            {
                "manifests": [
                    {"digest": "sha256:" + "a1" * 32, "platform": {"os": "linux", "architecture": "amd64"}},
                    {"digest": "sha256:" + "a2" * 32, "platform": {"os": "linux", "architecture": "arm64"}},
                    {"digest": "sha256:" + "ee" * 32, "platform": {"os": "unknown", "architecture": "unknown"}},
                ]
            }
        ).encode()
        (self.dir / "index.json").write_bytes(index)
        self.digest = "sha256:" + _sha(index)

        wheel = f"{dist.replace('-', '_')}-{self.pep440}-py3-none-any.whl"
        (self.files / wheel).write_bytes(b"wheel")
        address = f"https://github.com/{publisher}/releases/download/v{version}/{wheel}"
        project = f"{dist} @ {address} --hash=sha256:{_sha(b'wheel')}\n"
        (self.files / f"{dist}-{version}-requirements.txt").write_text("dep==1 --hash=sha256:00\n" + project)
        (self.files / f"{dist}-{version}-requirements-pg.txt").write_text("dep==1 --hash=sha256:00\n" + project)
        (self.files / f"{dist}-{version}.spdx.json").write_text("{}")
        (self.files / f"blizzard-hub-{version}-linux-amd64.spdx.json").write_text("{}")
        (self.files / f"blizzard-hub-{version}-linux-arm64.spdx.json").write_text("{}")
        (self.files / f"blizzard-hub-{version}-image.txt").write_text(f"ghcr.io/{publisher}-hub@{self.digest}\n")
        (self.files / "compat-breaks.json").write_text("{}")
        (self.dir / "commit.json").write_text(json.dumps({"sha": _SOURCE, "commit": {"tree": {"sha": _ROOT_TREE}}}))
        self.tree(marker=None)
        self.sum()

        for name, body in {"gh": _GH, "cosign": _COSIGN, "uv": _UV, "curl": _CURL}.items():
            stub = self.bin / name
            stub.write_text(body)
            stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
        self.env = {
            **os.environ,
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "STUB_LOG": str(self.log),
            "STUB_DIR": str(self.dir),
            "STUB_PYTHON": sys.executable,
            "STUB_TAG_DIGEST": self.digest,
            "STUB_REPORTED_VERSION": self.pep440,
            "STUB_DIST": dist,
            "STUB_ATTEST_OWNER": publisher.split("/")[0],
            "STUB_ATTEST_IDENTITY": f"https://github.com/{publisher}/.github/workflows/release.yml@refs/tags/v{version}",
            "STUB_ATTEST_SOURCE": _SOURCE,
            "STUB_ATTEST_REF": f"refs/tags/v{version}",
        }

    def tree(self, marker: dict[str, object] | None, *, truncated: object = False) -> None:
        entries: list[dict[str, object]] = [
            {"path": "README.md", "mode": "100644", "type": "blob", "sha": "1" * 40},
            {"path": "scripts", "mode": "040000", "type": "tree", "sha": "2" * 40},
        ]
        if marker is not None:
            entries.append(
                {"path": "fleet-cli-release.toml", "mode": "100644", "type": "blob", "sha": _MARKER_BLOB, **marker}
            )
        (self.dir / "tree.json").write_text(json.dumps({"sha": _ROOT_TREE, "tree": entries, "truncated": truncated}))

    def mark(
        self,
        schema: object = 1,
        *,
        publisher: str | None = None,
        clients: bool = True,
        entry: dict[str, object] | None = None,
    ) -> None:
        """Make the tagged tree carry the pin file and, unless told otherwise, every client file."""
        self.tree(marker=entry or {})
        named = f'publisher = "{publisher}"\n' if publisher else ""
        pin = _PIN.format(schema=schema, publisher=named, sha="3" * 40, sha64="4" * 64).encode()
        (self.dir / "blob.json").write_text(
            json.dumps({"sha": _MARKER_BLOB, "encoding": "base64", "content": base64.encodebytes(pin).decode()})
        )
        if clients:
            for name in _CLIENTS:
                body = f"archive {name}".encode()
                (self.files / name).write_bytes(body)
                (self.files / f"{name}.sha256").write_text(f"{_sha(body)}  {name}\n")
        self.sum()

    def sum(self) -> None:
        (self.files / "SHA256SUMS").unlink(missing_ok=True)
        lines = [f"{_sha(p.read_bytes())}  {p.name}" for p in sorted(self.files.iterdir())]
        (self.files / "SHA256SUMS").write_text("\n".join(lines) + "\n")
        self.list_page()

    def list_page(self) -> None:
        (self.dir / "page.txt").write_text("".join(f"{p.name}\n" for p in sorted(self.files.iterdir())))

    def run(
        self, *args: str, script: Path = _SCRIPT, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(script), *args], capture_output=True, text=True, env={**self.env, **(env or {})}, cwd=self.dir
        )

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines()


@pytest.fixture
def release(tmp_path: Path) -> _Release:
    return _Release(tmp_path)


@pytest.mark.parametrize("tag", [_TAG, "v0.2.0-rc.2", "v0.2.0-rc.3", "v1.0.0"])
def test_a_verifiable_release_passes_every_check(release: _Release, tag: str) -> None:
    release = _Release(release.dir.parent / tag, tag[1:]) if tag != _TAG else release
    result = release.run(tag)
    assert result.returncode == 0, result.stderr
    assert [line for line in result.stdout.splitlines() if line.startswith("==")] == [
        "== 0. tagged tree",
        "== 1. image",
        "== 2. image attestations",
        "== 3. attached files",
        "== 4. install",
    ]


def test_every_signature_and_attestation_uses_the_release_identity(release: _Release) -> None:
    assert release.run(_TAG).returncode == 0
    calls = [
        c for c in release.calls() if c.startswith(("cosign verify", "gh attestation verify")) and "--help" not in c
    ]
    assert len(calls) == 1 + 1 + 2 + 9 + 1, "image signature, image provenance, two SBOMs, each file, the wheel SBOM"
    for call in calls:
        assert "https://token.actions.githubusercontent.com" in call
        assert r"^https://github\.com/paul-gross/blizzard/\.github/workflows/release\.yml@refs/tags/v" in call


def test_the_sboms_are_verified_against_the_platform_digests_not_the_list(release: _Release) -> None:
    assert release.run(_TAG).returncode == 0
    sboms = [c for c in release.calls() if "--predicate-type https://spdx.dev/Document/v2.3" in c and "oci://" in c]
    assert [c.split("@")[1].split()[0] for c in sboms] == ["sha256:" + "a1" * 32, "sha256:" + "a2" * 32]


@pytest.mark.parametrize("args", [[], ["v0.2.0", "extra"]])
def test_the_wrong_argument_count_is_a_usage_error(release: _Release, args: list[str]) -> None:
    result = release.run(*args)
    assert result.returncode == 2
    assert "usage:" in result.stderr


@pytest.mark.parametrize("tag", ["0.2.0", "v0.2", "v0.2.0-beta.1", "v0.2.0-rc", "v0.2.0-rc.1.2", "v0.2.0rc2", "latest"])
def test_a_malformed_tag_is_a_usage_error(release: _Release, tag: str) -> None:
    result = release.run(tag)
    assert result.returncode == 2
    assert release.calls() == []


@pytest.mark.parametrize("tag", ["v0.1.0-rc.1", "v0.1.9", "v0.2.0-rc.1"])
def test_a_tag_below_the_floor_is_refused_by_name_before_any_tool_runs(release: _Release, tag: str) -> None:
    result = release.run(tag)
    assert result.returncode == 1
    assert "v0.2.0-rc.2" in result.stderr
    assert release.calls() == []


def test_a_release_cut_before_the_report_passes_without_it_whatever_its_version(release: _Release) -> None:
    (release.files / "compat-breaks.json").unlink()
    release.sum()
    result = release.run(_TAG, env={"STUB_COMPARE_STATUS": "behind"})
    assert result.returncode == 0, result.stderr
    assert f"compare/c46927dcb5850580e02668da6d16d09aabd74f9d...{_TAG}" in "\n".join(release.calls())


def test_a_missing_file_fails_naming_the_attached_files_check(release: _Release) -> None:
    (release.files / f"blizzard-{_VERSION}.spdx.json").unlink()
    release.sum()
    result = release.run(_TAG)
    assert result.returncode == 1
    assert "[attached files]" in result.stderr
    assert f"blizzard-{_VERSION}.spdx.json" in result.stderr


def test_an_extra_file_fails_naming_the_attached_files_check(release: _Release) -> None:
    (release.files / "notes.txt").write_text("x")
    release.sum()
    result = release.run(_TAG)
    assert result.returncode == 1
    assert "[attached files]" in result.stderr
    assert "notes.txt" in result.stderr


@pytest.mark.parametrize("status", ["behind", "diverged"])
def test_compat_breaks_is_an_extra_file_off_the_line_of_the_commit_that_added_it(
    release: _Release, status: str
) -> None:
    result = release.run(_TAG, env={"STUB_COMPARE_STATUS": status})
    assert result.returncode == 1
    assert "compat-breaks.json" in result.stderr


@pytest.mark.parametrize("status", ["ahead", "identical"])
def test_compat_breaks_is_required_from_the_commit_that_added_it(release: _Release, status: str) -> None:
    (release.files / "compat-breaks.json").unlink()
    release.sum()
    missing = release.run(_TAG, env={"STUB_COMPARE_STATUS": status})
    assert missing.returncode == 1
    assert "[attached files]" in missing.stderr
    assert "compat-breaks.json" in missing.stderr


def test_a_failed_comparison_fails_naming_the_attached_files_check(release: _Release) -> None:
    result = release.run(_TAG, env={"STUB_FAIL_COMPARE": "1"})
    assert result.returncode == 1
    assert "[attached files]" in result.stderr


def test_a_checksum_mismatch_fails_naming_the_attached_files_check(release: _Release) -> None:
    (release.files / f"blizzard-{_VERSION}.spdx.json").write_text('{"tampered": true}')
    release.list_page()
    result = release.run(_TAG)
    assert result.returncode == 1
    assert "[attached files]" in result.stderr
    assert "SHA256SUMS" in result.stderr


def test_a_requirements_file_naming_another_wheel_hash_fails(release: _Release) -> None:
    path = release.files / f"blizzard-{_VERSION}-requirements-pg.txt"
    path.write_text(path.read_text().replace(_sha(b"wheel"), "0" * 64))
    release.sum()
    result = release.run(_TAG)
    assert result.returncode == 1
    assert "[attached files]" in result.stderr
    assert f"blizzard-{_VERSION}-requirements-pg.txt" in result.stderr


@pytest.mark.parametrize(
    ("env", "check"),
    [
        ({"STUB_FAIL_COSIGN": "1"}, "[image]"),
        ({"STUB_TAG_DIGEST": "sha256:" + "00" * 32}, "[image]"),
        ({"STUB_FAIL_ATTEST": "oci://"}, "[image attestations]"),
        ({"STUB_FAIL_ATTEST": "SHA256SUMS"}, "[attached files]"),
        ({"STUB_FAIL_SYNC": "1"}, "[install]"),
        ({"STUB_REPORTED_VERSION": "9.9.9"}, "[install]"),
    ],
)
def test_a_failing_tool_exits_non_zero_naming_its_check(release: _Release, env: dict[str, str], check: str) -> None:
    result = release.run(_TAG, env=env)
    assert result.returncode == 1
    assert f"FAIL {check}" in result.stderr


def test_a_failed_check_stops_the_run_before_the_next_one(release: _Release) -> None:
    result = release.run(_TAG, env={"STUB_FAIL_COSIGN": "1"})
    assert result.returncode == 1
    assert not any(c.startswith("gh attestation verify") for c in release.calls() if "--help" not in c)
    assert "== 2." not in result.stdout


@pytest.mark.parametrize("missing", ["cosign", "uv", "gh"])
def test_a_missing_tool_is_named_before_any_check_runs(release: _Release, missing: str) -> None:
    (release.bin / missing).unlink()
    tools = release.dir.parent / "coreutils"
    tools.mkdir()
    for name in (
        "bash",
        "env",
        "mktemp",
        "rm",
        "head",
        "tail",
        "awk",
        "tr",
        "cut",
        "sort",
        "comm",
        "dirname",
        "basename",
    ):
        found = subprocess.run(["bash", "-c", f"command -v {name}"], capture_output=True, text=True).stdout.strip()
        if found:
            (tools / name).symlink_to(found)
    result = release.run(_TAG, env={"PATH": f"{release.bin}{os.pathsep}{tools}"})
    assert result.returncode == 1
    assert f"'{missing}' is not on PATH" in result.stderr
    assert "== 1." not in result.stdout


def test_a_gh_without_attestation_is_named_before_any_check_runs(release: _Release) -> None:
    result = release.run(_TAG, env={"STUB_NO_ATTESTATION": "1"})
    assert result.returncode == 1
    assert "no 'attestation' command" in result.stderr
    assert "== 1." not in result.stdout


def test_a_gh_too_old_for_client_checks_fails_a_marked_tree_as_tools_before_any_check(release: _Release) -> None:
    release.mark()
    result = release.run(_TAG, env={"STUB_OLD_GH": "1"})
    assert result.returncode == 1
    assert "FAIL [tools]" in result.stderr and "gh 2.68 or later" in result.stderr
    assert "== 1." not in result.stdout


def test_a_gh_too_old_for_client_checks_still_verifies_an_unmarked_tree(release: _Release) -> None:
    result = release.run(_TAG, env={"STUB_OLD_GH": "1"})
    assert result.returncode == 0, result.stderr


def _attest_calls(release: _Release) -> list[str]:
    return [c for c in release.calls() if c.startswith("gh attestation verify") and "--help" not in c]


@pytest.mark.parametrize("tag", [_TAG, "v0.2.1"])
def test_an_unmarked_tree_passes_with_the_original_set_and_reads_no_marker(release: _Release, tag: str) -> None:
    release = _Release(release.dir.parent / tag, tag[1:]) if tag != _TAG else release
    result = release.run(tag)
    assert result.returncode == 0, result.stderr
    calls = "\n".join(release.calls())
    assert f"gh api repos/c5xlabs/winter-fleet/commits/{tag}" in calls
    assert f"gh api repos/c5xlabs/winter-fleet/git/trees/{_ROOT_TREE}" in calls
    assert "git/blobs" not in calls
    assert not any(".tar.xz" in c for c in _attest_calls(release))


@pytest.mark.parametrize("tag", [_TAG, "v0.6.0-rc.1"])
def test_a_marked_candidate_or_stable_requires_and_verifies_every_client_pair(release: _Release, tag: str) -> None:
    release = _Release(release.dir.parent / tag, tag[1:]) if tag != _TAG else release
    release.mark()
    result = release.run(tag)
    assert result.returncode == 0, result.stderr
    exact = [c for c in _attest_calls(release) if "--cert-identity " in c]
    assert sorted(c.split()[3].rsplit("/", 1)[1] for c in exact) == sorted(
        [*_CLIENTS, *(f"{n}.sha256" for n in _CLIENTS)]
    )
    for call in exact:
        assert f"--cert-identity https://github.com/{_REPO}/.github/workflows/release.yml@refs/tags/{tag}" in call
        assert f"--source-digest {_SOURCE}" in call
        assert f"--source-ref refs/tags/{tag}" in call


def test_a_marked_tree_without_any_client_never_falls_back_to_the_original_set(release: _Release) -> None:
    release.mark(clients=False)
    result = release.run(_TAG)
    assert result.returncode == 1
    assert "[attached files]" in result.stderr
    assert "is missing" in result.stderr and _CLIENTS[0] in result.stderr


@pytest.mark.parametrize("missing", [_CLIENTS[0], f"{_CLIENTS[-1]}.sha256"])
def test_a_marked_tree_missing_one_client_file_fails(release: _Release, missing: str) -> None:
    release.mark()
    (release.files / missing).unlink()
    release.sum()
    result = release.run(_TAG)
    assert result.returncode == 1
    assert "[attached files]" in result.stderr
    assert missing in result.stderr


def test_client_files_on_an_unmarked_tree_are_unexpected(release: _Release) -> None:
    release.mark()
    release.tree(marker=None)
    result = release.run(_TAG)
    assert result.returncode == 1
    assert "outside the inventory" in result.stderr
    assert _CLIENTS[0] in result.stderr


@pytest.mark.parametrize(
    ("env", "reason"),
    [
        ({"STUB_FAIL_COMMIT": "1"}, "cannot be resolved"),
        ({"STUB_FAIL_TREE": "1"}, "cannot be read"),
        ({"STUB_FAIL_BLOB": "1"}, "blob"),
    ],
)
def test_a_failed_lookup_fails_naming_the_tagged_tree_check(
    release: _Release, env: dict[str, str], reason: str
) -> None:
    release.mark()
    result = release.run(_TAG, env=env)
    assert result.returncode == 1
    assert "FAIL [tagged tree]" in result.stderr
    assert reason in result.stderr
    assert "== 1." not in result.stdout


@pytest.mark.parametrize("commit", [{}, {"sha": "short", "commit": {"tree": {"sha": _ROOT_TREE}}}, {"sha": _SOURCE}])
def test_a_malformed_commit_fails_naming_the_tagged_tree_check(release: _Release, commit: dict[str, object]) -> None:
    (release.dir / "commit.json").write_text(json.dumps(commit))
    result = release.run(_TAG)
    assert result.returncode == 1
    assert "FAIL [tagged tree]" in result.stderr


@pytest.mark.parametrize("truncated", [True, None, "false"])
def test_a_truncated_or_incomplete_tree_fails_rather_than_reading_as_unmarked(
    release: _Release, truncated: object
) -> None:
    release.tree(marker=None, truncated=truncated)
    result = release.run(_TAG)
    assert result.returncode == 1
    assert "FAIL [tagged tree]" in result.stderr
    assert "truncated" in result.stderr


@pytest.mark.parametrize(
    "entry",
    [{"type": "tree", "mode": "040000"}, {"mode": "100755"}, {"mode": "120000"}, {"type": "commit", "mode": "160000"}],
)
def test_a_marker_of_the_wrong_type_or_mode_fails(release: _Release, entry: dict[str, object]) -> None:
    release.mark(entry=entry)
    result = release.run(_TAG)
    assert result.returncode == 1
    assert "FAIL [tagged tree]" in result.stderr
    assert "fleet-cli-release.toml" in result.stderr


def test_a_release_naming_its_publisher_is_held_to_the_winter_fleet_names(tmp_path: Path) -> None:
    release = _Release(tmp_path, dist="winter-fleet")
    release.mark(schema=2, publisher=_REPO)
    result = release.run(_TAG)
    assert result.returncode == 0, result.stderr


def test_a_release_naming_its_publisher_is_refused_the_former_names(release: _Release) -> None:
    release.mark(schema=2, publisher=_REPO)
    result = release.run(_TAG)
    assert result.returncode == 1
    assert f"winter_fleet-{_VERSION}-py3-none-any.whl" in result.stderr


def test_a_release_cut_after_the_transfer_is_held_to_its_new_publisher_throughout(tmp_path: Path) -> None:
    moved = "c5xlabs/winter-fleet"
    release = _Release(tmp_path, "0.8.0", "winter-fleet", moved)
    release.mark(schema=2, publisher=moved)
    result = release.run("v0.8.0", env={"RELEASE_LOOKUP_REPO": moved})
    assert result.returncode == 0, result.stderr
    assert not any(_REPO in call for call in release.calls())
    assert any(f"repository:{moved}-hub:pull" in call for call in release.calls())


@pytest.mark.parametrize("publisher", [_REPO, "c5xlabs/winter-fleet"])
def test_an_image_of_the_other_publisher_fails(tmp_path: Path, publisher: str) -> None:
    release = _Release(tmp_path, "0.8.0", "winter-fleet", publisher)
    release.mark(schema=2, publisher="c5xlabs/winter-fleet" if publisher == _REPO else _REPO)
    result = release.run("v0.8.0")
    assert result.returncode == 1
    assert "FAIL [image]" in result.stderr


@pytest.mark.parametrize("publisher", [None, "someone/else"])
def test_an_unknown_publisher_fails_before_any_signature(release: _Release, publisher: str | None) -> None:
    release.mark(schema=2, publisher=publisher)
    result = release.run(_TAG)
    assert result.returncode == 1
    assert "FAIL [tagged tree]" in result.stderr and "publisher" in result.stderr
    assert not any(c.startswith(("cosign", "gh attestation verify oci")) for c in release.calls())


@pytest.mark.parametrize("schema", [3, 0, '"1"'])
def test_an_unknown_marker_schema_fails_before_choosing_a_publisher(release: _Release, schema: object) -> None:
    release.mark(schema=schema)
    result = release.run(_TAG)
    assert result.returncode == 1
    assert "FAIL [tagged tree]" in result.stderr
    assert not any(c.startswith(("cosign", "gh attestation verify oci")) for c in release.calls())


def test_a_sum_missing_one_file_fails_even_when_the_rest_check(release: _Release) -> None:
    release.mark()
    sums = release.files / "SHA256SUMS"
    sums.write_text("".join(line + "\n" for line in sums.read_text().splitlines() if _CLIENTS[3] not in line))
    result = release.run(_TAG)
    assert result.returncode == 1
    assert "[attached files]" in result.stderr
    assert "exactly once" in result.stderr and _CLIENTS[3] in result.stderr


def test_a_sum_listing_a_file_twice_fails(release: _Release) -> None:
    sums = release.files / "SHA256SUMS"
    sums.write_text(sums.read_text() + sums.read_text().splitlines()[0] + "\n")
    result = release.run(_TAG)
    assert result.returncode == 1
    assert "repeated" in result.stderr


@pytest.mark.parametrize(
    "sidecar",
    [
        "{digest} {name}\n",
        "{digest}  {name}",
        "{upper}  {name}\n",
        "{zero}  {name}\n",
        "{digest}  {other}\n",
    ],
    ids=["one-space", "no-newline", "uppercase", "wrong-digest", "wrong-name"],
)
def test_a_bad_sidecar_fails_even_when_summed(release: _Release, sidecar: str) -> None:
    release.mark()
    name = _CLIENTS[0]
    digest = _sha((release.files / name).read_bytes())
    body = sidecar.format(digest=digest, upper=digest.upper(), zero="0" * 64, name=name, other=_CLIENTS[1])
    (release.files / f"{name}.sha256").write_text(body)
    release.sum()
    result = release.run(_TAG)
    assert result.returncode == 1
    assert "[attached files]" in result.stderr
    assert f"{name}.sha256" in result.stderr


@pytest.mark.parametrize(
    "env",
    [
        {"STUB_ATTEST_IDENTITY": f"https://github.com/{_REPO}/.github/workflows/release.yml@refs/tags/v0.1.9"},
        {"STUB_ATTEST_IDENTITY": f"https://github.com/{_REPO}/.github/workflows/push.yml@refs/tags/{_TAG}"},
        {"STUB_ATTEST_SOURCE": "6" * 40},
        {"STUB_ATTEST_REF": "refs/tags/v0.1.9"},
    ],
    ids=["other-tag", "other-workflow", "other-commit", "other-ref"],
)
def test_a_valid_client_attestation_for_the_wrong_tag_workflow_or_commit_fails(
    release: _Release, env: dict[str, str]
) -> None:
    release.mark()
    result = release.run(_TAG, env=env)
    assert result.returncode == 1
    assert "FAIL [attached files]" in result.stderr
    assert _CLIENTS[0] in result.stderr
    assert len([c for c in _attest_calls(release) if "--cert-identity " in c]) == 1, "never retried as another signer"


@pytest.mark.parametrize("marked", [False, True], ids=["unmarked", "schema-1"])
def test_a_transferred_lookup_keeps_the_original_publisher(release: _Release, marked: bool) -> None:
    if marked:
        release.mark()
    moved = "c5xlabs/winter-fleet"
    result = release.run(_TAG, env={"RELEASE_LOOKUP_REPO": moved})
    assert result.returncode == 0, result.stderr
    calls = release.calls()
    reads = [c for c in calls if c.startswith(("gh api", "gh release"))]
    assert reads and all(f"repos/{moved}/" in c or f"--repo {moved}" in c for c in reads)
    for call in _attest_calls(release):
        assert f"--owner {_REPO.split('/')[0]} " in call and moved not in call
    assert all(moved not in c for c in calls if c.startswith("cosign"))
    assert any("repository:paul-gross/blizzard-hub:pull" in c for c in calls)


def test_a_transferred_lookup_still_requires_the_original_embedded_wheel_url(release: _Release) -> None:
    for name in (f"blizzard-{_VERSION}-requirements.txt", f"blizzard-{_VERSION}-requirements-pg.txt"):
        path = release.files / name
        path.write_text(path.read_text().replace(_REPO, "c5xlabs/winter-fleet"))
    release.sum()
    result = release.run(_TAG, env={"RELEASE_LOOKUP_REPO": "c5xlabs/winter-fleet"})
    assert result.returncode == 1
    assert "project line" in result.stderr


@pytest.mark.parametrize("marked", [False, True], ids=["unmarked", "schema-1"])
def test_a_publisher_attestation_under_the_lookup_repository_fails(release: _Release, marked: bool) -> None:
    if marked:
        release.mark()
    result = release.run(_TAG, env={"RELEASE_LOOKUP_REPO": "c5xlabs/winter-fleet", "STUB_ATTEST_OWNER": "c5xlabs"})
    assert result.returncode == 1
    assert "FAIL [image attestations]" in result.stderr


_NOTES = "## Added\n\n- Native `winter hub` and `winter runner` downloads ✓\n"


def _publish_notes(release: _Release, body: object) -> None:
    (release.dir / "release.json").write_text(json.dumps({"tag_name": _TAG, "body": body}))


def test_published_notes_matching_the_candidate_digest_pass_as_a_fifth_check(release: _Release) -> None:
    _publish_notes(release, _NOTES)
    result = release.run(_TAG, env={"RELEASE_NOTES_SHA256": _sha(_NOTES.encode())})
    assert result.returncode == 0, result.stderr
    assert "== 5. notes" in result.stdout and "install, notes)" in result.stdout


def test_without_a_digest_the_notes_are_never_read(release: _Release) -> None:
    assert release.run(_TAG).returncode == 0
    assert not [c for c in release.calls() if "/releases/tags/" in c]


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (_NOTES + "edited\n", "not the candidate's verified"),
        (_NOTES.replace("\n", "\r\n"), "not the candidate's verified"),
        ("", "carries no notes"),
        (None, "carries no notes"),
    ],
)
def test_changed_or_missing_public_notes_fail_the_notes_check(release: _Release, body: object, reason: str) -> None:
    _publish_notes(release, body)
    result = release.run(_TAG, env={"RELEASE_NOTES_SHA256": _sha(_NOTES.encode())})
    assert result.returncode == 1
    assert "FAIL [notes]" in result.stderr and reason in result.stderr


def test_an_unreadable_release_page_fails_the_notes_check(release: _Release) -> None:
    result = release.run(_TAG, env={"RELEASE_NOTES_SHA256": _sha(_NOTES.encode())})
    assert result.returncode == 1 and "FAIL [notes]" in result.stderr


def test_a_malformed_notes_digest_is_a_usage_error_before_any_tool_runs(release: _Release) -> None:
    result = release.run(_TAG, env={"RELEASE_NOTES_SHA256": "ABC"})
    assert result.returncode == 2 and not release.calls()

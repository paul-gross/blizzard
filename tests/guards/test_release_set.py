"""`scripts/release_set.py` — one release's files, install records and rollback image, each held to its publisher."""

from __future__ import annotations

import hashlib
import importlib
import json
import shutil
import subprocess
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.support.repo_files import repo_root

_OLD, _NEW = "paul-gross/blizzard", "c5xlabs/winter-fleet"
_VERSION = "0.8.0-rc.1"
_DIGEST = "sha256:" + "a" * 64


@pytest.fixture(scope="module")
def release_set() -> Any:
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(repo_root() / "scripts"))  # pyright: ignore[reportUnknownMemberType] -- pytest's untyped path parameter
        yield importlib.import_module("release_set")


def _sum(directory: Path) -> None:
    (directory / "SHA256SUMS").unlink(missing_ok=True)
    lines = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in sorted(directory.iterdir())]
    (directory / "SHA256SUMS").write_text("".join(lines))


def _build(root: Path, publisher: str, version: str = _VERSION, built_as: str | None = None) -> Path:
    archive: Any = importlib.import_module("fleet_archive")
    out, work, pep440 = root / "set", root / "work", version.replace("-rc.", "rc")
    out.mkdir()
    (work / "bin").mkdir(parents=True)
    for role in archive.ROLES:
        (work / "bin" / role).write_bytes(f"\x7fELF version{role}{built_as or version}{{".encode())
        (work / "bin" / role).chmod(0o755)
    (work / "THIRD-PARTY-NOTICES.md").write_text("notices")
    (root / "LICENSE").write_text("license")
    for target in archive.TARGETS:
        packed = root / target
        packed.mkdir()
        archive.pack(target, work, packed, root / "LICENSE")
        shutil.copytree(packed, out, dirs_exist_ok=True)
    wheel = out / f"winter_fleet-{pep440}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as stream:
        metadata = f"Name: winter-fleet\nVersion: {(built_as or version).replace('-rc.', 'rc')}\n"
        stream.writestr(f"winter_fleet-{pep440}.dist-info/METADATA", metadata)
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    address = f"https://github.com/{publisher}/releases/download/v{version}/{wheel.name}"
    for extra in ("", "-pg"):
        (out / f"winter-fleet-{version}-requirements{extra}.txt").write_text(
            f"dep==1\nwinter-fleet @ {address} --hash=sha256:{digest}\n"
        )
    for arch in ("amd64", "arm64"):
        (out / f"blizzard-hub-{version}-linux-{arch}.spdx.json").write_text("{}")
    (out / f"winter-fleet-{version}.spdx.json").write_text("{}")
    (out / "compat-breaks.json").write_text("[]")
    (out / f"blizzard-hub-{version}-image.txt").write_text(f"ghcr.io/{publisher}-hub@{_DIGEST}\n")
    _sum(out)
    return out


@pytest.mark.parametrize("publisher", [_OLD, _NEW])
@pytest.mark.parametrize("version", [_VERSION, "0.8.0"])
def test_a_complete_set_passes_for_its_own_publisher_only(
    release_set: Any, tmp_path: Path, publisher: str, version: str
) -> None:
    out = _build(tmp_path, publisher, version)
    release_set.staged(version, out, publisher)
    with pytest.raises(ValueError, match="does not name one digest"):
        release_set.staged(version, out, _OLD if publisher == _NEW else _NEW)


def _missing(out: Path) -> None:
    (out / "winter-hub-x86_64-apple-darwin.tar.xz").unlink()
    _sum(out)


def _unexpected(out: Path) -> None:
    (out / "notes.txt").write_text("x")
    _sum(out)


def _duplicate(out: Path) -> None:
    sums = (out / "SHA256SUMS").read_text()
    (out / "SHA256SUMS").write_text(sums + sums.splitlines()[0] + "\n")


def _other_wheel_address(out: Path) -> None:
    path = out / f"winter-fleet-{_VERSION}-requirements-pg.txt"
    path.write_text(path.read_text().replace(_NEW, _OLD))
    _sum(out)


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        (_missing, "is missing"),
        (_unexpected, "holds extra"),
        (_duplicate, "twice"),
        (_other_wheel_address, "does not end with"),
    ],
)
def test_a_damaged_set_is_refused(
    release_set: Any, tmp_path: Path, damage: Callable[[Path], None], reason: str
) -> None:
    out = _build(tmp_path, _NEW)
    damage(out)
    with pytest.raises(ValueError, match=reason):
        release_set.staged(_VERSION, out, _NEW)


@pytest.mark.parametrize(("version", "built_as"), [("0.8.0", "0.8.0-rc.1"), (_VERSION, "0.7.0")])
def test_a_client_or_wheel_of_another_version_is_refused(
    release_set: Any, tmp_path: Path, version: str, built_as: str
) -> None:
    out = _build(tmp_path, _NEW, version, built_as)
    with pytest.raises(ValueError, match=r"holds winter-fleet"):
        release_set.staged(version, out, _NEW)
    with pytest.raises(ValueError, match=f"was not built as {version}"):
        release_set._clients(version, out)


def test_the_tree_pushes_the_image_of_the_publisher_it_names(release_set: Any) -> None:
    assert release_set.tree_publisher(repo_root()) in (_OLD, _NEW)


def test_a_half_switched_tree_is_refused(release_set: Any, tmp_path: Path) -> None:
    for name in (release_set.MARKER, *release_set.WORKFLOWS):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        text = (repo_root() / name).read_text()
        (tmp_path / name).write_text(text.replace(f'publisher = "{_OLD}"', f'publisher = "{_NEW}"'))
    with pytest.raises(ValueError, match="names publisher c5xlabs/winter-fleet"):
        release_set.tree_publisher(tmp_path)


def _record(target: str, role: str) -> dict[str, str]:
    return {
        "run": f"https://github.com/{_OLD}/actions/runs/7",
        "commit": "c" * 40,
        "version": _VERSION,
        "target": target,
        "role": role,
        "launcher": "0.2.0",
        "repository": _OLD,
        "mode": "published",
        "archive_sha256": "b" * 64,
        "direct": "passed",
        "launched": "passed",
    }


def _github(release_set: Any, change: Callable[[list[dict[str, str]]], None], marker: str | None, attempt: int) -> Any:
    records = [_record(target, role) for target in release_set.TARGETS for role in ("hub", "runner")]
    change(records)

    def answer(command: list[str]) -> str:
        if command[:3] == ["gh", "run", "view"]:
            target = release_set.TARGETS[int(command[command.index("--job") + 1])]
            return "".join(f"job\tinstall record {json.dumps(r)}\n" for r in records if r["target"] == target)
        path = command[-1]
        if "/git/trees/" in path:
            return json.dumps({"tree": [{"path": release_set.MARKER}] if marker is not None else []})
        if "/contents/" in path:
            return marker or ""
        if "/workflows/" in path:
            run = {"id": 7, "run_attempt": attempt, "conclusion": "success", "head_sha": "c" * 40}
            return json.dumps({"workflow_runs": [run]})
        if path.endswith("/jobs?per_page=100"):
            jobs = [{"id": i, "name": f"client-install ({t})"} for i, t in enumerate(release_set.TARGETS)]
            return json.dumps({"jobs": jobs})
        names = [release_set.archive_name(role, t) for t in release_set.TARGETS for role in release_set.ROLES]
        return json.dumps({"assets": [{"name": name, "digest": "sha256:" + "b" * 64} for name in names]})

    return answer


_MARKER = f'schema = 2\npublisher = "{_OLD}"\n'


def _drop(records: list[dict[str, str]]) -> None:
    records.pop()


def _repeat(records: list[dict[str, str]]) -> None:
    records.append(records[0])


def _other_archive(records: list[dict[str, str]]) -> None:
    records[0]["archive_sha256"] = "d" * 64


def _keep(records: list[dict[str, str]]) -> None:
    pass


@pytest.mark.parametrize(("marker", "count"), [(_MARKER, 8), ("schema = 1\n", 8), (None, 0)])
def test_a_marked_tag_has_its_eight_install_records_wherever_it_is_looked_up(
    release_set: Any, marker: str | None, count: int
) -> None:
    for lookup in (_OLD, _NEW):
        assert release_set.installs(lookup, f"v{_VERSION}", _github(release_set, _keep, marker, 1)) == count


@pytest.mark.parametrize("change", [_drop, _repeat, _other_archive])
def test_missing_repeated_or_mismatched_install_records_are_refused(
    release_set: Any, change: Callable[[list[dict[str, str]]], None]
) -> None:
    with pytest.raises(ValueError, match="not the expected eight"):
        release_set.installs(_OLD, f"v{_VERSION}", _github(release_set, change, _MARKER, 1))


def test_a_rerun_release_is_no_install_evidence(release_set: Any) -> None:
    with pytest.raises(ValueError, match="first attempt"):
        release_set.installs(_OLD, f"v{_VERSION}", _github(release_set, _keep, _MARKER, 2))


@pytest.mark.parametrize("tag", ["0.7.0", "0.7.0-rc.1", "sha-" + "e" * 40])
@pytest.mark.parametrize("publisher", [_OLD, _NEW])
def test_a_retained_image_is_pulled_and_checked_against_its_own_publisher(
    release_set: Any, publisher: str, tag: str
) -> None:
    calls: list[list[str]] = []

    def record(command: list[str]) -> str:
        calls.append(command)
        return ""

    release_set.prior(f"ghcr.io/{publisher}-hub:{tag}@{_DIGEST}", record)
    pull, verify = calls
    assert pull[:2] == ["docker", "pull"] and pull[-1] == verify[-1] == f"ghcr.io/{publisher}-hub@{_DIGEST}"
    identity = verify[verify.index("--certificate-identity") + 1]
    workflow = "push.yml@refs/heads/master" if tag.startswith("sha-") else f"release.yml@refs/tags/v{tag}"
    assert identity == f"https://github.com/{publisher}/.github/workflows/{workflow}"


@pytest.mark.parametrize(
    "image",
    [
        f"ghcr.io/someone/else-hub:0.7.0@{_DIGEST}",
        f"ghcr.io/{_OLD}:0.7.0@{_DIGEST}",
        f"ghcr.io/{_OLD}-hub:latest@{_DIGEST}",
        f"ghcr.io/{_OLD}-hub:0.7.0",
    ],
)
def test_an_image_without_a_known_signer_is_never_pulled(release_set: Any, image: str) -> None:
    def refuse(command: list[str]) -> str:
        raise AssertionError(f"ran {command}")

    with pytest.raises(ValueError, match=r"is not a digest of|carries neither"):
        release_set.prior(image, refuse)


def test_a_tag_below_the_floor_is_refused_before_any_lookup(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, str(repo_root() / "scripts/release_set.py"), "published", "v0.2.0-rc.1"],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "RELEASE_LOOKUP_REPO": "nowhere/at-all"},
        check=False,
    )
    assert result.returncode == 1 and "predates signed, attested releases" in result.stderr

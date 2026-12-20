"""Reads, validates, and publishes the operator's harness-config bundle as an immutable snapshot.

The bundle is only read; its supported material is staged, named by a hash of its content, and
``current`` is swapped to it atomically — a failure leaves the previous pointer and snapshots
untouched."""

from __future__ import annotations

import errno
import hashlib
import os
import shutil
import stat
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from winter_fleet.foundation.roles import domain_model
from winter_fleet.runner.harness.bundle import (
    CURRENT_LINK,
    HARNESS_CONFIG_DIRNAME,
    SNAPSHOTS_DIRNAME,
    STAGING_DIRNAME,
    BundleSnapshot,
    CompanionEscapes,
    HarnessBundleError,
    HarnessComposition,
    HarnessLayout,
    HarnessSource,
    companion_path,
)
from winter_fleet.runner.harness.json_value import decode_json

# A staging directory older than this belongs to a publish that died; a younger one may be live.
_STALE_STAGING_SECONDS = 3600.0


@domain_model
@dataclass(frozen=True)
class _Plan:
    """A validated bundle: each harness's source dir, entry points present, and files to copy."""

    source_dir: Path
    harnesses: tuple[tuple[HarnessLayout, Path, tuple[str, ...], tuple[PurePosixPath, ...]], ...]


def bundle_source_identity(
    config_dir: Path | None, composition_inputs: tuple[Path, ...] = ()
) -> tuple[Path, str] | None:
    """Fingerprint supplied source material without publishing it."""
    if config_dir is None:
        return None
    digest = hashlib.sha256()
    try:
        if not config_dir.is_dir():
            raise HarnessBundleError(config_dir, "the configured bundle directory is missing or is not a directory")

        def visit(directory: Path, ancestors: frozenset[tuple[int, int]]) -> None:
            directory_stat = directory.stat()
            identity = (directory_stat.st_dev, directory_stat.st_ino)
            if identity in ancestors:
                digest.update(b"cycle\0")
                return
            ancestors = ancestors | {identity}
            for path in sorted(directory.iterdir()):
                digest.update(path.relative_to(config_dir).as_posix().encode() + b"\0")
                mode = path.lstat().st_mode
                if stat.S_ISLNK(mode):
                    digest.update(b"link\0" + os.fsencode(os.readlink(path)) + b"\0")
                try:
                    target = path.stat()
                except OSError as exc:
                    if not stat.S_ISLNK(mode) or exc.errno not in (errno.ENOENT, errno.ELOOP):
                        raise
                    digest.update(b"unresolved\0")
                    continue
                digest.update(str(stat.S_IMODE(target.st_mode)).encode() + b"\0")
                if stat.S_ISDIR(target.st_mode):
                    digest.update(b"directory\0")
                    visit(path, ancestors)
                elif stat.S_ISREG(target.st_mode):
                    digest.update(b"file\0" + path.read_bytes() + b"\0")

        visit(config_dir, frozenset())
        for path in composition_inputs:
            digest.update(b"compose\0" + os.fsencode(path) + b"\0")
            if path.is_file():
                digest.update(b"file\0" + path.read_bytes())
            else:
                digest.update(b"missing")
            digest.update(b"\0")
    except OSError as exc:
        raise HarnessBundleError(config_dir, f"cannot read bundle source: {exc}") from exc
    return config_dir, digest.hexdigest()


def inspect_bundle(config_dir: Path, layouts: tuple[HarnessLayout, ...]) -> tuple[HarnessSource, ...]:
    """Validate the bundle and report its harness directories, with ``effective_dir`` unset
    (equal to the source); raises :class:`HarnessBundleError` on any violation."""
    plan = _plan(config_dir, layouts)
    return tuple(HarnessSource(layout.dirname, src, src, present) for layout, src, present, _ in plan.harnesses)


def publish_bundle(config_dir: Path, runtime_root: Path, layouts: tuple[HarnessLayout, ...]) -> BundleSnapshot:
    """Validate the bundle, stage a copy of its supported material, name it by content, and
    point ``current`` at it. The bundle itself is only ever read."""
    plan = _plan(config_dir, layouts)
    effective = runtime_root / HARNESS_CONFIG_DIRNAME
    snapshots = effective / SNAPSHOTS_DIRNAME
    staging_root = effective / STAGING_DIRNAME
    try:
        snapshots.mkdir(parents=True, exist_ok=True)
        staging_root.mkdir(parents=True, exist_ok=True)
        staging = staging_root / uuid.uuid4().hex
        staging.mkdir()
        _clear_stale_staging(staging_root, now=staging.stat().st_mtime)
    except OSError as exc:
        raise HarnessBundleError(effective, f"cannot prepare the effective directory: {exc}") from exc
    try:
        _stage(plan, staging)
        _compose(plan, staging)
        snapshot = snapshots / _tree_hash(staging)
        try:
            if snapshot.exists():
                shutil.rmtree(staging)
            else:
                try:
                    os.rename(staging, snapshot)
                except OSError:
                    # A concurrent publish of the identical bundle won the name.
                    if not snapshot.exists():
                        raise
                    shutil.rmtree(staging, ignore_errors=True)
            _point_current_at(effective, snapshot)
        except OSError as exc:
            raise HarnessBundleError(effective, f"cannot publish the snapshot: {exc}") from exc
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return BundleSnapshot(
        source_dir=plan.source_dir,
        path=snapshot,
        harnesses=tuple(
            HarnessSource(layout.dirname, src, snapshot / layout.dirname, present)
            for layout, src, present, _ in plan.harnesses
        ),
    )


def published_snapshot(runtime_root: Path) -> Path | None:
    """The snapshot ``current`` resolves to, or ``None`` when nothing is published."""
    link = runtime_root / HARNESS_CONFIG_DIRNAME / CURRENT_LINK
    return link.resolve() if link.is_dir() else None


def load_published_bundle(
    config_dir: Path, runtime_root: Path, layouts: tuple[HarnessLayout, ...]
) -> BundleSnapshot | None:
    """The snapshot ``current`` resolves to, read as a :class:`BundleSnapshot` without publishing or touching
    ``current``; ``None`` when nothing is published. Each layout's directory lists the entry points it holds."""
    snapshot = published_snapshot(runtime_root)
    if snapshot is None:
        return None
    sources: list[HarnessSource] = []
    for layout in layouts:
        effective = snapshot / layout.dirname
        if effective.is_dir():
            present = tuple(entry.name for entry in layout.entry_points if (effective / entry.name).exists())
            sources.append(HarnessSource(layout.dirname, config_dir / layout.dirname, effective, present))
    return BundleSnapshot(source_dir=config_dir, path=snapshot, harnesses=tuple(sources))


def _plan(config_dir: Path, layouts: tuple[HarnessLayout, ...]) -> _Plan:
    if not config_dir.is_dir():
        raise HarnessBundleError(config_dir, "the configured bundle directory is missing or is not a directory")
    by_name = {layout.dirname: layout for layout in layouts}
    harnesses: list[tuple[HarnessLayout, Path, tuple[str, ...], tuple[PurePosixPath, ...]]] = []
    for entry in sorted(config_dir.iterdir()):
        layout = by_name.get(entry.name)
        if layout is None or not entry.is_dir():
            known = ", ".join(sorted(by_name))
            raise HarnessBundleError(entry, f"not a recognized harness directory (expected one of: {known})")
        harnesses.append((layout, entry, *_plan_harness(layout, entry)))
    return _Plan(config_dir, tuple(harnesses))


def _plan_harness(layout: HarnessLayout, directory: Path) -> tuple[tuple[str, ...], tuple[PurePosixPath, ...]]:
    declared = {entry.name: entry for entry in layout.entry_points}
    present: list[str] = []
    companions: list[PurePosixPath] = []
    for child in sorted(directory.iterdir()):
        entry = declared.get(child.name)
        if entry is None:
            continue
        if entry.is_dir != child.is_dir():
            raise HarnessBundleError(child, f"must be a {'directory' if entry.is_dir else 'file'}")
        present.append(child.name)
        if not entry.is_dir:
            companions.extend(_companions(child, directory, entry.companions))
    reached = set(present) | {ref.parts[0] for ref in companions}
    for child in sorted(directory.iterdir()):
        if child.name not in reached:
            allowed = ", ".join(sorted(declared))
            raise HarnessBundleError(child, f"not a recognized entry point (expected: {allowed})")
    return tuple(present), tuple(dict.fromkeys(companions))


def _companions(
    file: Path, directory: Path, extract: Callable[[Mapping[str, Any]], tuple[str, ...]] | None
) -> Iterator[PurePosixPath]:
    try:
        document = decode_json(file.read_text())
    except (OSError, ValueError) as exc:
        raise HarnessBundleError(file, f"cannot read as JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise HarnessBundleError(file, "must hold a JSON object")
    for reference in extract(document) if extract else ():
        try:
            relative = companion_path(reference)
        except CompanionEscapes as exc:
            raise HarnessBundleError(file, f"reference {reference!r} escapes {directory}") from exc
        if relative is None:
            continue
        if not (directory / relative).exists():
            raise HarnessBundleError(directory / relative, f"referenced by {file.name} but does not exist")
        yield relative


def _stage(plan: _Plan, staging: Path) -> None:
    for layout, source, present, companions in plan.harnesses:
        target = staging / layout.dirname
        target.mkdir()
        for relative in (PurePosixPath(name) for name in present), companions:
            for item in relative:
                _copy(source / item, target / item)


def _compose(plan: _Plan, staging: Path) -> None:
    for layout, source, _, _ in plan.harnesses:
        if layout.compose is not None:
            layout.compose(HarnessComposition(staging / layout.dirname, source))


def _copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        if source.is_dir():
            shutil.copytree(source, destination, symlinks=False, dirs_exist_ok=True)
        else:
            shutil.copy2(source, destination)
    except (OSError, shutil.Error) as exc:
        raise HarnessBundleError(source, f"cannot copy into the snapshot: {exc}") from exc


def _tree_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        if path.is_file():
            digest.update(b"%o\0" % stat.S_IMODE(path.stat().st_mode))
            digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _point_current_at(effective: Path, snapshot: Path) -> None:
    pending = effective / f".{CURRENT_LINK}.{uuid.uuid4().hex}"
    pending.symlink_to(snapshot.relative_to(effective))
    try:
        os.replace(pending, effective / CURRENT_LINK)
    except OSError:
        pending.unlink(missing_ok=True)
        raise


def _clear_stale_staging(staging_root: Path, *, now: float) -> None:
    """Remove staging directories a dead publish left behind; ``now`` is the filesystem's own
    clock, read off the directory just created."""
    cutoff = now - _STALE_STAGING_SECONDS
    for stale in staging_root.iterdir():
        if stale.stat().st_mtime < cutoff:
            shutil.rmtree(stale, ignore_errors=True)

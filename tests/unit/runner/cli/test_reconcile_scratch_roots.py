import os
import resource
import stat
import sys
from collections.abc import Generator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from structlog.testing import capture_logs

import winter_fleet.runner.cli.runtime as runtime
import winter_fleet.runner.process.internal.scratch_binding_files as scratch_binding_files
from winter_fleet.runner.process.internal.worker_scratch_dirs import WorkerScratchDirs

reconcile_scratch_roots = partial(runtime.reconcile_scratch_roots, scratch_factory=WorkerScratchDirs)


def test_root_sync_failure_never_publishes_binding_and_retry_syncs_existing_path(tmp_path: Path) -> None:
    root = tmp_path / "parent" / "scratch"
    binding = tmp_path / "data" / "worker-scratch-root"
    with (
        patch(
            "winter_fleet.runner.process.internal.scratch_binding_files._sync_root_path",
            side_effect=OSError("interrupted"),
        ),
        pytest.raises(OSError, match="interrupted"),
    ):
        reconcile_scratch_roots(tmp_path, root, {})
    assert root.is_dir()
    assert not binding.exists()
    with patch(
        "winter_fleet.runner.process.internal.scratch_binding_files._sync_root_path",
        wraps=scratch_binding_files._sync_root_path,  # pyright: ignore[reportPrivateUsage]
    ) as sync:
        reconcile_scratch_roots(tmp_path, root, {})
    sync.assert_called_once_with(root)
    assert binding.read_text() == str(root)


def test_real_old_root_deletion_failure_prevents_switch(tmp_path: Path) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    repo = MagicMock()
    repo.list_active_leases.return_value = []
    repo.lease.return_value = None
    runners = {"rn_1111ABCD": repo}
    reconcile_scratch_roots(tmp_path, old, runners)
    payload = Path(WorkerScratchDirs(str(old), "rn_1111ABCD").ensure("lease_1111WXYZ"))
    with (
        patch("winter_fleet.runner.process.internal.worker_scratch_dirs._delete_tree", side_effect=OSError("denied")),
        pytest.raises(OSError, match="denied"),
    ):
        reconcile_scratch_roots(tmp_path, new, runners)
    tombstones = list((old / ".owners" / "r-abcd").glob(".deleting-*"))
    assert not payload.exists() and len(tombstones) == 1
    assert (tmp_path / "data" / "worker-scratch-root").read_text() == str(old)
    reconcile_scratch_roots(tmp_path, new, runners)
    assert not payload.exists() and not tombstones[0].exists()


def test_unavailable_old_root_prevents_switch(tmp_path: Path) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    reconcile_scratch_roots(tmp_path, old, {})
    old.rename(tmp_path / "offline")
    with pytest.raises(FileNotFoundError):
        reconcile_scratch_roots(tmp_path, new, {})
    assert (tmp_path / "data" / "worker-scratch-root").read_text() == str(old)


@pytest.mark.parametrize("mode", [0o500, 0o300])
def test_startup_rejects_unusable_root(tmp_path: Path, mode: int) -> None:
    root = tmp_path / "scratch"
    root.mkdir()
    root.chmod(mode)
    try:
        with pytest.raises(PermissionError):
            reconcile_scratch_roots(tmp_path, root, {})
    finally:
        root.chmod(0o700)


def test_real_cleanup_permission_failure_preserves_binding(tmp_path: Path) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    repo = MagicMock()
    repo.list_active_leases.return_value = []
    runners = {"rn_1111ABCD": repo}
    reconcile_scratch_roots(tmp_path, old, runners)
    payload = Path(WorkerScratchDirs(str(old), "rn_1111ABCD").ensure("lease_1111WXYZ"))
    (payload / "file").write_text("data")
    payload.chmod(0o500)
    try:
        with pytest.raises(PermissionError):
            reconcile_scratch_roots(tmp_path, new, runners)
        assert (tmp_path / "data" / "worker-scratch-root").read_text() == str(old)
        assert (payload / "file").exists()
    finally:
        payload.chmod(0o700)
    reconcile_scratch_roots(tmp_path, new, runners)
    assert not payload.exists()


def test_host_starts_past_a_stuck_tombstone_and_the_next_start_retries(tmp_path: Path) -> None:
    root = tmp_path / "scratch"
    repo = MagicMock()
    repo.list_active_leases.return_value = []
    repo.lease.return_value = None
    runners = {"rn_1111ABCD": repo}
    reconcile_scratch_roots(tmp_path, root, runners)
    payload = Path(WorkerScratchDirs(str(root), "rn_1111ABCD").ensure("lease_1111WXYZ"))
    with (
        patch("winter_fleet.runner.process.internal.worker_scratch_dirs._delete_tree", side_effect=OSError("busy")),
        capture_logs() as logs,
    ):
        reconcile_scratch_roots(tmp_path, root, runners)
    tombstones = list((root / ".owners" / "r-abcd").glob(".deleting-*"))
    assert not payload.exists() and len(tombstones) == 1
    assert any(str(tombstones[0]) in log["event"] and log["log_level"] == "warning" for log in logs)
    reconcile_scratch_roots(tmp_path, root, runners)
    assert not tombstones[0].exists()


def test_a_stuck_tombstone_in_the_previous_root_blocks_the_switch(tmp_path: Path) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    repo = MagicMock()
    repo.list_active_leases.return_value = []
    repo.lease.return_value = None
    runners = {"rn_1111ABCD": repo}
    reconcile_scratch_roots(tmp_path, old, runners)
    payload = Path(WorkerScratchDirs(str(old), "rn_1111ABCD").ensure("lease_1111WXYZ"))
    (payload / "work" / "work").mkdir(parents=True)
    (payload / "work" / "work").chmod(0o000)
    delete = "winter_fleet.runner.process.internal.worker_scratch_dirs._delete_tree"
    with patch(delete, side_effect=OSError("left")), pytest.raises(OSError, match="tombstone cannot be deleted"):
        reconcile_scratch_roots(tmp_path, new, runners)
    assert (tmp_path / "data" / "worker-scratch-root").read_text() == str(old)
    reconcile_scratch_roots(tmp_path, new, runners)
    assert (tmp_path / "data" / "worker-scratch-root").read_text() == str(new)
    assert not list((old / ".owners" / "r-abcd").glob(".deleting-*"))


def test_host_start_deletes_a_mode_000_directory_in_a_tombstone(tmp_path: Path) -> None:
    root = tmp_path / "scratch"
    repo = MagicMock()
    repo.list_active_leases.return_value = []
    repo.lease.return_value = None
    runners = {"rn_1111ABCD": repo}
    reconcile_scratch_roots(tmp_path, root, runners)
    payload = Path(WorkerScratchDirs(str(root), "rn_1111ABCD").ensure("lease_1111WXYZ"))
    (payload / "overlay" / "work" / "work").mkdir(parents=True)
    (payload / "overlay" / "work" / "work").chmod(0o000)
    with patch("winter_fleet.runner.process.internal.worker_scratch_dirs._delete_tree", side_effect=OSError("left")):
        WorkerScratchDirs(str(root), "rn_1111ABCD").remove("lease_1111WXYZ")
    assert len(list((root / ".owners" / "r-abcd").glob(".deleting-*"))) == 1
    reconcile_scratch_roots(tmp_path, root, runners)
    assert [p.name for p in (root / ".owners" / "r-abcd").iterdir()] == [".owner"]


def test_host_reconciliation_aggregates_runners_before_changing_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapters: list[tuple[str, str, MagicMock]] = []

    def adapter(root: str, *, runner_id: str, legacy_root: str) -> MagicMock:
        assert legacy_root == str(tmp_path / "worker-tmp")
        instance = MagicMock()
        adapters.append((root, runner_id, instance))
        return instance

    reconcile_scratch_roots = partial(runtime.reconcile_scratch_roots, scratch_factory=adapter)
    first, second = MagicMock(), MagicMock()
    first.list_active_leases.return_value = []
    second.list_active_leases.return_value = [SimpleNamespace(lease_id="active")]

    first.closed_lease_ids.return_value = {"closed"}
    old, new = tmp_path / "old", tmp_path / "new"
    reconcile_scratch_roots(tmp_path, old, {"a": first, "b": second})
    adapters.clear()
    with pytest.raises(RuntimeError, match="drain leases"):
        reconcile_scratch_roots(tmp_path, new, {"a": first, "b": second})
    assert not adapters
    second.list_active_leases.return_value = []
    reconcile_scratch_roots(tmp_path, new, {"a": first, "b": second})
    assert [(root, runner) for root, runner, _ in adapters] == [
        (str(old), "a"),
        (str(old), "b"),
        (str(new), "a"),
        (str(new), "b"),
    ]
    closed = adapters[0][2].sweep_legacy.call_args.args[0]
    assert closed("closed")
    assert not closed("unknown")


def _closed_lease_with_a_foreign_directory(root: Path) -> Path:
    payload = Path(WorkerScratchDirs(str(root), "rn_1111ABCD").ensure("lease_1111WXYZ"))
    payload.rename(payload.with_name("displaced"))
    payload.mkdir()
    (payload / "sentinel").write_text("foreign")
    return payload


def test_host_starts_past_a_closed_lease_whose_directory_is_refused_and_keeps_it(tmp_path: Path) -> None:
    root = tmp_path / "scratch"
    repo = MagicMock()
    repo.list_active_leases.return_value = []
    repo.lease.return_value = None
    reconcile_scratch_roots(tmp_path, root, {"rn_1111ABCD": repo})
    payload = _closed_lease_with_a_foreign_directory(root)

    with capture_logs() as logs:
        reconcile_scratch_roots(tmp_path, root, {"rn_1111ABCD": repo})
        reconcile_scratch_roots(tmp_path, root, {"rn_1111ABCD": repo})

    assert (payload / "sentinel").read_text() == "foreign"
    assert any("ownership mismatch" in str(log.get("event", "")) for log in logs)


def test_a_refused_directory_in_the_previous_root_blocks_the_switch(tmp_path: Path) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    repo = MagicMock()
    repo.list_active_leases.return_value = []
    repo.lease.return_value = None
    reconcile_scratch_roots(tmp_path, old, {"rn_1111ABCD": repo})
    payload = _closed_lease_with_a_foreign_directory(old)

    with pytest.raises(OSError, match="Cannot remove scratch allocation"):
        reconcile_scratch_roots(tmp_path, new, {"rn_1111ABCD": repo})

    assert (payload / "sentinel").read_text() == "foreign"
    assert (tmp_path / "data" / "worker-scratch-root").read_text() == str(old)


_DEPTH = sys.getrecursionlimit() + 505


def _deep_payload(payload: Path, outside: Path) -> None:
    """A chain deeper than the recursion limit, a non-empty mode-000 directory and a symlink out of the tree."""
    fd = os.open(payload, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for _ in range(_DEPTH):
            os.mkdir("d", dir_fd=fd)
            child = os.open("d", os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        os.symlink(outside, "out", dir_fd=fd)
    finally:
        os.close(fd)
    (payload / "locked" / "inner").mkdir(parents=True)
    (payload / "locked").chmod(0o000)
    (payload / "link").symlink_to(outside)


@contextmanager
def _open_file_limit(limit: int) -> Generator[None]:
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (min(limit, hard), hard))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


@pytest.fixture
def outside(tmp_path: Path) -> Generator[Path]:
    """A read-only directory a symlink in the tombstone points at; its mode is restored so pytest can remove it."""
    path = tmp_path / "outside"
    (path / "keep").mkdir(parents=True)
    path.chmod(0o500)
    yield path
    path.chmod(0o700)


def _host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, dict[str, MagicMock]]:
    # The repo-read guard resolves a descriptor-relative name against the working directory.
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "scratch"
    repo = MagicMock()
    repo.list_active_leases.return_value = []
    repo.lease.return_value = None
    runners = {"rn_1111ABCD": repo}
    reconcile_scratch_roots(tmp_path, root, runners)
    return root, runners


def test_lease_end_deletes_a_tombstone_deeper_than_the_recursion_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outside: Path
) -> None:
    root, _ = _host(tmp_path, monkeypatch)
    dirs = WorkerScratchDirs(str(root), "rn_1111ABCD")
    _deep_payload(Path(dirs.ensure("lease_1111WXYZ")), outside)
    with _open_file_limit(1024), capture_logs() as logs:
        dirs.remove("lease_1111WXYZ")
    assert not [log for log in logs if log["log_level"] == "warning"]
    assert [p.name for p in (root / ".owners" / "r-abcd").iterdir()] == [".owner"]
    assert (outside / "keep").is_dir() and stat.S_IMODE(outside.stat().st_mode) == 0o500


def test_host_start_deletes_a_tombstone_deeper_than_the_recursion_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outside: Path
) -> None:
    root, runners = _host(tmp_path, monkeypatch)
    dirs = WorkerScratchDirs(str(root), "rn_1111ABCD")
    _deep_payload(Path(dirs.ensure("lease_1111WXYZ")), outside)
    with patch("winter_fleet.runner.process.internal.worker_scratch_dirs._delete_tree", side_effect=OSError("left")):
        dirs.remove("lease_1111WXYZ")
    assert len(list((root / ".owners" / "r-abcd").glob(".deleting-*"))) == 1
    with _open_file_limit(1024):
        reconcile_scratch_roots(tmp_path, root, runners)
    assert [p.name for p in (root / ".owners" / "r-abcd").iterdir()] == [".owner"]
    assert (outside / "keep").is_dir() and stat.S_IMODE(outside.stat().st_mode) == 0o500


def test_host_starts_past_an_unexpected_deletion_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, runners = _host(tmp_path, monkeypatch)
    dirs = WorkerScratchDirs(str(root), "rn_1111ABCD")
    dirs.ensure("lease_1111WXYZ")
    delete = "winter_fleet.runner.process.internal.worker_scratch_dirs._delete_tree"
    with patch(delete, side_effect=RecursionError("deep")), capture_logs() as logs:
        dirs.remove("lease_1111WXYZ")
        reconcile_scratch_roots(tmp_path, root, runners)
    tombstones = list((root / ".owners" / "r-abcd").glob(".deleting-*"))
    assert len(tombstones) == 1
    assert any(str(tombstones[0]) in log["event"] and log["log_level"] == "warning" for log in logs)
    reconcile_scratch_roots(tmp_path, root, runners)
    assert not tombstones[0].exists()

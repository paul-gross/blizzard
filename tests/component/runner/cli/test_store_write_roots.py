"""The runner verbs that write a stopped host's store close what they open, on failure too: ``store reset``'s and
``ingest``'s command roots, and the host of one a transcript verb opens before its runner's child. ``backfill`` drives
the child of the runner it selects on a host of several, and closes the host of one it opened exactly once."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
from click.testing import Result

from tests.support.config_inputs import load_host_config
from tests.support.file_runners import add_file_runner
from tests.support.host_files import declare_test_workspace
from tests.support.runner_ingest import HUB, MOVING, ok, run, two_hosts
from tests.support.runner_init_fakes import FakeInitHub, InitRunner
from tests.support.session_store_fakes import InMemorySessionStore
from winter_fleet.cli import command_root
from winter_fleet.cli.main import blizzard
from winter_fleet.foundation.registry.interface import ScopeClosed
from winter_fleet.runner.cli.runtime import InitCollaborators
from winter_fleet.runner.composition import HostProcess
from winter_fleet.runner.host_layout import HostLayout, HostLock
from winter_fleet.runner.host_root import open_host_of_one
from winter_fleet.runner.transfer.ingest import RunnerIngest
from winter_fleet.runner.transfer.runner_stores import IRunnerBoundStoresFactory

pytestmark = pytest.mark.usefixtures("short_host_sockets")


@dataclass
class _Roots:
    """Every command root a verb opened, kept to inspect after it."""

    opened: list[Any] = field(default_factory=list[Any])

    def recording(self, build: Callable[..., Any]) -> Callable[..., Any]:
        def recorded(*args: Any, **kwargs: Any) -> Any:
            container = build(*args, **kwargs)
            self.opened.append(container)
            return container

        return recorded


def _roots(monkeypatch: pytest.MonkeyPatch) -> _Roots:
    roots = _Roots()
    monkeypatch.setattr(command_root, "build_container", roots.recording(command_root.build_container))
    return roots


def _closed(container: Any, key: object) -> None:
    with pytest.raises(ScopeClosed):
        container.resolver.get(key)


def test_a_failing_runner_reset_closes_its_root(
    tmp_path: Path, fake_init_hub: FakeInitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "host"
    ok(fake_init_hub, "init", str(root), "--hub", HUB)
    roots = _roots(monkeypatch)

    result = run(fake_init_hub, "store", "reset", str(root), "--runner", "nobody")

    assert result.exit_code != 0
    assert "declares no runner 'nobody'" in result.output
    (container,) = roots.opened
    _closed(container, IRunnerBoundStoresFactory)


def test_a_refused_ingest_closes_its_root(
    tmp_path: Path, fake_init_hub: FakeInitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts = two_hosts(tmp_path, fake_init_hub)
    roots = _roots(monkeypatch)

    with HostLock.acquire(HostLayout(hosts.here)):
        result = run(fake_init_hub, "ingest", str(hosts.there), "--runner", MOVING, "--dir", str(hosts.here))

    assert result.exit_code != 0
    assert "this host is running" in result.output
    (container,) = roots.opened
    _closed(container, RunnerIngest)


@dataclass
class _HostsOfOne:
    """Each host of one a transcript verb opened, and how many times each closed."""

    closes: list[int] = field(default_factory=list[int])

    def opening(self, *args: Any, **kwargs: Any) -> HostProcess:
        host = open_host_of_one(*args, **kwargs)
        index = len(self.closes)
        self.closes.append(0)
        close = host.close

        def counted() -> None:
            self.closes[index] += 1
            close()

        host.close = counted
        return host


def _transcript(hub: FakeInitHub, hosts: _HostsOfOne, root: Path, *args: str) -> Result:
    collaborators = InitCollaborators(hub.clients, hub.host_clients, InMemorySessionStore())
    runner = InitRunner(hub)
    return runner.invoke(
        blizzard,
        ["runner", "transcript", *args, "--dir", str(root)],
        obj=replace(collaborators, open_host_of_one=hosts.opening),
    )


def _two_runner_host(tmp_path: Path, hub: FakeInitHub, *, shipping: bool = True) -> Path:
    """A registered host of ``runner-local`` and ``r2``, its transcript lane on when ``shipping``."""
    root = tmp_path / "host"
    ok(hub, "init", str(root), "--hub", HUB)
    declare_test_workspace(root)
    with hub.host_clients(HUB) as host_clients:
        add_file_runner(host_clients(load_host_config(root).host_token.value), root, "r2")
    ok(hub, "init", str(root), "--hub", HUB)
    if shipping:
        config = HostLayout(root).config_path
        config.write_text(config.read_text().replace("ship = false", "ship = true", 1))
    assert [entry.name for entry in load_host_config(root).runners] == ["runner-local", "r2"]
    return root


def test_backfill_drives_the_selected_runner_and_closes_its_host_of_one_once(
    tmp_path: Path, fake_init_hub: FakeInitHub
) -> None:
    root = _two_runner_host(tmp_path, fake_init_hub)
    hosts = _HostsOfOne()

    result = _transcript(fake_init_hub, hosts, root, "backfill", "--dry-run", "--runner", "r2")

    assert result.exit_code == 0, result.output
    assert "would import 0, already present 0, gone 0" in result.output
    assert hosts.closes == [1]


@pytest.mark.parametrize(
    ("verb", "said"),
    [
        (["backfill", "--dry-run", "--runner", "r2"], "[transcripts] ship is false"),
        (["reship", "seg_nope", "--runner", "r2"], "no such transcript segment: seg_nope"),
    ],
    ids=["refused-before-the-child", "failing-in-the-child"],
)
def test_a_failing_transcript_verb_closes_its_host_of_one_once(
    tmp_path: Path, fake_init_hub: FakeInitHub, verb: list[str], said: str
) -> None:
    root = _two_runner_host(tmp_path, fake_init_hub, shipping="ship is false" not in said)
    hosts = _HostsOfOne()

    result = _transcript(fake_init_hub, hosts, root, *verb)

    assert result.exit_code != 0
    assert said in result.output
    assert hosts.closes == [1]

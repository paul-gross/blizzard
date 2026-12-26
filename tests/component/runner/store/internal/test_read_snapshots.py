"""A multi-statement runner read answers from one snapshot: a fact committed between two of its statements is either
wholly seen or wholly unseen, never seen by one statement and missed by the other."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from tests.support.commit_between_reads import commit_before
from tests.support.runner_fakes import SqlAlchemyRunnerStore, make_store
from tests.support.shell_fixture import admit_shell
from winter_fleet.foundation.fact_kinds import LEASE_MINTED
from winter_fleet.runner.leases.model import NewLease, NewMint, ShellAttempt

_AT = datetime(2026, 12, 12, tzinfo=UTC)


def _store(tmp_path: Path) -> SqlAlchemyRunnerStore:
    return make_store(f"sqlite:///{tmp_path / 'runner.db'}")


def _mint(store: SqlAlchemyRunnerStore, lease_id: str, chunk_id: str, *, shell: bool = False) -> int:
    lease = NewLease(lease_id, chunk_id, "graph", "node", "Checks", 1, 0, _AT)
    route = "route" if shell else None
    return store.record_mint(NewMint(lease, None, LEASE_MINTED, "{}", shell=shell, shell_route_id=route))


def _selects(table: str) -> Callable[[str], bool]:
    return lambda statement: statement.lstrip().upper().startswith("SELECT") and f"FROM {table}" in statement


def test_a_park_committed_between_the_pause_and_the_ask_reads_is_left_to_the_next_read(tmp_path: Path) -> None:
    """The pause-park and ask-park halves share one snapshot: an ask park committed after the pause half is read is
    absent from this answer, as it was absent from the store the pause half saw."""
    store = _store(tmp_path)
    _mint(store, "lease_paused", "ch_paused")
    _mint(store, "lease_asking", "ch_asking")
    store.record_pause_park(lease_id="lease_paused", chunk_id="ch_paused", parked_at=_AT)

    def park() -> None:
        store.record_park(lease_id="lease_asking", chunk_id="ch_asking", question_id="q_1", parked_at=_AT)

    with commit_before(store.engine, _selects("park_facts"), park) as hook:
        straddled = store.parked_lease_ids()

    assert hook.committed
    assert straddled == {"lease_paused"}
    assert store.parked_lease_ids() == {"lease_paused", "lease_asking"}


def test_a_closure_committed_between_the_journal_and_the_closure_reads_leaves_the_attempt_as_it_stood(
    tmp_path: Path,
) -> None:
    """A shell attempt's journal, its lease's closure, and its pending submissions share one snapshot: a closure
    committed after the journal is read does not close an attempt the journal read as still admitted."""
    store = _store(tmp_path)
    seq = _mint(store, "lease_shell", "ch_shell", shell=True)
    admit_shell(store, store, store, seq, "lease_shell", at=_AT)

    def close() -> None:
        store.record_closure(
            lease_id="lease_shell", chunk_id="ch_shell", node_id="node", reason="transitioned", closed_at=_AT
        )

    with commit_before(store.engine, _selects("lease_closures"), close) as hook:
        straddled = store.shell_attempts(["lease_shell"])

    assert hook.committed
    assert straddled == {"lease_shell": ShellAttempt("admitted", "route", None)}
    assert store.shell_attempts(["lease_shell"]) == {"lease_shell": ShellAttempt("closed", "route", None)}

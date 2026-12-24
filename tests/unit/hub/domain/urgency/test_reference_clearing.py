"""An urgency retire's reference clearings answer only the records they actually wrote: a cadence or routine a
concurrent write moved off the urgency between the read and the compare-and-set writes nothing and is not reported."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast

from tests.support.urgency import urgency
from winter_fleet.hub.domain.cadence.services import CadenceUrgencyClearing
from winter_fleet.hub.domain.config.changes import ChangeContext, Door, RecordKind
from winter_fleet.hub.domain.garden.routines import RoutineUrgencyClearing
from winter_fleet.hub.domain.kernel.transactions import Transaction
from winter_fleet.hub.domain.urgency.ports import ClearedReference

_AT = datetime(2026, 1, 1, tzinfo=UTC)
_CTX = ChangeContext(actor="usr_op", door=Door.CLI)
_URGENCY = urgency("hotfix")


@dataclass
class _Record:
    """A cadence or routine naming the urgency: what the clearing reads off it, and its cleared edit."""

    cadence_id: str = ""
    routine_id: str = ""
    project_id: str = "prj_a"
    revision: int = 1

    def without_urgency(self, *_: object, **__: object) -> tuple[_Record, object]:
        return self, object()

    def edit(self, *_: object, **__: object) -> tuple[_Record, object]:
        return self, object()


@dataclass
class _Store:
    """Names each record once; the compare-and-set writes only the ids in ``writes``."""

    naming: list[list[_Record]]
    writes: set[str]
    tried: list[str] = field(default_factory=list[str])

    def naming_urgency(self, *_: object, **__: object) -> list[_Record]:
        return self.naming.pop(0) if self.naming else []

    def _write(self, record: _Record) -> bool:
        key = record.cadence_id or record.routine_id
        self.tried.append(key)
        return key in self.writes

    def clear_urgency(self, record: _Record, **_: object) -> bool:
        return self._write(record)

    def clear_default_urgency(self, record: _Record, **_: object) -> bool:
        return self._write(record)


def test_the_cadence_clearing_reports_only_the_cadences_it_wrote() -> None:
    store = _Store([[_Record(cadence_id="cad_won"), _Record(cadence_id="cad_moved")]], writes={"cad_won"})

    cleared = CadenceUrgencyClearing(cadences=cast(Any, store)).clear(
        _URGENCY, _CTX, at=_AT, transaction=cast(Transaction, None)
    )

    assert store.tried == ["cad_won", "cad_moved"]
    assert cleared == [ClearedReference(RecordKind.CADENCE, "cad_won", "prj_a")]


def test_the_routine_clearing_reports_only_the_routines_it_wrote() -> None:
    store = _Store([[_Record(routine_id="rtn_moved")]], writes=set())

    cleared = RoutineUrgencyClearing(routines=cast(Any, store)).clear(
        _URGENCY, _CTX, at=_AT, transaction=cast(Transaction, None)
    )

    assert store.tried == ["rtn_moved"]
    assert cleared == []

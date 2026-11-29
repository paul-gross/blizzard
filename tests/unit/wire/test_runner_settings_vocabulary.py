"""Runner settings history responses carry the shared vocabularies open, and preserve what they do not know."""

from __future__ import annotations

import json
from pathlib import Path
from typing import get_args

import pytest

from blizzard.foundation.host_record_kind import HOST_RECORD_KIND, RecordKind
from blizzard.foundation.settings_record.vocabulary import Door, Op
from blizzard.foundation.unrecognized import Unrecognized
from blizzard.wire.runner_settings import HostChangeView

_OPS: tuple[str, ...] = get_args(Op.__value__)
_DOORS: tuple[str, ...] = get_args(Door.__value__)
_KINDS: tuple[str, ...] = (HOST_RECORD_KIND, *RecordKind)


def _row(**values: str) -> dict[str, object]:
    return {
        "id": 1,
        "recorded_at": "now",
        "revision": 1,
        "op": "edit",
        "door": "api",
        "actor": "a",
        "apply_id": None,
        "diff": [],
        "record_kind": "host",
        "record_key": None,
        **values,
    }


@pytest.mark.parametrize(
    ("field", "value"),
    [
        *(("op", value) for value in _OPS),
        *(("door", value) for value in _DOORS),
        *(("record_kind", value) for value in _KINDS),
    ],
)
def test_a_known_value_parses_as_a_member_and_serializes_back(field: str, value: str) -> None:
    change = HostChangeView.model_validate(_row(**{field: value}))

    assert not isinstance(getattr(change, field), Unrecognized)
    assert getattr(change, field) == value
    assert json.loads(change.model_dump_json())[field] == value


@pytest.mark.parametrize(
    ("field", "value"),
    [("op", "replace"), ("op", "future"), ("door", "future"), ("record_kind", "runner"), ("record_kind", "future")],
)
def test_an_unknown_value_is_carried_raw(field: str, value: str) -> None:
    change = HostChangeView.model_validate(_row(**{field: value}))

    assert getattr(change, field) == Unrecognized(value)
    assert json.loads(change.model_dump_json())[field] == value


def test_the_committed_runner_document_keeps_the_history_vocabularies_open() -> None:
    document = json.loads((Path(__file__).parents[3] / "openapi" / "runner.openapi.json").read_text())
    schemas = document["components"]["schemas"]

    for view in ("ChangeView", "HostChangeView"):
        properties = schemas[view]["properties"]
        assert properties["op"] == {"$ref": "#/components/schemas/Op", "x-blizzard-open": True}
        assert properties["door"] == {"$ref": "#/components/schemas/Door", "x-blizzard-open": True}
    assert schemas["HostChangeView"]["properties"]["record_kind"] == {
        "$ref": "#/components/schemas/HostChangeKind",
        "x-blizzard-open": True,
    }
    assert schemas["Op"]["enum"] == list(_OPS)
    assert schemas["Door"]["enum"] == list(_DOORS)
    assert schemas["HostChangeKind"]["anyOf"] == [
        {"const": HOST_RECORD_KIND, "type": "string"},
        {"$ref": "#/components/schemas/RecordKind"},
    ]
    assert schemas["RecordKind"]["enum"] == list(RecordKind)

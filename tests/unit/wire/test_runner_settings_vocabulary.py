"""Runner settings history and apply responses carry shared vocabularies open, preserving what they do not know."""

from __future__ import annotations

import json
from pathlib import Path
from typing import get_args

import pytest

from winter_fleet.foundation.host_record_kind import HOST_RECORD_KIND, RUNNER_RECORD_KIND, RecordKind
from winter_fleet.foundation.settings_record.vocabulary import Door, Op
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.runner_settings import HostChangeView, HostSettingsOutcome

_OPS: tuple[str, ...] = get_args(Op.__value__)
_DOORS: tuple[str, ...] = get_args(Door.__value__)
_KINDS: tuple[str, ...] = (HOST_RECORD_KIND, *RecordKind)
_APPLY_KINDS: tuple[str, ...] = (*_KINDS, RUNNER_RECORD_KIND)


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


@pytest.mark.parametrize("value", _APPLY_KINDS)
def test_a_known_apply_kind_parses_as_a_member_and_serializes_back(value: str) -> None:
    outcome = HostSettingsOutcome.model_validate({"kind": value, "key": "k", "op": "edit"})

    assert not isinstance(outcome.kind, Unrecognized)
    assert outcome.kind == value
    assert json.loads(outcome.model_dump_json())["kind"] == value


def test_an_unknown_apply_kind_is_carried_raw() -> None:
    outcome = HostSettingsOutcome.model_validate({"kind": "future", "key": "k", "op": "edit"})

    assert outcome.kind == Unrecognized("future")
    assert json.loads(outcome.model_dump_json())["kind"] == "future"


def test_the_committed_runner_document_keeps_the_apply_kind_open() -> None:
    document = json.loads((Path(__file__).parents[3] / "openapi" / "runner.openapi.json").read_text())
    schemas = document["components"]["schemas"]

    assert schemas["HostSettingsOutcome"]["properties"]["kind"] == {
        "$ref": "#/components/schemas/HostApplyKind",
        "x-blizzard-open": True,
    }
    assert schemas["HostApplyKind"]["type"] == "string"
    assert schemas["HostApplyKind"]["enum"] == list(_APPLY_KINDS)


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

"""The reading of a settings change row's ``diff`` column (package-private)."""

from __future__ import annotations

import json
from typing import Any

from winter_fleet.foundation.settings_record.vocabulary import Entry, FieldChange


def change_diff(stored: str) -> tuple[FieldChange, ...]:
    """The field changes a change row's ``diff`` column holds."""

    def entry(value: dict[str, Any] | None) -> Entry | None:
        return Entry(**value) if value is not None else None

    fields: list[FieldChange] = []
    for field in json.loads(stored):
        new = entry(field["new"])
        assert new is not None
        fields.append(FieldChange(field["key"], entry(field["old"]), new))
    return tuple(fields)

"""A forge's call timing fields: the defaults a null field reads, the range each value is refused outside of on create
and edit, an explicit ``None`` clearing, and which edits move the revision (unit tier, pure)."""

from __future__ import annotations

import math
from datetime import UTC, datetime

import pytest

from winter_fleet.hub.domain.config.changes import ChangeContext, Door
from winter_fleet.hub.domain.config.errors import ConfigFieldError
from winter_fleet.hub.domain.config.forges import (
    DEFAULT_ATTEMPT_TIMEOUT_SECONDS,
    DEFAULT_RETRY_DELAYS_SECONDS,
    ConfiguredForge,
    ForgeEdit,
    ForgeFields,
)

_AT = datetime(2026, 12, 13, tzinfo=UTC)
_CTX = ChangeContext(actor="alice", door=Door.API)
_API = "https://api.github.com"


def _forge(fields: ForgeFields | None = None) -> ConfiguredForge:
    record, _ = ConfiguredForge.new("github", None, "github", fields or ForgeFields(_API, None), _CTX, at=_AT)
    return record


def test_null_fields_read_todays_defaults() -> None:
    fields = _forge().fields

    assert (fields.attempt_timeout_seconds, fields.retry_delays_seconds) == (None, None)
    assert fields.effective_attempt_timeout_seconds() == DEFAULT_ATTEMPT_TIMEOUT_SECONDS == 30.0
    assert fields.effective_retry_delays_seconds() == DEFAULT_RETRY_DELAYS_SECONDS == (1.0, 3.0)


def test_set_fields_are_read_as_set_and_an_empty_wait_list_is_not_the_default() -> None:
    fields = _forge(ForgeFields(_API, None, attempt_timeout_seconds=12, retry_delays_seconds=())).fields

    assert fields.effective_attempt_timeout_seconds() == 12.0
    assert fields.effective_retry_delays_seconds() == ()


_OUT_OF_RANGE: list[tuple[str, ForgeEdit]] = [
    ("attempt_timeout_seconds", ForgeEdit(attempt_timeout_seconds=0.0)),
    ("attempt_timeout_seconds", ForgeEdit(attempt_timeout_seconds=-1.0)),
    ("attempt_timeout_seconds", ForgeEdit(attempt_timeout_seconds=math.inf)),
    ("attempt_timeout_seconds", ForgeEdit(attempt_timeout_seconds=math.nan)),
    ("retry_delays_seconds", ForgeEdit(retry_delays_seconds=(1.0, -0.5))),
    ("retry_delays_seconds", ForgeEdit(retry_delays_seconds=(math.inf,))),
    ("retry_delays_seconds", ForgeEdit(retry_delays_seconds=(math.nan,))),
    ("retry_delays_seconds", ForgeEdit(retry_delays_seconds=(1.0,) * 6)),
]
_IDS = ["zero", "negative", "infinite", "nan", "negative-wait", "infinite-wait", "nan-wait", "six-waits"]


@pytest.mark.parametrize(("field", "edit"), _OUT_OF_RANGE, ids=_IDS)
def test_an_edit_out_of_range_is_refused_naming_its_field(field: str, edit: ForgeEdit) -> None:
    with pytest.raises(ConfigFieldError) as raised:
        _forge().edit(edit, _CTX, if_match=None, at=_AT)

    assert raised.value.field == field


@pytest.mark.parametrize(("field", "edit"), _OUT_OF_RANGE, ids=_IDS)
def test_a_create_out_of_range_is_refused_naming_its_field(field: str, edit: ForgeEdit) -> None:
    timeout = edit.attempt_timeout_seconds if isinstance(edit.attempt_timeout_seconds, float) else None
    delays = edit.retry_delays_seconds if isinstance(edit.retry_delays_seconds, tuple) else None

    with pytest.raises(ConfigFieldError) as raised:
        _forge(ForgeFields(_API, None, attempt_timeout_seconds=timeout, retry_delays_seconds=delays))

    assert raised.value.field == field


def test_the_edges_of_the_range_are_accepted() -> None:
    edited = _forge().edit(
        ForgeEdit(attempt_timeout_seconds=0.001, retry_delays_seconds=(0.0,) * 5), _CTX, if_match=None, at=_AT
    )

    assert edited is not None
    assert edited[0].fields.retry_delays_seconds == (0.0,) * 5


def test_an_edit_of_either_field_moves_the_revision_and_lists_the_change() -> None:
    forge = _forge()

    timed = forge.edit(ForgeEdit(attempt_timeout_seconds=12.0), _CTX, if_match=None, at=_AT)
    waited = forge.edit(ForgeEdit(retry_delays_seconds=()), _CTX, if_match=None, at=_AT)

    assert timed is not None and waited is not None
    assert timed[0].revision == waited[0].revision == forge.revision + 1
    assert [(c.field, c.old, c.new) for c in timed[1].diff] == [("attempt_timeout_seconds", None, 12.0)]
    assert [(c.field, c.old, c.new) for c in waited[1].diff] == [("retry_delays_seconds", None, [])]


def test_an_explicit_none_clears_both_fields() -> None:
    forge = _forge(ForgeFields(_API, None, attempt_timeout_seconds=12.0, retry_delays_seconds=(2.0, 5.0)))

    edited = forge.edit(ForgeEdit(attempt_timeout_seconds=None, retry_delays_seconds=None), _CTX, if_match=None, at=_AT)

    assert edited is not None
    assert (edited[0].fields.attempt_timeout_seconds, edited[0].fields.retry_delays_seconds) == (None, None)
    assert edited[0].revision == forge.revision + 1


def test_an_edit_to_the_held_values_changes_nothing() -> None:
    forge = _forge(ForgeFields(_API, None, attempt_timeout_seconds=12.0, retry_delays_seconds=(2.0, 5.0)))

    assert (
        forge.edit(
            ForgeEdit(attempt_timeout_seconds=12.0, retry_delays_seconds=(2.0, 5.0)), _CTX, if_match=None, at=_AT
        )
        is None
    )

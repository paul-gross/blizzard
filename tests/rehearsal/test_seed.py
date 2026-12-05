"""Pins for selecting and checking the rehearsal's seeded rows."""

import pytest

from tests.rehearsal.journey import HUB_SEED_TABLES, RUNNER_SEED_TABLES, missing_seed_tables, new_seed_rows

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("table", (*HUB_SEED_TABLES, *RUNNER_SEED_TABLES))
def test_each_required_table_is_named_when_empty(table: str) -> None:
    assert missing_seed_tables({table: {}}, (table,)) == [table]
    assert missing_seed_tables({table: {"key": {"id": "1"}}}, (table,)) == []


def test_only_rows_added_by_the_seed_are_held() -> None:
    before = {"settings": {"old": {"value": "1"}}, "chunks": {}}
    after = {"settings": {"old": {"value": "2"}}, "chunks": {"new": {"id": "new"}}}
    assert new_seed_rows(after, before) == {"chunks": {"new": {"id": "new"}}}

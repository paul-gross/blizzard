"""Pins for selecting and checking the rehearsal's seeded rows."""

import pytest

from tests.rehearsal.comparison import row_losses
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


def test_runner_registration_is_required_and_its_loss_is_reported() -> None:
    assert missing_seed_tables({}, HUB_SEED_TABLES).count("runner_registrations") == 1
    before = {"runner_registrations": {"existing": {"runner_id": "existing"}}}
    after = {"runner_registrations": {**before["runner_registrations"], "seed": {"runner_id": "seed"}}}
    held = new_seed_rows(after, before)
    assert held == {"runner_registrations": {"seed": {"runner_id": "seed"}}}
    assert row_losses(held, {"runner_registrations": {}}) == ["table runner_registrations: row seed gone"]

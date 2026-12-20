"""Which reported versions the hub's old-form seam answers with the 0.5 form (unit tier)."""

from __future__ import annotations

import pytest

from winter_fleet.hub.api.runner_old_form import serves_old_form


@pytest.mark.parametrize("version", ["0.5.0", "0.5.12", "0.4.9", "0.5.0rc1", "0.1", "0.5.99.dev2"])
def test_a_line_below_0_6_is_served_the_old_form(version: str) -> None:
    assert serves_old_form(version) is True


@pytest.mark.parametrize("version", ["0.6.0", "0.6.0rc1", "0.6.0.dev4", "0.6", "0.7.1", "1.0.0"])
def test_0_6_and_above_is_served_the_published_form_whatever_its_pre_release_tag(version: str) -> None:
    assert serves_old_form(version) is False


@pytest.mark.parametrize("version", [None, "", "not-a-version", "0.five"])
def test_no_version_or_one_that_does_not_parse_is_served_the_published_form(version: str | None) -> None:
    assert serves_old_form(version) is False

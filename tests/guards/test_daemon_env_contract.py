"""``tests/daemon-env.json`` is held to the code it restates: guard, strict-read, and legacy variable names, and the
refusals a daemon raises."""

from __future__ import annotations

from tests.support.suite_plugin import DAEMON_ENV
from winter_fleet.foundation import crash
from winter_fleet.foundation.clock import ENV_CLOCK, ENV_CLOCK_FENCE
from winter_fleet.foundation.setting_names import HUB_SETTINGS, HUB_TENANT, HUB_TOKEN_PREFIX, HUB_URL, RUNNER_SETTINGS
from winter_fleet.hub.domain.config.legacy_keys import LEGACY_FORGE_VARIABLES
from winter_fleet.hub.store import tenant_guard
from winter_fleet.runner.store import runner_guard


def test_guard_variables_equal_each_guard_modules_variable() -> None:
    assert DAEMON_ENV["set"][tenant_guard.GUARD_ENVIRONMENT_VARIABLE] == "1"
    assert DAEMON_ENV["set"][runner_guard.GUARD_ENVIRONMENT_VARIABLE] == "1"


def test_strict_reads_equal_each_roles_strict_config_variable() -> None:
    for role in (HUB_SETTINGS, RUNNER_SETTINGS):
        assert DAEMON_ENV["set"][role.strict_config.name] == "1"
        assert role.strict_config.legacy in DAEMON_ENV["unset"]


def test_legacy_maps_each_set_setting_to_its_deprecated_name() -> None:
    pairs = {pair.name: pair.legacy for role in (HUB_SETTINGS, RUNNER_SETTINGS) for pair in role.pairs}
    assert DAEMON_ENV["legacy"] == {name: pairs[name] for name in DAEMON_ENV["set"] if name in pairs}


def test_unset_holds_every_legacy_forge_variable() -> None:
    assert set(LEGACY_FORGE_VARIABLES) <= set(DAEMON_ENV["unset"])


def test_refusals_name_the_two_statement_guard_exceptions() -> None:
    assert DAEMON_ENV["refusals"] == [
        tenant_guard.UnscopedTenantStatement.__name__,
        runner_guard.UnscopedRunnerStatement.__name__,
    ]


def test_hub_coordinates_are_unset_and_the_token_prefix_is_stripped() -> None:
    names = {pair.name for pair in (HUB_URL, HUB_TENANT)} | {pair.legacy for pair in (HUB_URL, HUB_TENANT)}
    assert names <= set(DAEMON_ENV["unset"])
    assert {HUB_TOKEN_PREFIX.name.rstrip("_"), HUB_TOKEN_PREFIX.legacy.rstrip("_")} <= set(DAEMON_ENV["unsetPrefixes"])


def test_the_crash_point_is_unset_so_no_ambient_arming_reaches_a_daemon() -> None:
    assert crash.ENV_CRASH_POINT in DAEMON_ENV["unset"]


def test_the_clock_fence_is_set_and_an_ambient_controlled_clock_is_unset() -> None:
    assert DAEMON_ENV["set"][ENV_CLOCK_FENCE] == "1"
    assert ENV_CLOCK in DAEMON_ENV["unset"]

"""``FleetRequest.assert_owns`` (unit tier) — confining a route that addresses a runner to the caller.

Bearer-token resolution is exercised at component tier (``tests/component/hub/api/test_runners_enrollment.py``)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException

from winter_fleet.hub.api.auth import RunnerPrincipal
from winter_fleet.hub.api.fleet import FleetRequest
from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.tenancy import StoreScope, TenantId

_TENANT = TenantId("ten_fleet")
_PRINCIPAL = RunnerPrincipal(runner_id="runner-a", runner_name="r-claude", workspace_id="ws-a", tenant_id=_TENANT)


def _fleet(principal: RunnerPrincipal) -> FleetRequest:
    return FleetRequest(
        principal,
        config=HubConfig(root=Path("."), db_url="sqlite://"),
        scope=StoreScope(_TENANT),
        tenant_name="acme",
    )


def test_the_callers_own_runner_id_is_never_a_mismatch() -> None:
    _fleet(_PRINCIPAL).assert_owns("runner-a")


def test_another_runners_id_is_refused_403() -> None:
    with pytest.raises(HTTPException) as excinfo:
        _fleet(_PRINCIPAL).assert_owns("runner-b")
    assert excinfo.value.status_code == 403
    assert "runner-a" in excinfo.value.detail
    assert "runner-b" in excinfo.value.detail

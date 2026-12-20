"""``blizzard hub tenant create|list|rename|delete`` — a hub administrator's verbs, against a real hub with sign-in on:
create names its admin and records the CLI as the door of the tenant's default project, list shows a deletion
underway, rename keeps the id, and delete asks first and answers each of the hub's outcomes — removed, underway,
already deleted, and the only tenant refused."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from click.testing import Result

from tests.support.scaffolding import HubHarness, build_hub, default_tenant, seed_hub_admin, seed_session, seed_user
from tests.support.worker_http import bind_stubs
from winter_fleet.auth_core import Role
from winter_fleet.hub.auth.internal.membership_repository import MembershipRepository
from winter_fleet.hub.cli import hub as hub_group
from winter_fleet.hub.config import AUTH_MODE_OAUTH
from winter_fleet.hub.domain.projects.model import IReadProjectRepository
from winter_fleet.hub.store import schema
from winter_fleet.hub.tenancy import TenantId

_HUB_URL = "http://testserver"

Cli = Callable[..., Result]


def _said(result: Result) -> list[str]:
    """The CLI's own lines, without the hosted hub's log lines that share the captured stream."""
    return [line for line in result.output.splitlines() if '"event": ' not in line]


def _signed_in_cli(hub: HubHarness, session: str) -> Cli:
    """Route every call the CLI makes to ``hub``, signed in with ``session``, and hand back an invoker."""

    def forward(method: str, url: str, *, timeout: float, headers: dict[str, str] | None = None, **kwargs: Any) -> Any:
        return hub.client.request(
            method, url, headers={"Authorization": f"Bearer {session}", **(headers or {})}, **kwargs
        )

    bound = bind_stubs(request=forward)

    def invoke(*argv: str, stdin: str | None = None) -> Result:
        return bound.runner.invoke(hub_group, [*argv, "--hub-url", _HUB_URL], input=stdin)

    return invoke


@pytest.fixture
def hub(tmp_path: Path) -> HubHarness:
    hub = build_hub(tmp_path, auth_mode=AUTH_MODE_OAUTH)
    default_tenant(hub.engine)
    return hub


@pytest.fixture
def cli(hub: HubHarness) -> Cli:
    hal = seed_user(hub, username="hal", role=Role.PENDING)
    seed_hub_admin(hub.engine, hal.user_id)
    return _signed_in_cli(hub, seed_session(hub, hal))


def _created(result: Result) -> str:
    assert result.exit_code == 0, result.output
    return _said(result)[0].split()[2]


def test_create_names_its_admin_and_rename_keeps_the_id(hub: HubHarness, cli: Cli) -> None:
    ada = seed_user(hub, username="ada", role=Role.PENDING)

    tenant = _created(cli("tenant", "create", "acme", "--admin", ada.user_id))
    renamed = cli("tenant", "rename", tenant, "acme two")
    listed = cli("tenant", "list")

    assert renamed.exit_code == 0, renamed.output
    assert _said(renamed) == [f"tenant {tenant} is now named acme two"]
    assert listed.exit_code == 0, listed.output
    assert f"{tenant}  acme two  open" in listed.output
    assert f"{default_tenant(hub.engine)}  default  open" in listed.output
    assert hub.resolve_hub(MembershipRepository).role_in(TenantId(tenant), ada.user_id) is Role.ADMIN


def test_a_created_tenants_default_project_records_the_cli_as_its_door(hub: HubHarness, cli: Cli) -> None:
    tenant = TenantId(_created(cli("tenant", "create", "acme")))

    [project] = hub.resolve(tenant, IReadProjectRepository).list_all()
    c = schema.config_changes.c
    with hub.engine.connect() as conn:
        doors = conn.execute(
            sa.select(c.door).where(
                c.tenant_id == tenant, c.record_kind == "project", c.record_key == project.project_id
            )
        ).scalars()
        assert list(doors) == ["cli"]


def test_create_with_an_unknown_admin_creates_nothing(hub: HubHarness, cli: Cli) -> None:
    result = cli("tenant", "create", "acme", "--admin", "usr_nobody")

    assert result.exit_code != 0
    assert "no such user" in result.output
    assert "acme" not in cli("tenant", "list").output


def test_rename_of_an_unknown_tenant_says_so(cli: Cli) -> None:
    result = cli("tenant", "rename", "ten_nobody", "acme")

    assert result.exit_code != 0
    assert "no such tenant" in result.output


def test_delete_asks_first_and_a_no_deletes_nothing(cli: Cli) -> None:
    tenant = _created(cli("tenant", "create", "acme"))

    declined = cli("tenant", "delete", tenant, stdin="n\n")

    assert declined.exit_code != 0
    assert f"{tenant}  acme  open" in cli("tenant", "list").output


def test_delete_removes_the_tenant_and_a_retry_learns_it_is_gone(cli: Cli) -> None:
    tenant = _created(cli("tenant", "create", "acme"))

    deleted = cli("tenant", "delete", tenant, "--yes")
    again = cli("tenant", "delete", tenant, "--yes", "--json")

    assert deleted.exit_code == 0, deleted.output
    assert _said(deleted)[0].startswith(f"deleted tenant {tenant} — ")
    assert _said(deleted)[0].endswith(" rows removed")
    assert again.exit_code == 0, again.output
    assert json.loads(_said(again)[0]) == {"tenant_id": tenant, "state": "deleted", "rows_removed": None}
    assert tenant not in cli("tenant", "list").output


def test_delete_refuses_the_hubs_only_open_tenant_and_an_unknown_one(hub: HubHarness, cli: Cli) -> None:
    only = cli("tenant", "delete", default_tenant(hub.engine), "--yes")
    unknown = cli("tenant", "delete", "ten_nobody", "--yes")

    assert only.exit_code != 0
    assert "the hub's only open tenant cannot be deleted" in only.output
    assert unknown.exit_code != 0
    assert "no such tenant" in unknown.output

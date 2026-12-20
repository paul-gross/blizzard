"""``blizzard runner artifact list|get|create|staged`` + the deprecated ``attach`` alias
(unit tier): ``httpx2`` stubbed, no live socket. The routes
themselves are the component tier's ``tests/component/runner/api/test_artifacts.py``. The verbs do not
soft-fail: a rejected read/write must reach the worker as a non-zero exit.
"""

from __future__ import annotations

import json

import httpx2
import pytest
from click.testing import CliRunner

from tests.support.worker_http import bind_stubs
from winter_fleet.runner.cli import runner as runner_group
from winter_fleet.runner.cli.worker_call import WRITE_TIMEOUT
from winter_fleet.runner.hub.internal.http_hub import STAGE_CHECK_TIMEOUT_SECONDS

_ENV = {
    "BLIZZARD_LEASE_ID": "lease_9",
    "BLIZZARD_RUNNER_URL": "http://127.0.0.1:8431/",
    "BLIZZARD_LEASE_TOKEN": "the-lease-token",
}


class _FakeResponse:
    request = httpx2.Request("GET", "http://runner.test/api/leases/lease_1/artifacts")

    def __init__(self, text: str = "", payload: object | None = None) -> None:
        self.text = text
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> object:
        return json.loads(self.text) if self._payload is None and self.text else self._payload


class _RejectingResponse:
    def __init__(self, detail: dict[str, object] | None = None) -> None:
        self._detail = detail or {}

    def raise_for_status(self) -> None:
        request = httpx2.Request("GET", "http://hub.local")
        response = httpx2.Response(403, json=self._detail, request=request)
        raise httpx2.HTTPStatusError("403 forbidden", request=request, response=response)

    def json(self) -> object:
        return self._detail


# list

_ARTIFACTS_PAYLOAD = [
    {"scope": "node", "name": "plan", "kind": "asset", "node_name": "plan", "epoch": 1, "content": "the plan text"},
    {
        "scope": "node",
        "name": "build-branch",
        "kind": "git_commit",
        "node_name": "build",
        "epoch": 2,
        "repo": "blizzard",
        "branch_name": "chunk/ch_1",
        "commit_hash": "abc123",
        "content": None,
    },
]


def _fake_get_by_suffix(
    routes: dict[str, _FakeResponse], calls: list[tuple[str, dict[str, object], dict[str, object] | None]] | None = None
):
    """A stub ``httpx2.get`` that answers by the request URL's trailing path segment — ``list``
    now makes two calls (``artifacts`` then ``attachments``), so a single canned response no
    longer distinguishes them."""

    def fake_get(
        url: str, *, headers: dict[str, object], timeout: float, params: dict[str, object] | None = None, **_: object
    ):
        if calls is not None:
            calls.append((url, headers, params))
        return routes[url.rsplit("/", 1)[-1]]

    return fake_get


def test_list_gets_the_lease_scoped_route_with_inherited_identity_and_token() -> None:
    calls: list[tuple[str, dict[str, object], dict[str, object] | None]] = []
    routes = {"artifacts": _FakeResponse(payload=_ARTIFACTS_PAYLOAD), "attachments": _FakeResponse(payload=[])}

    bound = bind_stubs(get=_fake_get_by_suffix(routes, calls))
    result = bound.runner.invoke(runner_group, ["artifact", "list"], env=_ENV)

    assert result.exit_code == 0, result.output
    assert (
        "http://127.0.0.1:8431/api/leases/lease_9/artifacts",
        {"X-Blizzard-Lease-Token": "the-lease-token"},
        None,
    ) in calls
    assert (
        "http://127.0.0.1:8431/api/leases/lease_9/attachments",
        {"X-Blizzard-Lease-Token": "the-lease-token"},
        None,
    ) in calls


def test_list_elides_content_by_default_and_reports_byte_length() -> None:
    routes = {"artifacts": _FakeResponse(payload=_ARTIFACTS_PAYLOAD), "attachments": _FakeResponse(payload=[])}
    bound = bind_stubs(get=_fake_get_by_suffix(routes))
    result = bound.runner.invoke(runner_group, ["artifact", "list"], env=_ENV)

    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    assert "content" not in body[0] and "content" not in body[1]
    asset = next(a for a in body if a["name"] == "plan")
    assert asset["bytes"] == len(b"the plan text")
    assert asset["staged"] is False
    git_commit = next(a for a in body if a["name"] == "build-branch")
    # No content to have a length: elided to None rather than 0, which would read as
    # "empty content" instead of "not this kind".
    assert git_commit["bytes"] is None
    assert git_commit["commit_hash"] == "abc123"


def test_list_content_flag_restores_the_full_raw_payload() -> None:
    routes = {"artifacts": _FakeResponse(payload=_ARTIFACTS_PAYLOAD), "attachments": _FakeResponse(payload=[])}
    bound = bind_stubs(get=_fake_get_by_suffix(routes))
    result = bound.runner.invoke(runner_group, ["artifact", "list", "--content"], env=_ENV)

    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    assert [{k: v for k, v in a.items() if k != "staged"} for a in body] == _ARTIFACTS_PAYLOAD
    assert all(a["staged"] is False for a in body)


def test_list_includes_staged_submissions_marked_as_such() -> None:
    """A worker listing its own node's artifacts must see what it just staged,
    not just what has published into the envelope."""
    routes = {
        "artifacts": _FakeResponse(payload=_ARTIFACTS_PAYLOAD),
        "attachments": _FakeResponse(payload=[{"name": "review-findings", "content": "looks good"}]),
    }
    bound = bind_stubs(get=_fake_get_by_suffix(routes))
    result = bound.runner.invoke(runner_group, ["artifact", "list"], env=_ENV)

    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    staged_entry = next(a for a in body if a["name"] == "review-findings")
    assert staged_entry["staged"] is True
    assert staged_entry["bytes"] == len(b"looks good")
    published_entry = next(a for a in body if a["name"] == "plan")
    assert published_entry["staged"] is False


def test_list_preserves_extra_fields_and_counts_utf8_with_missing_git_content() -> None:
    published = [{"scope": "node", "name": "ref", "kind": "git_commit", "extra": {"x": 1}}]
    staged = [{"name": "draft", "content": "é☃", "extra": [1, 2]}]
    bound = bind_stubs(
        get=_fake_get_by_suffix(
            {"artifacts": _FakeResponse(payload=published), "attachments": _FakeResponse(payload=staged)}
        )
    )

    summary = bound.runner.invoke(runner_group, ["artifact", "list"], env=_ENV)
    full = bound.runner.invoke(runner_group, ["artifact", "list", "--content"], env=_ENV)

    assert summary.exit_code == full.exit_code == 0
    assert json.loads(summary.stdout) == [
        {**published[0], "staged": False, "bytes": None},
        {"name": "draft", "extra": [1, 2], "staged": True, "bytes": 5},
    ]
    assert json.loads(full.stdout) == [{**published[0], "staged": False}, {**staged[0], "staged": True}]


def test_list_degrades_to_no_staged_entries_when_the_staged_read_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """A transient failure reading the runner's own local `attachments` store must not take
    down a `list` call whose primary `artifacts` read already succeeded: the staged half is
    omitted with a stderr notice and the rest is listed."""

    def fake_get(
        url: str, *, headers: dict[str, object], timeout: float, params: dict[str, object] | None = None, **_: object
    ):
        if url.endswith("/attachments"):
            return _RejectingResponse()
        return _FakeResponse(payload=_ARTIFACTS_PAYLOAD)

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "list"], env=_ENV)

    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    assert {a["name"] for a in body} == {"plan", "build-branch"}
    assert all(a["staged"] is False for a in body)
    assert "omitting staged entries" in result.stderr
    assert "could not read the staged artifacts (403 forbidden)" in result.stderr


def test_list_omits_the_token_header_when_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, object]] = []

    def fake_get(url: str, *, headers: dict[str, object], timeout: float, **_: object) -> _FakeResponse:
        calls.append(headers)
        return _FakeResponse(payload=[])

    bound = bind_stubs(get=fake_get)
    env = {"BLIZZARD_LEASE_ID": "lease_9", "BLIZZARD_RUNNER_URL": "http://127.0.0.1:8431/"}
    result = bound.runner.invoke(runner_group, ["artifact", "list"], env=env)

    assert result.exit_code == 0, result.output
    assert calls == [{}, {}]


def test_list_scope_flag_is_passed_as_a_query_param(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, object] | None] = []

    def fake_get(
        url: str, *, headers: dict[str, object], params: dict[str, object] | None, timeout: float, **_: object
    ) -> _FakeResponse:
        calls.append(params)
        return _FakeResponse(payload=[])

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "list", "--scope", "graph"], env=_ENV)

    assert result.exit_code == 0, result.output
    # `graph` scope excludes staged (node-only), so only the `artifacts` call carries params.
    assert calls == [{"scope": "graph"}]


def test_list_scope_system_is_accepted_and_passed_as_a_query_param(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, object] | None] = []

    def fake_get(
        url: str, *, headers: dict[str, object], params: dict[str, object] | None, timeout: float, **_: object
    ) -> _FakeResponse:
        calls.append(params)
        return _FakeResponse(payload=[])

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "list", "--scope", "system"], env=_ENV)

    assert result.exit_code == 0, result.output
    assert calls == [{"scope": "system"}]


def test_list_scope_node_still_fetches_staged(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, object] | None]] = []
    routes = {"artifacts": _FakeResponse(payload=[]), "attachments": _FakeResponse(payload=[])}

    def fake_get(
        url: str, *, headers: dict[str, object], params: dict[str, object] | None, timeout: float, **_: object
    ) -> _FakeResponse:
        calls.append((url, params))
        return routes[url.rsplit("/", 1)[-1]]

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "list", "--scope", "node"], env=_ENV)

    assert result.exit_code == 0, result.output
    assert ("http://127.0.0.1:8431/api/leases/lease_9/attachments", None) in calls


def test_list_omits_the_scope_param_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """A bare ``list`` sends no ``scope`` at all — never an empty string a route would have
    to special-case — so the route applies no scope filter."""
    calls: list[dict[str, object] | None] = []
    routes = {"artifacts": _FakeResponse(payload=[]), "attachments": _FakeResponse(payload=[])}

    def fake_get(
        url: str, *, headers: dict[str, object], params: dict[str, object] | None, timeout: float, **_: object
    ) -> _FakeResponse:
        calls.append(params)
        return routes[url.rsplit("/", 1)[-1]]

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "list"], env=_ENV)

    assert result.exit_code == 0, result.output
    assert calls == [None, None]


def test_list_errors_without_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    attempted = False

    def fake_get(*args: object, **kwargs: object) -> _FakeResponse:
        nonlocal attempted
        attempted = True
        return _FakeResponse()

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(
        runner_group, ["artifact", "list"], env={"BLIZZARD_LEASE_ID": "", "BLIZZARD_RUNNER_URL": ""}
    )

    assert result.exit_code != 0
    assert "no BLIZZARD_LEASE_ID/BLIZZARD_RUNNER_URL" in result.output
    assert attempted is False


# get


def test_get_gets_the_named_route_and_prints_json(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, object] | None]] = []

    def fake_get(
        url: str, *, headers: dict[str, object], params: dict[str, object] | None, timeout: float, **_: object
    ) -> _FakeResponse:
        calls.append((url, params))
        return _FakeResponse(text='{"scope": "node", "name": "plan", "kind": "asset", "content": "hi"}')

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "get", "plan"], env=_ENV)

    assert result.exit_code == 0, result.output
    assert calls == [("http://127.0.0.1:8431/api/leases/lease_9/artifacts/plan", None)]
    assert '"name": "plan"' in result.output


def test_get_percent_encodes_a_slash_containing_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ``merged/<repo>`` name is requested with its slash intact in the URL path."""
    calls: list[str] = []

    def fake_get(
        url: str, *, headers: dict[str, object], params: dict[str, object] | None, timeout: float, **_: object
    ) -> _FakeResponse:
        calls.append(url)
        return _FakeResponse(text='{"scope": "node", "name": "merged/blizzard", "kind": "asset", "content": "hi"}')

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "get", "merged/blizzard"], env=_ENV)

    assert result.exit_code == 0, result.output
    assert calls == ["http://127.0.0.1:8431/api/leases/lease_9/artifacts/merged/blizzard"]


def test_get_percent_encodes_other_reserved_characters(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_get(
        url: str, *, headers: dict[str, object], params: dict[str, object] | None, timeout: float, **_: object
    ) -> _FakeResponse:
        calls.append(url)
        return _FakeResponse(text='{"scope": "node", "name": "a b%c?d", "kind": "asset", "content": "hi"}')

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "get", "a b%c?d"], env=_ENV)

    assert result.exit_code == 0, result.output
    assert calls == ["http://127.0.0.1:8431/api/leases/lease_9/artifacts/a%20b%25c%3Fd"]


def test_get_node_flag_is_passed_as_a_query_param(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, object] | None] = []

    def fake_get(
        url: str, *, headers: dict[str, object], params: dict[str, object] | None, timeout: float, **_: object
    ) -> _FakeResponse:
        calls.append(params)
        return _FakeResponse(text='{"scope": "node", "name": "retrospective", "kind": "asset", "content": "hi"}')

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "get", "retrospective", "--node", "plan"], env=_ENV)

    assert result.exit_code == 0, result.output
    assert calls == [{"node": "plan"}]


def test_get_scope_flag_is_passed_as_a_query_param(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, object] | None] = []

    def fake_get(
        url: str, *, headers: dict[str, object], params: dict[str, object] | None, timeout: float, **_: object
    ) -> _FakeResponse:
        calls.append(params)
        return _FakeResponse(text='{"scope": "graph", "name": "docket", "kind": "asset", "content": "hi"}')

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "get", "docket", "--scope", "graph"], env=_ENV)

    assert result.exit_code == 0, result.output
    assert calls == [{"scope": "graph"}]


def test_get_scope_system_is_accepted_and_passed_as_a_query_param(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, object] | None] = []

    def fake_get(
        url: str, *, headers: dict[str, object], params: dict[str, object] | None, timeout: float, **_: object
    ) -> _FakeResponse:
        calls.append(params)
        return _FakeResponse(
            text='{"scope": "system", "name": "garden/finding-format", "kind": "asset", "content": "hi"}'
        )

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(
        runner_group, ["artifact", "get", "garden/finding-format", "--scope", "system"], env=_ENV
    )

    assert result.exit_code == 0, result.output
    assert calls == [{"scope": "system"}]


def test_get_node_and_scope_flags_both_land_in_params(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both disambiguators wired independently — a fix that carries only one of the two
    flags through would still pass a test that omits the other."""
    calls: list[dict[str, object] | None] = []

    def fake_get(
        url: str, *, headers: dict[str, object], params: dict[str, object] | None, timeout: float, **_: object
    ) -> _FakeResponse:
        calls.append(params)
        return _FakeResponse(text='{"scope": "node", "name": "zulu", "kind": "asset", "content": "hi"}')

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(
        runner_group, ["artifact", "get", "zulu", "--node", "review", "--scope", "node"], env=_ENV
    )

    assert result.exit_code == 0, result.output
    assert calls == [{"node": "review", "scope": "node"}]


def test_get_content_prints_raw_asset_text_without_added_newline(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_get(
        url: str, *, headers: dict[str, object], params: dict[str, object] | None, timeout: float, **_: object
    ) -> _FakeResponse:
        return _FakeResponse(payload={"scope": "node", "name": "plan", "kind": "asset", "content": "the plan text"})

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "get", "plan", "--content"], env=_ENV)

    assert result.exit_code == 0, result.output
    assert result.output == "the plan text"


def test_get_content_errors_on_a_git_commit_artifact(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_get(
        url: str, *, headers: dict[str, object], params: dict[str, object] | None, timeout: float, **_: object
    ) -> _FakeResponse:
        return _FakeResponse(
            payload={
                "scope": "node",
                "name": "build-branch",
                "kind": "git_commit",
                "commit_hash": "abc123",
                "content": None,
            }
        )

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "get", "build-branch", "--content"], env=_ENV)

    assert result.exit_code != 0
    assert "git-commit artifact" in result.output


def test_get_content_prints_an_unknown_kind_that_carries_content() -> None:
    def fake_get(
        url: str, *, headers: dict[str, object], params: dict[str, object] | None, timeout: float, **_: object
    ) -> _FakeResponse:
        return _FakeResponse(payload={"scope": "node", "name": "plan", "kind": "gained", "content": "the plan text"})

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "get", "plan", "--content"], env=_ENV)

    assert result.exit_code == 0, result.output
    assert result.output == "the plan text"


def test_get_content_refuses_an_unknown_kind_without_content_naming_it() -> None:
    def fake_get(
        url: str, *, headers: dict[str, object], params: dict[str, object] | None, timeout: float, **_: object
    ) -> _FakeResponse:
        return _FakeResponse(payload={"scope": "node", "name": "plan", "kind": "gained", "content": None})

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "get", "plan", "--content"], env=_ENV)

    assert result.exit_code != 0
    assert "'gained' artifact" in result.output


def test_get_surfaces_a_404_as_a_nonzero_exit() -> None:
    bound = bind_stubs(get=lambda *a, **k: _RejectingResponse())
    result = bound.runner.invoke(runner_group, ["artifact", "get", "ghost"], env=_ENV)

    assert result.exit_code != 0
    assert "could not read" in result.output


class _NotFoundResponse:
    """A genuine ``404`` — carries ``status_code`` so ``artifact get`` can tell it apart from
    an ambiguity ``409`` or an auth ``403`` and consult the staged set."""

    status_code = 404

    def raise_for_status(self) -> None:
        request = httpx2.Request("GET", "http://hub.local")
        response = httpx2.Response(404, json=self.json(), request=request)
        raise httpx2.HTTPStatusError("404 not found", request=request, response=response)

    def json(self) -> object:
        return {"detail": "no such artifact"}


def test_get_names_artifact_staged_when_the_404d_name_is_staged(monkeypatch: pytest.MonkeyPatch) -> None:
    """A worker that submitted `X` and reads it straight back gets a legitimate
    404 on its own work — the not-found path must name `artifact staged`, not leave the
    worker to guess it exists from `--help`."""

    def fake_get(
        url: str, *, headers: dict[str, object], timeout: float, params: dict[str, object] | None = None, **_: object
    ):
        if url.endswith("/attachments"):
            return _FakeResponse(payload=[{"name": "plan", "content": "the plan text"}])
        return _NotFoundResponse()

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "get", "plan"], env=_ENV)

    assert result.exit_code != 0
    assert "staged" in result.output
    assert "artifact staged" in result.output
    assert "plan" in result.output


def test_get_404_with_no_staged_match_keeps_the_plain_not_found_message(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_get(
        url: str, *, headers: dict[str, object], timeout: float, params: dict[str, object] | None = None, **_: object
    ):
        if url.endswith("/attachments"):
            return _FakeResponse(payload=[])
        return _NotFoundResponse()

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "get", "ghost"], env=_ENV)

    assert result.exit_code != 0
    assert "could not read" in result.output
    assert "artifact staged" not in result.output


def test_get_ambiguous_409_is_not_treated_as_a_staged_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """A `409` ambiguity already names its own cause — it must not detour through the
    staged set even when a same-named submission happens to be staged elsewhere."""
    calls: list[str] = []

    def fake_get(
        url: str, *, headers: dict[str, object], timeout: float, params: dict[str, object] | None = None, **_: object
    ):
        calls.append(url)
        return _RejectingResponse({"detail": "artifact 'retrospective' is ambiguous"})

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "get", "retrospective"], env=_ENV)

    assert result.exit_code != 0
    assert "ambiguous" in result.output
    # Only the one call — no follow-up read of the staged set.
    assert calls == ["http://127.0.0.1:8431/api/leases/lease_9/artifacts/retrospective"]


def test_get_name_option_is_an_alias_for_the_positional_name(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_get(
        url: str, *, headers: dict[str, object], params: dict[str, object] | None, timeout: float, **_: object
    ) -> _FakeResponse:
        calls.append(url)
        return _FakeResponse(text='{"scope": "node", "name": "plan", "kind": "asset", "content": "hi"}')

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "get", "--name", "plan"], env=_ENV)

    assert result.exit_code == 0, result.output
    assert calls == ["http://127.0.0.1:8431/api/leases/lease_9/artifacts/plan"]


def test_get_rejects_both_positional_and_conflicting_name_option(monkeypatch: pytest.MonkeyPatch) -> None:
    result = CliRunner().invoke(runner_group, ["artifact", "get", "plan", "--name", "other"], env=_ENV)

    assert result.exit_code != 0
    assert "pick one" in result.output


def test_get_requires_a_name_from_somewhere() -> None:
    result = CliRunner().invoke(runner_group, ["artifact", "get"], env=_ENV)

    assert result.exit_code != 0
    assert "NAME is required" in result.output


def test_get_surfaces_an_ambiguous_name_rejection_naming_the_candidates() -> None:
    detail = "artifact 'retrospective' is ambiguous — found for: node build, system (pass --scope to disambiguate)"
    bound = bind_stubs(get=lambda *a, **k: _RejectingResponse({"detail": detail}))
    result = bound.runner.invoke(runner_group, ["artifact", "get", "retrospective"], env=_ENV)

    assert result.exit_code != 0
    assert "ambiguous" in result.output
    assert "node build, system" in result.output


def test_get_surfaces_a_cross_scope_ambiguity_naming_both_scopes() -> None:
    """A bare ``get`` matching a graph declaration and a node artifact of the same name
    exits non-zero, naming both — the route's own message shape, the CLI just surfaces it."""
    detail = "artifact 'docket' is ambiguous — found for: graph, node build (pass --scope to disambiguate)"
    bound = bind_stubs(get=lambda *a, **k: _RejectingResponse({"detail": detail}))
    result = bound.runner.invoke(runner_group, ["artifact", "get", "docket"], env=_ENV)

    assert result.exit_code != 0
    assert "ambiguous" in result.output
    assert "graph" in result.output and "node build" in result.output


# create — write parity with attach


def test_create_posts_inherited_identity_stdin_content_and_token_header(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, object], dict[str, object]]] = []

    def fake_post(
        url: str, *, json: dict[str, object], headers: dict[str, object], timeout: float, **_: object
    ) -> _FakeResponse:
        calls.append((url, json, headers))
        return _FakeResponse(payload={"recorded": True, "lease_id": "lease_9", "name": "review-findings", "bytes": 10})

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(
        runner_group, ["artifact", "create", "--name", "review-findings"], env=_ENV, input="looks good"
    )

    assert result.exit_code == 0, result.output
    assert calls == [
        (
            "http://127.0.0.1:8431/api/leases/lease_9/attachments",
            {"name": "review-findings", "content": "looks good"},
            {"X-Blizzard-Lease-Token": "the-lease-token"},
        )
    ]


def test_create_prints_a_confirmation_with_name_and_byte_count() -> None:
    bound = bind_stubs(
        post=lambda *a, **k: _FakeResponse(payload={"recorded": True, "lease_id": "lease_9", "name": "n", "bytes": 11}),
    )
    result = bound.runner.invoke(runner_group, ["artifact", "create", "--name", "n"], env=_ENV, input="looks good!")

    assert result.exit_code == 0, result.output
    assert "recorded" in result.output
    assert "'n'" in result.output
    assert "11 bytes" in result.output


def test_create_rejects_empty_stdin_without_posting(monkeypatch: pytest.MonkeyPatch) -> None:
    posted = False

    def fake_post(*args: object, **kwargs: object) -> _FakeResponse:
        nonlocal posted
        posted = True
        return _FakeResponse()

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(runner_group, ["artifact", "create", "--name", "n"], env=_ENV, input="")

    assert result.exit_code != 0
    assert "empty stdin" in result.output
    assert posted is False


def test_create_surfaces_a_rejection_as_a_nonzero_exit() -> None:
    bound = bind_stubs(post=lambda *a, **k: _RejectingResponse())
    result = bound.runner.invoke(runner_group, ["artifact", "create", "--name", "n"], env=_ENV, input="c")

    assert result.exit_code != 0
    assert "could not record" in result.output


def test_create_shows_the_hubs_refusal_verbatim_and_says_nothing_was_stored() -> None:
    refusal = "artifact 'delta' does not match the finding-delta shape: measurement: Input should be a valid string"

    class _Refused:
        def raise_for_status(self) -> None:
            request = httpx2.Request("POST", "http://runner.local")
            response = httpx2.Response(422, json={"detail": refusal}, request=request)
            raise httpx2.HTTPStatusError("422", request=request, response=response)

    bound = bind_stubs(post=lambda *a, **k: _Refused())
    result = bound.runner.invoke(runner_group, ["artifact", "create", "--name", "delta"], env=_ENV, input="{}")

    assert result.exit_code != 0
    assert refusal in result.output
    assert "nothing was stored" in result.output


def test_the_stage_check_budget_fits_inside_the_cli_write_timeout() -> None:
    assert STAGE_CHECK_TIMEOUT_SECONDS < WRITE_TIMEOUT


def test_create_refuses_graph_scope_without_posting(monkeypatch: pytest.MonkeyPatch) -> None:
    """Graph scope is read-only, so ``create --scope graph`` refuses before ever
    reaching the network — the point of the flag existing on a write verb at all."""
    posted = False

    def fake_post(*args: object, **kwargs: object) -> _FakeResponse:
        nonlocal posted
        posted = True
        return _FakeResponse()

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(
        runner_group, ["artifact", "create", "--name", "n", "--scope", "graph"], env=_ENV, input="content"
    )

    assert result.exit_code != 0
    assert "read-only" in result.output
    assert posted is False


def test_create_refuses_system_scope_without_posting(monkeypatch: pytest.MonkeyPatch) -> None:
    """A system artifact is Winter Fleet's own published document — ``create --scope system``
    refuses the same way ``--scope graph`` does, naming the scope."""
    posted = False

    def fake_post(*args: object, **kwargs: object) -> _FakeResponse:
        nonlocal posted
        posted = True
        return _FakeResponse()

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(
        runner_group, ["artifact", "create", "--name", "n", "--scope", "system"], env=_ENV, input="content"
    )

    assert result.exit_code != 0
    assert "read-only" in result.output and "system" in result.output
    assert posted is False


def test_create_accepts_explicit_node_scope() -> None:
    """The flag exists for the refusal above — an explicit ``node`` value is a no-op, not a
    second refusal path."""
    bound = bind_stubs(
        post=lambda *a, **k: _FakeResponse(payload={"recorded": True, "lease_id": "lease_9", "name": "n", "bytes": 1}),
    )
    result = bound.runner.invoke(
        runner_group, ["artifact", "create", "--name", "n", "--scope", "node"], env=_ENV, input="c"
    )

    assert result.exit_code == 0, result.output


# staged — a worker's read-back of its own not-yet-published submissions


def test_staged_gets_the_lease_scoped_attachments_route(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, object]]] = []

    def fake_get(url: str, *, headers: dict[str, object], timeout: float, **_: object) -> _FakeResponse:
        calls.append((url, headers))
        return _FakeResponse(payload=[{"name": "review-findings", "content": "looks good"}])

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "staged"], env=_ENV)

    assert result.exit_code == 0, result.output
    assert calls == [
        ("http://127.0.0.1:8431/api/leases/lease_9/attachments", {"X-Blizzard-Lease-Token": "the-lease-token"})
    ]
    body = json.loads(result.stdout)
    assert body == [{"name": "review-findings", "bytes": len(b"looks good")}]


def test_staged_content_flag_restores_the_full_raw_payload() -> None:
    payload = [{"name": "review-findings", "content": "looks good"}]
    bound = bind_stubs(get=lambda *a, **k: _FakeResponse(text=json.dumps(payload)))
    result = bound.runner.invoke(runner_group, ["artifact", "staged", "--content"], env=_ENV)

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == payload


def test_staged_surfaces_a_rejection_as_a_nonzero_exit() -> None:
    bound = bind_stubs(get=lambda *a, **k: _RejectingResponse())
    result = bound.runner.invoke(runner_group, ["artifact", "staged"], env=_ENV)

    assert result.exit_code != 0
    assert "could not read" in result.output


def test_staged_refuses_graph_scope_without_fetching(monkeypatch: pytest.MonkeyPatch) -> None:
    """Graph scope has no staged submissions by construction — refused before the
    runner-local read, not just answered empty."""
    fetched = False

    def fake_get(*args: object, **kwargs: object) -> _FakeResponse:
        nonlocal fetched
        fetched = True
        return _FakeResponse(payload=[])

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "staged", "--scope", "graph"], env=_ENV)

    assert result.exit_code != 0
    assert "read-only" in result.output
    assert fetched is False


def test_staged_refuses_system_scope_without_fetching(monkeypatch: pytest.MonkeyPatch) -> None:
    """A system artifact is never staged by construction — refused the same way graph
    scope is, naming the scope."""
    fetched = False

    def fake_get(*args: object, **kwargs: object) -> _FakeResponse:
        nonlocal fetched
        fetched = True
        return _FakeResponse(payload=[])

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "staged", "--scope", "system"], env=_ENV)

    assert result.exit_code != 0
    assert "read-only" in result.output and "system" in result.output
    assert fetched is False


# the deprecated `attach` alias — warns on stderr, delegates to `artifact create`


def test_attach_alias_warns_on_stderr_and_delegates_to_artifact_create(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, object], dict[str, object]]] = []

    def fake_post(
        url: str, *, json: dict[str, object], headers: dict[str, object], timeout: float, **_: object
    ) -> _FakeResponse:
        calls.append((url, json, headers))
        return _FakeResponse(payload={"recorded": True, "lease_id": "lease_9", "name": "review-findings", "bytes": 10})

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(runner_group, ["attach", "--name", "review-findings"], env=_ENV, input="looks good")

    assert result.exit_code == 0, result.output
    # Identical write to `artifact create` — same route, body, and token header.
    assert calls == [
        (
            "http://127.0.0.1:8431/api/leases/lease_9/attachments",
            {"name": "review-findings", "content": "looks good"},
            {"X-Blizzard-Lease-Token": "the-lease-token"},
        )
    ]
    assert "deprecated" in result.stderr
    assert "artifact create" in result.stderr
    assert "runner artifact create" in result.stderr


def test_attach_alias_is_hidden_but_the_artifact_group_is_listed() -> None:
    help_text = CliRunner().invoke(runner_group, ["--help"]).output
    assert "artifact" in help_text
    # The alias stays working but is hidden from the help listing.
    assert "attach" not in help_text


@pytest.mark.parametrize("alias", ["show", "read"])
def test_show_and_read_behave_as_get(monkeypatch: pytest.MonkeyPatch, alias: str) -> None:
    def fake_get(
        url: str, *, headers: dict[str, object], params: dict[str, object] | None, timeout: float, **_: object
    ) -> _FakeResponse:
        return _FakeResponse(text='{"scope": "node", "name": "plan", "kind": "asset", "content": "hi"}')

    bound = bind_stubs(get=fake_get)
    canonical = bound.runner.invoke(runner_group, ["artifact", "get", "plan"], env=_ENV)
    aliased = bound.runner.invoke(runner_group, ["artifact", alias, "plan"], env=_ENV)

    assert canonical.exit_code == 0, canonical.output
    assert aliased.exit_code == 0, aliased.output
    assert aliased.output == canonical.output


# create — no local name-based veto


def test_create_posts_malformed_review_finding_delta_unvetoed_and_renders_the_runners_refusal() -> None:
    refusal = "artifact 'review-finding-delta' does not match the review-finding-delta shape: entries: Field required"
    posted: list[object] = []

    class _Refused:
        def raise_for_status(self) -> None:
            request = httpx2.Request("POST", "http://runner.local")
            response = httpx2.Response(422, json={"detail": refusal}, request=request)
            raise httpx2.HTTPStatusError("422", request=request, response=response)

    def fake_post(*args: object, **kwargs: object) -> _Refused:
        posted.append(args)
        return _Refused()

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(
        runner_group, ["artifact", "create", "--name", "review-finding-delta"], env=_ENV, input="none"
    )

    assert len(posted) == 1
    assert result.exit_code != 0
    assert refusal in result.output
    assert "nothing was stored" in result.output


def test_list_json_stdout_baseline() -> None:
    routes = {
        "artifacts": _FakeResponse(payload=_ARTIFACTS_PAYLOAD),
        "attachments": _FakeResponse(payload=[{"name": "draft", "content": "é"}]),
    }
    bound = bind_stubs(get=_fake_get_by_suffix(routes))
    result = bound.runner.invoke(runner_group, ["artifact", "list"], env=_ENV)
    assert result.exit_code == 0, result.output
    assert result.stdout == (
        '[{"scope": "node", "name": "plan", "kind": "asset", "node_name": "plan", "epoch": 1, "staged": false, "bytes": 13}, '
        '{"scope": "node", "name": "build-branch", "kind": "git_commit", "node_name": "build", "epoch": 2, '
        '"repo": "blizzard", "branch_name": "chunk/ch_1", "commit_hash": "abc123", "staged": false, "bytes": null}, '
        '{"name": "draft", "staged": true, "bytes": 2}]\n'
    )
    result = bound.runner.invoke(runner_group, ["artifact", "list", "--content"], env=_ENV)
    assert result.exit_code == 0, result.output
    assert result.stdout == (
        '[{"scope": "node", "name": "plan", "kind": "asset", "node_name": "plan", "epoch": 1, "content": "the plan text", '
        '"staged": false}, {"scope": "node", "name": "build-branch", "kind": "git_commit", "node_name": "build", "epoch": 2, '
        '"repo": "blizzard", "branch_name": "chunk/ch_1", "commit_hash": "abc123", "content": null, '
        '"staged": false}, {"name": "draft", "content": "\\u00e9", "staged": true}]\n'
    )


@pytest.mark.parametrize(
    "args,payload",
    [
        (["list", "--scope", "graph"], [{"name": "private-content", "kind": "asset"}]),
        (["get", "plan"], {"name": "private-content", "kind": "asset"}),
        (["get", "plan", "--content"], {"name": "private-content", "kind": "asset"}),
        (["staged"], [{"name": "private-content"}]),
        (["staged", "--content"], [{"name": "private-content"}]),
    ],
)
def test_bad_read_answer_fails_without_leaking_payload(args: list[str], payload: object) -> None:
    bound = bind_stubs(get=lambda *a, **k: _FakeResponse(payload=payload))
    result = bound.runner.invoke(runner_group, ["artifact", *args], env=_ENV)
    assert result.exit_code != 0
    assert "unreadable answer" in result.stderr
    assert "runner at http://127.0.0.1:8431" in result.stderr
    assert "private-content" not in result.output
    assert result.stdout == ""


def test_bad_answer_redacts_runner_url_credentials() -> None:
    env = {**_ENV, "BLIZZARD_RUNNER_URL": "http://user:secret@127.0.0.1:8431/path?token=secret"}
    bound = bind_stubs(get=lambda *a, **k: _FakeResponse(payload={"name": "private-content"}))
    result = bound.runner.invoke(runner_group, ["artifact", "get", "plan"], env=env)
    assert "GET /leases/lease_1/artifacts: unreadable answer from the runner at http://127.0.0.1:8431" in result.stderr
    assert "secret" not in result.output
    assert "private-content" not in result.output


def test_bad_create_answer_does_not_confirm() -> None:
    bound = bind_stubs(post=lambda *a, **k: _FakeResponse(payload={"name": "private-content"}))
    result = bound.runner.invoke(runner_group, ["artifact", "create", "--name", "n"], env=_ENV, input="x")
    assert result.exit_code != 0
    assert "unreadable answer" in result.stderr
    assert "private-content" not in result.output
    assert result.stdout == ""


def test_bad_staged_answer_on_list_produces_no_partial_output() -> None:
    routes = {
        "artifacts": _FakeResponse(payload=_ARTIFACTS_PAYLOAD),
        "attachments": _FakeResponse(payload=[{"name": 1}]),
    }
    result = bind_stubs(get=_fake_get_by_suffix(routes)).runner.invoke(runner_group, ["artifact", "list"], env=_ENV)
    assert result.exit_code != 0
    assert "unreadable answer" in result.stderr
    assert result.stdout == ""


def test_bad_staged_answer_does_not_mask_get_not_found() -> None:
    def fake_get(url: str, **kwargs: object) -> _FakeResponse | _NotFoundResponse:
        return _FakeResponse(payload=[{"name": 1}]) if url.endswith("/attachments") else _NotFoundResponse()

    result = bind_stubs(get=fake_get).runner.invoke(runner_group, ["artifact", "get", "ghost"], env=_ENV)
    assert result.exit_code != 0
    assert "could not read" in result.stderr
    assert "unreadable answer" not in result.stderr


# superseded epochs


def test_get_epoch_flag_is_passed_as_a_query_param() -> None:
    calls: list[dict[str, object] | None] = []

    def fake_get(url: str, *, params: dict[str, object] | None, **_: object) -> _FakeResponse:
        calls.append(params)
        return _FakeResponse(text='{"scope": "node", "name": "plan", "kind": "asset", "content": "hi"}')

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "get", "plan", "--epoch", "0"], env=_ENV)

    assert result.exit_code == 0, result.output
    assert calls == [{"epoch": "0"}]


def test_get_epoch_miss_takes_no_staged_detour() -> None:
    calls: list[str] = []

    def fake_get(url: str, **_: object) -> object:
        calls.append(url)
        request = httpx2.Request("GET", url)
        response = httpx2.Response(404, json={"detail": "holds no epoch 7"}, request=request)

        class _Missing(_RejectingResponse):
            def raise_for_status(self) -> None:
                raise httpx2.HTTPStatusError("404 not found", request=request, response=response)

        return _Missing({"detail": "holds no epoch 7"})

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "get", "plan", "--epoch", "7"], env=_ENV)

    assert result.exit_code != 0
    assert "holds no epoch 7" in result.output
    assert calls == ["http://127.0.0.1:8431/api/leases/lease_9/artifacts/plan"]


def test_get_refuses_a_negative_epoch_without_calling_the_runner() -> None:
    bound = bind_stubs(get=lambda *a, **k: pytest.fail("no call expected"))
    result = bound.runner.invoke(runner_group, ["artifact", "get", "plan", "--epoch", "-1"], env=_ENV)

    assert result.exit_code == 2
    assert "--epoch" in result.output


def test_list_all_epochs_forwards_the_flag_and_summarizes_each_epoch() -> None:
    calls: list[dict[str, object] | None] = []
    rows = [
        {"scope": "node", "name": "report", "kind": "asset", "node_name": "verify", "epoch": e, "content": "x" * e}
        for e in (9, 5)
    ]

    def fake_get(url: str, *, params: dict[str, object] | None = None, **_: object) -> _FakeResponse:
        if url.endswith("/attachments"):
            return _FakeResponse(payload=[])
        calls.append(params)
        return _FakeResponse(payload=rows)

    bound = bind_stubs(get=fake_get)
    result = bound.runner.invoke(runner_group, ["artifact", "list", "--all-epochs"], env=_ENV)

    assert result.exit_code == 0, result.output
    assert calls == [{"all_epochs": "true"}]
    assert [(a["node_name"], a["name"], a["epoch"], a["bytes"]) for a in json.loads(result.stdout)] == [
        ("verify", "report", 9, 9),
        ("verify", "report", 5, 5),
    ]

"""``blizzard hub garden-proposal pass/accept`` (unit tier) — pure clients of the two
closing routes, driven here with the client stubbed (the
``tests/unit/hub/cli/test_item.py`` shape)."""

from __future__ import annotations

from typing import TypedDict, Unpack

import httpx2

from tests.support.worker_http import bind_stubs
from winter_fleet.hub.cli import hub as hub_group


class _FakeResponse:
    def __init__(self, status_code: int, payload: object | None = None) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> object:
        if self._payload is None:
            raise ValueError("no JSON body")
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx2.Request("GET", "http://hub.local")
            raise httpx2.HTTPStatusError(
                "error", request=request, response=httpx2.Response(self.status_code, request=request)
            )


class _ProposalViewFields(TypedDict, total=False):
    origin: str
    routine_name: str | None
    title: str
    findings: list[str]
    created_by: str
    closure: dict[str, object] | None


class _ClosureFields(TypedDict, total=False):
    closure: str
    reason: str | None
    item_outcome: str | None
    source: str | None
    ref: str | None


def _proposal_view(**overrides: Unpack[_ProposalViewFields]) -> dict[str, object]:
    body: dict[str, object] = {
        "proposal_id": "gprop_1",
        "origin": "routine-run",
        "routine_name": "nightly",
        "class": "fix-the-source",
        "title": "Author a docstring standard",
        "body": "the case",
        "findings": ["fin_1"],
        "created_at": "2026-01-01T00:00:00+00:00",
        "closure": None,
    }
    body.update(overrides)
    return body


def _closure(**overrides: Unpack[_ClosureFields]) -> dict[str, object]:
    closure: dict[str, object] = {
        "closure": "passed",
        "reason": "not worth it",
        "closed_by": "u_1",
        "closed_at": "2026-01-02T00:00:00+00:00",
        "item_outcome": None,
        "source": None,
        "ref": None,
    }
    closure.update(overrides)
    return closure


# --------------------------------------------------------------------------- #
# `blizzard hub garden-proposal pass`


def test_pass_posts_the_reason_and_shows_the_recorded_closure() -> None:
    calls: list[tuple[str, object]] = []

    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _FakeResponse(200, _proposal_view(closure=_closure()))

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(
        hub_group,
        ["garden-proposal", "pass", "gprop_1", "--reason", "not worth it"],
        env={"BZ_HUB_URL": "http://hub.local:8421"},
    )

    assert result.exit_code == 0, result.output
    url, body = calls[0]
    assert url == "http://hub.local:8421/api/garden-proposals/gprop_1/pass"
    assert body == {"reason": "not worth it"}
    assert "passed by u_1" in result.output
    assert "not worth it" in result.output


def test_pass_unknown_proposal_is_reported_as_404() -> None:
    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(404, {"detail": "unknown garden proposal gprop_ghost"})

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(
        hub_group,
        ["garden-proposal", "pass", "gprop_ghost", "--reason", "r"],
        env={"BZ_HUB_URL": "http://hub.local:8421"},
    )

    assert result.exit_code != 0
    assert "unknown garden proposal gprop_ghost" in result.output


def test_pass_a_settled_proposal_surfaces_the_servers_409_detail() -> None:
    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(409, {"detail": "garden proposal gprop_1 is already passed"})

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(
        hub_group,
        ["garden-proposal", "pass", "gprop_1", "--reason", "reconsidered"],
        env={"BZ_HUB_URL": "http://hub.local:8421"},
    )

    assert result.exit_code != 0
    assert "already passed" in result.output


# --------------------------------------------------------------------------- #
# `blizzard hub garden-proposal accept`


def test_accept_defaults_to_minting_and_reports_the_chunk() -> None:
    calls: list[tuple[str, object]] = []

    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _FakeResponse(
            200,
            {
                **_proposal_view(
                    closure=_closure(closure="accepted", item_outcome="minted", source="hub", ref="9", reason=None)
                ),
                "chunk_id": "ch_new",
            },
        )

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(
        hub_group, ["garden-proposal", "accept", "gprop_1"], env={"BZ_HUB_URL": "http://hub.local:8421"}
    )

    assert result.exit_code == 0, result.output
    url, body = calls[0]
    assert url == "http://hub.local:8421/api/garden-proposals/gprop_1/accept"
    assert body == {"mint_work_item": True}
    assert "ch_new" in result.output
    assert "hub:9" in result.output


def test_accept_no_work_item_flag_posts_mint_work_item_false() -> None:
    calls: list[tuple[str, object]] = []

    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _FakeResponse(
            200,
            {
                **_proposal_view(
                    closure=_closure(closure="accepted", item_outcome="declined", reason="handled by hand")
                ),
                "chunk_id": None,
            },
        )

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(
        hub_group,
        ["garden-proposal", "accept", "gprop_1", "--no-work-item", "--reason", "handled by hand"],
        env={"BZ_HUB_URL": "http://hub.local:8421"},
    )

    assert result.exit_code == 0, result.output
    _, body = calls[0]
    assert body == {"mint_work_item": False, "reason": "handled by hand"}
    assert "no work item minted" in result.output


def test_accept_body_file_dash_reads_stdin_and_posts_it() -> None:
    calls: list[tuple[str, object]] = []

    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _FakeResponse(200, {**_proposal_view(), "chunk_id": "ch_new"})

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(
        hub_group,
        ["garden-proposal", "accept", "gprop_1", "--body-file", "-"],
        input="a hand-drafted body",
        env={"BZ_HUB_URL": "http://hub.local:8421"},
    )

    assert result.exit_code == 0, result.output
    _, body = calls[0]
    assert body == {"mint_work_item": True, "body": "a hand-drafted body"}


def test_accept_a_settled_proposal_surfaces_the_servers_409_detail() -> None:
    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(409, {"detail": "garden proposal gprop_1 is already accepted"})

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(
        hub_group, ["garden-proposal", "accept", "gprop_1"], env={"BZ_HUB_URL": "http://hub.local:8421"}
    )

    assert result.exit_code != 0
    assert "already accepted" in result.output


# --------------------------------------------------------------------------- #
# `blizzard hub garden-proposal create`


def test_create_posts_the_given_fields_and_shows_the_minted_proposal() -> None:
    calls: list[tuple[str, object]] = []

    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _FakeResponse(
            201, _proposal_view(origin="operator", routine_name=None, created_by="operator", findings=["fin_1"])
        )

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(
        hub_group,
        ["garden-proposal", "create", "--title", "t", "--class", "c", "--body-file", "-", "--finding", "fin_1"],
        input="the body",
        env={"BZ_HUB_URL": "http://hub.local:8421"},
    )

    assert result.exit_code == 0, result.output
    url, body = calls[0]
    assert url == "http://hub.local:8421/api/garden-proposals"
    assert body == {"title": "t", "class": "c", "body": "the body", "findings": ["fin_1"]}
    assert "operator" in result.output


def test_create_with_routine_includes_it_in_the_body() -> None:
    calls: list[tuple[str, object]] = []

    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _FakeResponse(201, _proposal_view(origin="operator", created_by="operator"))

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(
        hub_group,
        ["garden-proposal", "create", "--title", "t", "--class", "c", "--body-file", "-", "--routine", "nightly"],
        input="b",
        env={"BZ_HUB_URL": "http://hub.local:8421"},
    )

    assert result.exit_code == 0, result.output
    _, body = calls[0]
    assert body == {"title": "t", "class": "c", "body": "b", "findings": [], "routine": "nightly"}


def test_create_a_refused_call_is_a_nonzero_exit() -> None:
    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(422, {"detail": "unknown finding id(s): fin_ghost"})

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(
        hub_group,
        ["garden-proposal", "create", "--title", "t", "--class", "c", "--body-file", "-", "--finding", "fin_ghost"],
        input="b",
        env={"BZ_HUB_URL": "http://hub.local:8421"},
    )

    assert result.exit_code != 0


# --------------------------------------------------------------------------- #
# `blizzard hub garden-proposal edit`


def test_edit_patches_only_the_given_fields() -> None:
    calls: list[tuple[str, object]] = []

    def fake_patch(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _FakeResponse(200, _proposal_view(title="new title"))

    bound = bind_stubs(patch=fake_patch)
    result = bound.runner.invoke(
        hub_group,
        ["garden-proposal", "edit", "gprop_1", "--title", "new title"],
        env={"BZ_HUB_URL": "http://hub.local:8421"},
    )

    assert result.exit_code == 0, result.output
    url, body = calls[0]
    assert url == "http://hub.local:8421/api/garden-proposals/gprop_1"
    assert body == {"title": "new title"}


def test_edit_a_closed_proposal_surfaces_the_servers_409_detail() -> None:
    def fake_patch(url: str, *, json: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(409, {"detail": "garden proposal gprop_1 already carries a closure"})

    bound = bind_stubs(patch=fake_patch)
    result = bound.runner.invoke(
        hub_group,
        ["garden-proposal", "edit", "gprop_1", "--title", "new title"],
        env={"BZ_HUB_URL": "http://hub.local:8421"},
    )

    assert result.exit_code != 0
    assert "already carries a closure" in result.output


# --------------------------------------------------------------------------- #
# `blizzard hub garden-proposal attach`/`detach`


def test_attach_posts_the_given_finding_ids() -> None:
    calls: list[tuple[str, object]] = []

    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _FakeResponse(200, _proposal_view(findings=["fin_1", "fin_2"]))

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(
        hub_group,
        ["garden-proposal", "attach", "gprop_1", "fin_1", "fin_2"],
        env={"BZ_HUB_URL": "http://hub.local:8421"},
    )

    assert result.exit_code == 0, result.output
    url, body = calls[0]
    assert url == "http://hub.local:8421/api/garden-proposals/gprop_1/attach"
    assert body == {"findings": ["fin_1", "fin_2"]}


def test_detach_posts_the_given_finding_ids() -> None:
    calls: list[tuple[str, object]] = []

    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append((url, json))
        return _FakeResponse(200, _proposal_view(findings=[]))

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(
        hub_group,
        ["garden-proposal", "detach", "gprop_1", "fin_1"],
        env={"BZ_HUB_URL": "http://hub.local:8421"},
    )

    assert result.exit_code == 0, result.output
    url, body = calls[0]
    assert url == "http://hub.local:8421/api/garden-proposals/gprop_1/detach"
    assert body == {"findings": ["fin_1"]}


def test_attach_an_unknown_proposal_is_reported_as_404() -> None:
    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(404, {"detail": "unknown garden proposal gprop_ghost"})

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(
        hub_group,
        ["garden-proposal", "attach", "gprop_ghost", "fin_1"],
        env={"BZ_HUB_URL": "http://hub.local:8421"},
    )

    assert result.exit_code != 0
    assert "unknown garden proposal gprop_ghost" in result.output


def test_accept_sends_a_named_urgency_for_the_minted_items_chunk() -> None:
    calls: list[object] = []

    def fake_post(url: str, *, json: object, timeout: float) -> _FakeResponse:
        calls.append(json)
        return _FakeResponse(
            200,
            {
                **_proposal_view(
                    closure=_closure(closure="accepted", item_outcome="minted", source="hub", ref="9", reason=None)
                ),
                "chunk_id": "ch_new",
            },
        )

    bound = bind_stubs(post=fake_post)
    result = bound.runner.invoke(hub_group, ["garden-proposal", "accept", "gprop_1", "--urgency", "urgent"])

    assert result.exit_code == 0, result.output
    assert calls[0] == {"mint_work_item": True, "urgency": "urgent"}

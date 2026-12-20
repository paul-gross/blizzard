"""``account_fingerprint`` and its per-provider readers — the cross-host derivation of a subscription's account
identity, pinned by a known-answer vector so two builds always agree."""

from __future__ import annotations

import base64
import json

from winter_fleet.runner.subscriptions.internal.account_fingerprint import (
    account_fingerprint,
    anthropic_fingerprint,
    openai_fingerprint,
)


def _id_token(claims: dict[str, object]) -> str:
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"header.{payload}.signature"


def _seat(user_id: str) -> str:
    return _id_token({"sub": "google-oauth2|1", "https://api.openai.com/auth": {"chatgpt_user_id": user_id}})


def test_the_known_answer_vector_pins_the_derivation() -> None:
    assert (
        account_fingerprint("anthropic", ("org-1", "acct-1"))
        == "f05e1230b42f14d780ad0163ce25930fbbe10094291dc02d2131e5fe30b56ee7"
    )


def test_the_anthropic_fingerprint_is_the_organization_then_the_account() -> None:
    oauth: dict[str, object] = {"organizationUuid": "org-1", "accountUuid": "acct-1", "accessToken": "tok"}
    assert anthropic_fingerprint(oauth) == account_fingerprint("anthropic", ("org-1", "acct-1"))


def test_an_anthropic_block_missing_either_part_has_no_fingerprint() -> None:
    assert anthropic_fingerprint({"accountUuid": "acct-1"}) is None
    assert anthropic_fingerprint({"organizationUuid": "org-1"}) is None
    assert anthropic_fingerprint({"organizationUuid": "", "accountUuid": "acct-1"}) is None
    assert anthropic_fingerprint({"organizationUuid": 7, "accountUuid": "acct-1"}) is None


def test_the_provider_id_separates_otherwise_equal_parts() -> None:
    assert account_fingerprint("anthropic", ("a",)) != account_fingerprint("openai", ("a",))


def test_the_openai_fingerprint_is_qualified_by_the_seat() -> None:
    assert openai_fingerprint("acct-1", _seat("user-1")) == account_fingerprint("openai", ("acct-1", "user-1"))


def test_the_openai_seat_ignores_the_login_provider_subject() -> None:
    one = _id_token({"sub": "google|1", "https://api.openai.com/auth": {"chatgpt_user_id": "user-1"}})
    other = _id_token({"sub": "auth0|2", "https://api.openai.com/auth": {"chatgpt_user_id": "user-1"}})
    assert openai_fingerprint("acct-1", one) == openai_fingerprint("acct-1", other)


def test_two_seats_under_one_account_differ() -> None:
    assert openai_fingerprint("acct-1", _seat("user-1")) != openai_fingerprint("acct-1", _seat("user-2"))


def test_an_absent_or_unreadable_id_token_falls_back_to_the_account_alone() -> None:
    account_only = account_fingerprint("openai", ("acct-1",))
    assert openai_fingerprint("acct-1", None) == account_only
    assert openai_fingerprint("acct-1", "not-a-jwt") == account_only
    assert openai_fingerprint("acct-1", _id_token({"sub": "x"})) == account_only
    assert account_only != openai_fingerprint("acct-1", _seat("user-1"))


def test_the_fingerprint_is_lowercase_hex_sha256() -> None:
    value = account_fingerprint("openai", ("acct-1",))
    assert value is not None
    assert len(value) == 64
    assert value == value.lower()
    int(value, 16)


def test_an_unencodable_account_part_has_no_fingerprint() -> None:
    assert anthropic_fingerprint({"organizationUuid": "\ud800", "accountUuid": "a"}) is None
    assert openai_fingerprint("\ud800", None) is None
    assert openai_fingerprint("acct-1", _seat("\ud800")) is None

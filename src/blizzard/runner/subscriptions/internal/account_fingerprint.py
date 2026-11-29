"""The one-way fingerprint of the provider account behind a sampled subscription.

Two hosts on different builds must compute the same value for one account, so the derivation is a cross-host
contract: the lowercase hex SHA-256 of the version tag, the provider id and the account parts, joined by ``\\x00``.
Changing the tag or the separator re-keys every pool, so either change needs a new tag. Only the digest is reported;
the raw account parts reach no fact and no log line."""

from __future__ import annotations

import hashlib

from blizzard.foundation.untyped import as_table
from blizzard.runner.subscriptions.internal.jwt_expiry import parse_jwt_claims

_VERSION_TAG = "blizzard-subscription-fingerprint-v1"
_SEPARATOR = "\x00"

ANTHROPIC_PROVIDER = "anthropic"
OPENAI_PROVIDER = "openai"

_OPENAI_AUTH_CLAIM = "https://api.openai.com/auth"


def account_fingerprint(provider: str, parts: tuple[str, ...]) -> str:
    """The fingerprint of ``provider``'s account named by ``parts``, in order."""
    material = _SEPARATOR.join((_VERSION_TAG, provider, *parts))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def anthropic_fingerprint(oauth: dict[str, object]) -> str | None:
    """The fingerprint of a ``claudeAiOauth`` block's organization and account, or ``None`` when either is not a
    non-empty string."""
    organization = oauth.get("organizationUuid")
    account = oauth.get("accountUuid")
    if not isinstance(organization, str) or not organization or not isinstance(account, str) or not account:
        return None
    return account_fingerprint(ANTHROPIC_PROVIDER, (organization, account))


def openai_fingerprint(account_id: str, id_token: object) -> str | None:
    """The fingerprint of a Codex login's account, qualified by the ``id_token``'s ``chatgpt_user_id`` when it
    carries one. ``chatgpt_user_id`` rather than ``sub``: ``sub`` varies with the login provider, so one seat logged in
    two ways would not merge. An absent or unreadable ``id_token`` yields the account-only fingerprint, which differs
    from every seat-qualified one."""
    if not account_id:
        return None
    user_id = _chatgpt_user_id(id_token)
    parts = (account_id, user_id) if user_id is not None else (account_id,)
    return account_fingerprint(OPENAI_PROVIDER, parts)


def _chatgpt_user_id(id_token: object) -> str | None:
    if not isinstance(id_token, str):
        return None
    claims = parse_jwt_claims(id_token)
    auth = as_table(claims.get(_OPENAI_AUTH_CLAIM)) if claims is not None else None
    user_id = auth.get("chatgpt_user_id") if auth is not None else None
    return user_id if isinstance(user_id, str) and user_id else None

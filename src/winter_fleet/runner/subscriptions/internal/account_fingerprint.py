"""The one-way fingerprint of the provider account behind a sampled subscription.

Two hosts on different builds must compute the same value for one account, so the derivation is a cross-host
contract: the lowercase hex SHA-256 of the version tag, the provider id and the account parts, joined by ``\\x00``.
Changing the tag or the separator re-keys every pool, so either change needs a new tag. Only the digest is reported;
the raw account parts reach no fact and no log line."""

from __future__ import annotations

import hashlib

from winter_fleet.foundation.untyped import as_table
from winter_fleet.runner.subscriptions.internal.jwt_expiry import parse_jwt_claims
from winter_fleet.runner.subscriptions.subscription_sampler import PROVIDER_ANTHROPIC, PROVIDER_OPENAI

_VERSION_TAG = "blizzard-subscription-fingerprint-v1"
_SEPARATOR = "\x00"

_OPENAI_AUTH_CLAIM = "https://api.openai.com/auth"


def account_fingerprint(provider: str, parts: tuple[str, ...]) -> str | None:
    """The fingerprint of ``provider``'s account named by ``parts``, in order, or ``None`` when a part is not encodable
    text."""
    try:
        material = _SEPARATOR.join((_VERSION_TAG, provider, *parts)).encode("utf-8")
    except UnicodeEncodeError:
        return None
    return hashlib.sha256(material).hexdigest()


def anthropic_fingerprint(oauth: dict[str, object]) -> str | None:
    """The fingerprint of a ``claudeAiOauth`` block's organization and account, or ``None`` when either is not a
    non-empty string."""
    organization = oauth.get("organizationUuid")
    account = oauth.get("accountUuid")
    if not isinstance(organization, str) or not organization or not isinstance(account, str) or not account:
        return None
    return account_fingerprint(PROVIDER_ANTHROPIC, (organization, account))


def openai_fingerprint(account_id: str, id_token: object) -> str | None:
    """The fingerprint of a Codex login's account, qualified by the ``id_token``'s ``chatgpt_user_id`` when it carries
    one and the account's alone otherwise. The claim choice is pinned by
    ``test_the_openai_seat_ignores_the_login_provider_subject``."""
    if not account_id:
        return None
    user_id = _chatgpt_user_id(id_token)
    parts = (account_id, user_id) if user_id is not None else (account_id,)
    return account_fingerprint(PROVIDER_OPENAI, parts)


def _chatgpt_user_id(id_token: object) -> str | None:
    if not isinstance(id_token, str):
        return None
    claims = parse_jwt_claims(id_token)
    auth = as_table(claims.get(_OPENAI_AUTH_CLAIM)) if claims is not None else None
    user_id = auth.get("chatgpt_user_id") if auth is not None else None
    return user_id if isinstance(user_id, str) and user_id else None

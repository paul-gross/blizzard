"""The promotion note selector: a stable promotion publishes its verified candidate's notes, byte for byte — pure.

A stable tag cut on its last candidate's commit can render fewer flags under **Turned on** than the candidate did, since
both tags see the same registry. A marked promotion therefore publishes the candidate's own release body instead, once
that body is the exact published prerelease the candidate proof names and its SHA-256 matches the proof's digest."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import cast

from winter_fleet.foundation.roles import domain_model
from winter_fleet.tools.compat.releases import parse_release

_SHA256 = re.compile(r"[0-9a-f]{64}")


class PromotionRefused(RuntimeError):
    """The candidate release cannot stand in for the stable notes; the message names why."""


@domain_model
@dataclass(frozen=True)
class CandidateRelease:
    """The fields of a published GitHub release the selector reads: its tag, its state, and its body."""

    tag: str
    prerelease: bool
    draft: bool
    body: str | None


def parse_candidate_release(text: str) -> CandidateRelease:
    """A GitHub ``GET /repos/R/releases/tags/{tag}`` response, read for the fields the selector checks."""
    try:
        parsed: object = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PromotionRefused(f"the candidate release is not JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise PromotionRefused("the candidate release is not a JSON object")
    document = cast("dict[str, object]", parsed)
    tag, body = document.get("tag_name"), document.get("body")
    prerelease, draft = document.get("prerelease"), document.get("draft")
    if not isinstance(tag, str) or not isinstance(prerelease, bool) or not isinstance(draft, bool):
        raise PromotionRefused("the candidate release lacks a string tag_name or boolean prerelease and draft")
    if body is not None and not isinstance(body, str):
        raise PromotionRefused("the candidate release body is not a string")
    return CandidateRelease(tag=tag, prerelease=prerelease, draft=draft, body=body)


def select(stable_tag: str, candidate_tag: str, notes_sha256: str, release: CandidateRelease) -> bytes:
    """The release body bytes ``stable_tag`` publishes: ``release``'s body, unchanged, once it proves to be the
    candidate's.

    Refuses a candidate of another version, a release other than the named candidate's, a draft or non-prerelease, an
    empty body, and a body whose SHA-256 is not ``notes_sha256``. Never falls back to the stable render."""
    stable, candidate = parse_release(stable_tag), parse_release(candidate_tag)
    if stable is None or not stable.is_stable():
        raise PromotionRefused(f"{stable_tag!r} is not a stable release tag; only vX.Y.Z is promoted")
    if candidate is None or candidate.is_stable() or candidate.order()[:3] != stable.order()[:3]:
        raise PromotionRefused(f"{candidate_tag!r} is not a candidate of {stable_tag}; expected {stable_tag}-rc.N")
    if not _SHA256.fullmatch(notes_sha256):
        raise PromotionRefused(f"{notes_sha256!r} is not a lowercase hex SHA-256 digest")
    if release.tag != candidate_tag:
        raise PromotionRefused(f"the fetched release is {release.tag}, not the verified candidate {candidate_tag}")
    if release.draft or not release.prerelease:
        raise PromotionRefused(f"{candidate_tag} is not a published prerelease")
    if not release.body:
        raise PromotionRefused(f"{candidate_tag} has no release notes")
    body = release.body.encode("utf-8")
    if hashlib.sha256(body).hexdigest() != notes_sha256:
        raise PromotionRefused(f"{candidate_tag}'s release notes changed since its proof: the SHA-256 does not match")
    return body

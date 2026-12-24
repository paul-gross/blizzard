"""The current username of each person a record names by id, resolved in one bulk read.

A record names who acted by user id; whatever leaves the hub names them by their username as it stands now, so a
renamed sign-in renames every act on the page. A value that is no user's id — ``operator``, a hub word, a host's
name, a username written before ids were — is shown as written."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from winter_fleet.hub.auth.users import IReadUserRepository

#: Each resolved user id's current username.
type Usernames = Mapping[str, str]


def usernames(users: IReadUserRepository, actors: Iterable[str | None]) -> dict[str, str]:
    """The current username of each of ``actors`` that is a user's id, in one read (``bzh:bulk-reconstitution``)."""
    wanted = sorted({actor for actor in actors if actor})
    if not wanted:
        return {}
    return {user_id: user.username for user_id, user in users.get_many(wanted).items()}


def username_of(people: Usernames, actor: str) -> str:
    """``actor``'s current username out of ``people`` when it is a user's id, else ``actor`` as written."""
    return people.get(actor, actor)


def username_or_none(people: Usernames, actor: str | None) -> str | None:
    """:func:`username_of` for an optional actor; ``None`` stays ``None``."""
    return None if actor is None else username_of(people, actor)

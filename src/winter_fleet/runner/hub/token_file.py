"""The runner's hub bearer token as its runtime dir's ``.env`` holds it.

``runner init`` writes the token the hub issues there; every runner verb reads it back when the
environment carries none. The file keeps systemd ``EnvironmentFile`` syntax (``NAME=value`` lines,
``#``/``;`` comments, optional quotes, last assignment wins) as an installed runner's unit loads it
too. Pure rules over its text; driver: ``src/winter_fleet/runner/hub/internal/token_file.py``."""

from __future__ import annotations

from winter_fleet.foundation.setting_names import SettingConflict, legacy_name

#: The file in a runner runtime dir that holds its hub token.
ENV_FILENAME = ".env"

#: The mode of that file: owner-only.
ENV_FILE_MODE = 0o600

_COMMENT_PREFIXES = ("#", ";")
_QUOTES = ('"', "'")


def assigned_token(text: str, token_env: str) -> str:
    """The token ``text`` assigns to ``token_env`` (the last assignment wins) — or to its deprecated name when it
    assigns ``token_env`` nothing — or ``""`` when none. Both assigned must agree, else :class:`SettingConflict`."""
    token = _last(text, token_env)
    legacy = legacy_name(token_env)
    if legacy is None:
        return token or ""
    old = _last(text, legacy)
    if token is not None and old is not None and token != old:
        raise SettingConflict(f"{token_env} in {ENV_FILENAME}", f"{legacy} in {ENV_FILENAME}")
    return token if token is not None else old or ""


def _last(text: str, name: str) -> str | None:
    value: str | None = None
    for line in text.splitlines():
        assigned = _assignment(line)
        if assigned is not None and assigned[0] == name:
            value = assigned[1]
    return value


def written_name(text: str, token_env: str) -> str:
    """The name a write of ``token_env`` takes in ``text``: its deprecated name while ``text`` assigns only that one,
    so the file keeps one assignment."""
    legacy = legacy_name(token_env)
    if legacy is not None and _last(text, token_env) is None and _last(text, legacy) is not None:
        return legacy
    return token_env


def with_token(text: str, token_env: str, token: str) -> str:
    """``text`` with the ``token_env`` assignment — under the name :func:`written_name` picks — replaced in place by
    ``token`` (appended when absent), every other line kept as it was; a repeated assignment collapses to the first's
    position. When ``text`` assigns both names, the deprecated one's lines are dropped too, so only ``token_env``
    remains."""
    legacy = legacy_name(token_env)
    token_env = written_name(text, token_env)
    replaced = {token_env}
    if legacy is not None and token_env != legacy and _last(text, legacy) is not None:
        replaced.add(legacy)
    kept: list[str] = []
    placed = False
    for line in text.splitlines():
        assigned = _assignment(line)
        if assigned is None or assigned[0] not in replaced:
            kept.append(line)
        elif not placed:
            kept.append(f"{token_env}={token}")
            placed = True
    if not placed:
        kept.append(f"{token_env}={token}")
    return "\n".join(kept) + "\n"


def without_token(text: str, token_env: str) -> str:
    """``text`` with every ``token_env`` assignment removed, under either of its names, every other line kept as it
    was."""
    names = {token_env, legacy_name(token_env)}
    kept = [line for line in text.splitlines() if (assigned := _assignment(line)) is None or assigned[0] not in names]
    return "\n".join(kept) + "\n" if kept else ""


def _assignment(line: str) -> tuple[str, str] | None:
    """A ``NAME=value`` line's name and unquoted value; ``None`` for a blank line, a comment, or
    anything else that assigns nothing."""
    stripped = line.strip()
    if not stripped or stripped.startswith(_COMMENT_PREFIXES) or "=" not in stripped:
        return None
    name, _, value = stripped.partition("=")
    value = value.strip()
    if len(value) >= 2 and value[0] in _QUOTES and value[-1] == value[0]:
        value = value[1:-1]
    return name.strip(), value

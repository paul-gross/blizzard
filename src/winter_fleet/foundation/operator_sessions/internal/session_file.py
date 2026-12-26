from __future__ import annotations

import json
import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

import platformdirs

from winter_fleet.foundation.operator_sessions import IReadSessionStore, IWriteSessionStore, SessionStoreClosed
from winter_fleet.foundation.roles import collaborator
from winter_fleet.foundation.untyped import as_table

#: The file's directory, under the platform state home. Earlier releases wrote it under the config home, and before
#: that under ``blizzard``; those files are still read until a newer one exists.
_DIRECTORY = ("winter", "fleet")
_LEGACY_DIRECTORY = ("blizzard",)
_FILENAME = "sessions.json"

#: Set, to any value, in every session the fleet launches.
_FLEET_MARK = "WR_FLEET"


def _state_home() -> Path:
    """The platform state home. On Linux an unset or relative ``XDG_STATE_HOME`` means ``~/.local/state``, which
    platformdirs would not check. On macOS it is ``~/Library/Application Support`` whatever the XDG variables say, where
    the file already lived, and where the native client looks."""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    if sys.platform == "win32":
        return Path(platformdirs.user_state_dir())
    configured = Path(os.environ.get("XDG_STATE_HOME", ""))
    return configured if configured.is_absolute() else Path.home() / ".local" / "state"


@collaborator
@dataclass(frozen=True)
class SessionFile:
    """The CLI's ``sessions.json`` — one session bearer per hub, so more than one may be held at once. While ``path``
    is absent, the first existing of ``legacy`` — files earlier releases wrote — is read in its place; they are never
    written. A ``fleet_session`` holds no sign-in: it opens none of these files, and :meth:`save` refuses."""

    path: Path
    legacy: tuple[Path, ...] = ()
    fleet_session: bool = False

    @classmethod
    def of(cls) -> SessionFile:
        path = _state_home().joinpath(*_DIRECTORY, _FILENAME)
        config = Path(platformdirs.user_config_dir())
        olds = (config.joinpath(*_DIRECTORY, _FILENAME), config.joinpath(*_LEGACY_DIRECTORY, _FILENAME))
        return cls(path, tuple(old for old in olds if old != path), fleet_session=bool(os.environ.get(_FLEET_MARK)))

    def load(self, hub_url: str) -> str | None:
        return self._all().get(_key(hub_url))

    def ensure_open(self) -> None:
        if self.fleet_session:
            raise SessionStoreClosed("a fleet session cannot sign in or out of a hub")

    def save(self, hub_url: str, token: str) -> None:
        self.ensure_open()
        sessions = self._all()
        sessions[_key(hub_url)] = token
        self._write(sessions)

    def delete(self, hub_url: str) -> None:
        sessions = self._all()
        key = _key(hub_url)
        if key not in sessions:
            return
        del sessions[key]
        if sessions or any(old.exists() for old in self.legacy):
            # An emptied file stays while an older one would otherwise be read in its place.
            self._write(sessions)
        else:
            self.path.unlink(missing_ok=True)

    def _read_from(self) -> Path:
        if self.path.is_file():
            return self.path
        return next((old for old in self.legacy if old.is_file()), self.path)

    def _all(self) -> dict[str, str]:
        if self.fleet_session:
            return {}
        source = self._read_from()
        if not source.is_file():
            return {}
        try:
            data = json.loads(source.read_text())
        except (OSError, ValueError):
            return {}
        table = as_table(data)
        return {_key(url): token for url, token in table.items() if isinstance(token, str)} if table is not None else {}

    def _write(self, sessions: dict[str, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.path.parent, stat.S_IRWXU)
        self.path.write_text(json.dumps(sessions))
        os.chmod(self.path, stat.S_IRUSR | stat.S_IWUSR)


def _key(hub_url: str) -> str:
    """One hub, one key: a stored or looked-up URL drops its trailing ``/``, so
    ``http://hub/`` and ``http://hub`` find the same session."""
    return hub_url.rstrip("/")


_session_file_read_conforms: type[IReadSessionStore] = SessionFile


_session_file_write_conforms: type[IWriteSessionStore] = SessionFile

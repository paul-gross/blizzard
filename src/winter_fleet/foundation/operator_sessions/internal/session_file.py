from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path

import platformdirs

from winter_fleet.foundation.operator_sessions import IReadSessionStore, IWriteSessionStore
from winter_fleet.foundation.roles import collaborator
from winter_fleet.foundation.untyped import as_table

#: Under the platform config home: the file's directory, and the one an earlier release wrote, still read until the
#: Winter one exists.
_DIRECTORY = ("winter", "fleet")
_LEGACY_DIRECTORY = ("blizzard",)
_FILENAME = "sessions.json"


@collaborator
@dataclass(frozen=True)
class SessionFile:
    """The CLI's ``sessions.json`` — one session bearer per hub, so more than one may be held at once. While ``path``
    is absent, ``legacy`` — the file an earlier release wrote — is read in its place; it is never written."""

    path: Path
    legacy: Path | None = None

    @classmethod
    def of(cls) -> SessionFile:
        home = Path(platformdirs.user_config_dir())
        return cls(home.joinpath(*_DIRECTORY, _FILENAME), home.joinpath(*_LEGACY_DIRECTORY, _FILENAME))

    def load(self, hub_url: str) -> str | None:
        return self._all().get(_key(hub_url))

    def save(self, hub_url: str, token: str) -> None:
        sessions = self._all()
        sessions[_key(hub_url)] = token
        self._write(sessions)

    def delete(self, hub_url: str) -> None:
        sessions = self._all()
        key = _key(hub_url)
        if key not in sessions:
            return
        del sessions[key]
        if sessions or (self.legacy is not None and self.legacy.exists()):
            # An emptied Winter file stays while the legacy one would otherwise be read in its place.
            self._write(sessions)
        else:
            self.path.unlink(missing_ok=True)

    def _read_from(self) -> Path:
        if self.path.is_file() or self.legacy is None:
            return self.path
        return self.legacy

    def _all(self) -> dict[str, str]:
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

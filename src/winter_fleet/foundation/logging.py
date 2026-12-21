"""structlog wiring (``bzh:structlog-logging``), routed to **stderr**.

Diagnostics go to stderr so a daemon's stdout stays a clean surface."""

from __future__ import annotations

import sys
from typing import TextIO, cast

import structlog

from winter_fleet.foundation.setting_names import SettingName

_configured: type[LogFormat] | None = None
#: The variable that overrides the renderer regardless of TTY — ``json`` / ``console`` (case-insensitive), anything
#: else falling through to TTY detection. Each role reads its own; ``None`` until the process selects its role.
_format_setting: SettingName | None = None


class LiveStderr:
    """A file-like proxy resolving ``sys.stderr`` fresh on every write (pinned by
    ``tests/unit/foundation/test_logging.py::test_a_cached_logger_survives_a_replaced_stderr``)."""

    def write(self, message: str) -> None:
        sys.stderr.write(message)

    def flush(self) -> None:
        sys.stderr.flush()


class LogFormat:
    """A renderer and the exception processors its chain needs in front of it."""

    @classmethod
    def of(cls, json_logs: bool | None, setting: SettingName | None = None) -> LogFormat:
        """Pick the renderer: explicit arg > the role's format variable (``setting``, else the selected one) > TTY
        detection."""
        if json_logs is not None:
            return Json() if json_logs else Console()
        setting = setting or _format_setting
        fmt = ((setting.read() if setting is not None else None) or "").strip().lower()
        if fmt == "json":
            return Json()
        if fmt in {"console", "text"}:
            return Console()
        return Json() if not sys.stderr.isatty() else Console()

    def renderer(self) -> structlog.types.Processor:
        raise NotImplementedError

    def exception_processors(self) -> list[structlog.types.Processor]:
        """What turns a call's ``exc_info`` into a traceback this renderer will emit.

        Abstract like :meth:`renderer`, so a format that formats no traceback of its own
        must say so rather than inherit the silence as a default."""
        raise NotImplementedError

    def apply(self) -> None:
        structlog.configure(
            processors=[
                # A request's bound context — the tenant it acts in — joins every line it logs.
                structlog.contextvars.merge_contextvars,
                structlog.processors.add_log_level,
                structlog.processors.TimeStamper(fmt="iso"),
                *self.exception_processors(),
                self.renderer(),
            ],
            logger_factory=structlog.PrintLoggerFactory(file=cast(TextIO, LiveStderr())),
            cache_logger_on_first_use=True,
        )


class Json(LogFormat):
    def renderer(self) -> structlog.types.Processor:
        return structlog.processors.JSONRenderer()

    def exception_processors(self) -> list[structlog.types.Processor]:
        """``format_exc_info`` renders the traceback into an ``exception`` field, which the
        JSON renderer alone will not do — without it every ``log.exception`` ships
        ``"exc_info": true`` and no trace at all."""
        return [structlog.processors.format_exc_info]


class Console(LogFormat):
    def renderer(self) -> structlog.types.Processor:
        """``exception_formatter`` is pinned to ``plain_traceback``; see
        ``test_console_leaves_the_traceback_to_its_own_renderer``."""
        return structlog.dev.ConsoleRenderer(exception_formatter=structlog.dev.plain_traceback)

    def exception_processors(self) -> list[structlog.types.Processor]:
        """None: ``ConsoleRenderer`` renders ``exc_info`` itself, and formatting it first
        would take that away from it."""
        return []


def configure(*, json_logs: bool | None = None) -> None:
    """Configure structlog once. ``json_logs`` overrides the env and TTY defaults."""
    global _configured
    if _configured is not None:
        return
    chosen = LogFormat.of(json_logs)
    chosen.apply()
    _configured = type(chosen)


def select(setting: SettingName) -> None:
    """Read the log format from ``setting`` — the running role's variable — re-applying it when it changes the
    renderer already configured."""
    global _configured, _format_setting
    _format_setting = setting
    if _configured is None:
        return
    chosen = LogFormat.of(None)
    if type(chosen) is not _configured:
        chosen.apply()
        _configured = type(chosen)


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Return a structlog logger bound to ``name``, configuring once."""
    configure()
    return structlog.get_logger(name)

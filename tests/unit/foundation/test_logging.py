"""Renderer selection (``bzh:structlog-logging``): explicit arg > env > TTY, and the
traceback each selected chain owes a ``log.exception``.

The call-site convention and the renderers themselves are structlog's; what this
scaffold owns is the *selection* rule, so that is what is asserted here.
"""

from __future__ import annotations

import io
import json
import sys
from typing import Any, TextIO, cast

import pytest
import structlog

from winter_fleet.foundation.logging import Console, Json, LiveStderr, LogFormat
from winter_fleet.foundation.setting_names import HUB_LOG_FORMAT, RUNNER_LOG_FORMAT, SettingConflict

ENV_LOG_FORMAT = HUB_LOG_FORMAT.name


def test_explicit_arg_wins_over_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_LOG_FORMAT, "json")
    assert type(LogFormat.of(False, HUB_LOG_FORMAT)) is Console
    assert type(LogFormat.of(True, HUB_LOG_FORMAT)) is Json


def test_env_json_forces_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_LOG_FORMAT, "JSON")
    assert type(LogFormat.of(None, HUB_LOG_FORMAT)) is Json


def test_env_console_forces_console(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_LOG_FORMAT, "console")
    assert type(LogFormat.of(None, HUB_LOG_FORMAT)) is Console


def test_the_deprecated_name_still_selects_the_renderer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(HUB_LOG_FORMAT.name, raising=False)
    monkeypatch.setenv(HUB_LOG_FORMAT.legacy, "console")
    assert type(LogFormat.of(None, HUB_LOG_FORMAT)) is Console


def test_each_role_reads_only_its_own_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(RUNNER_LOG_FORMAT.name, "console")
    assert type(LogFormat.of(None, HUB_LOG_FORMAT)) is Json
    assert type(LogFormat.of(None, RUNNER_LOG_FORMAT)) is Console


def test_two_names_that_disagree_refuse(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(HUB_LOG_FORMAT.name, "console")
    monkeypatch.setenv(HUB_LOG_FORMAT.legacy, "json")
    with pytest.raises(SettingConflict):
        LogFormat.of(None, HUB_LOG_FORMAT)


def test_falls_through_to_tty_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_LOG_FORMAT, raising=False)
    monkeypatch.delenv(HUB_LOG_FORMAT.legacy, raising=False)
    # Under pytest stderr is not a TTY, so the default is JSON.
    assert type(LogFormat.of(None, HUB_LOG_FORMAT)) is Json


def _rendered_exception(fmt: LogFormat) -> str:
    """One ``log.exception``-shaped event through ``fmt``'s own processor chain."""
    try:
        raise ValueError("boom")
    except ValueError:
        event_dict: Any = {"event": "sweep failed", "level": "error", "exc_info": sys.exc_info()}
        for processor in [*fmt.exception_processors(), fmt.renderer()]:
            event_dict = processor(None, "error", event_dict)
        return str(event_dict)


def test_json_carries_the_traceback_not_a_bare_exc_info_flag() -> None:
    """The JSON renderer formats no traceback of its own, so an unprocessed ``exc_info``
    ships as ``true`` and the trace is lost — which is what the chain must prevent."""
    payload = json.loads(_rendered_exception(Json()))

    assert "Traceback (most recent call last):" in payload["exception"]
    assert "ValueError: boom" in payload["exception"]
    assert "exc_info" not in payload


def test_console_leaves_the_traceback_to_its_own_renderer() -> None:
    """``ConsoleRenderer`` formats ``exc_info`` itself, so its chain adds no processor."""
    assert Console().exception_processors() == []

    rendered = _rendered_exception(Console())

    assert "Traceback (most recent call last):" in rendered
    assert "ValueError: boom" in rendered


def test_apply_installs_the_formats_exception_processors(monkeypatch: pytest.MonkeyPatch) -> None:
    """The chain `apply` configures is the one production logs through — asserting the
    format's own hook leaves a chain that drops the hook green."""
    installed: dict[str, Any] = {}

    def configure(**kwargs: Any) -> None:
        installed.update(kwargs)

    monkeypatch.setattr(structlog, "configure", configure)

    Json().apply()

    processors = installed["processors"]
    assert isinstance(processors[-1], structlog.processors.JSONRenderer)
    assert structlog.processors.format_exc_info in processors[:-1]


def test_a_cached_logger_survives_a_replaced_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ``PrintLogger`` built from ``LiveStderr`` must not raise or lose a message when
    ``sys.stderr`` is replaced after the logger was built — pytest capture does exactly
    this between tests."""
    logger = structlog.PrintLoggerFactory(file=cast(TextIO, LiveStderr()))()

    closed = io.StringIO()
    monkeypatch.setattr(sys, "stderr", closed)
    closed.close()

    live = io.StringIO()
    monkeypatch.setattr(sys, "stderr", live)

    logger.msg("still alive")

    assert live.getvalue() == "still alive\n"

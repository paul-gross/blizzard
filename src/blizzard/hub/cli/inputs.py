"""Input helpers shared across two or more hub CLI concept modules."""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

import click


def read_body_file(path: str) -> str:
    """PATH's contents, or stdin when PATH is ``-``."""
    if path == "-":
        return click.get_text_stream("stdin").read()
    try:
        return Path(path).read_text()
    except OSError as exc:
        raise click.ClickException(f"failed to read {path}: {exc}") from exc


#: A plain decimal with an optional sign and exponent: no digit separators, base prefixes, ``inf`` or ``nan``.
_DECIMAL = re.compile(r"\s*[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?\s*", re.ASCII)


def finite_seconds(text: str) -> float:
    """``text`` as a finite number of seconds; ``inf`` and ``nan`` have no JSON form to send."""
    value = float(text) if _DECIMAL.fullmatch(text) else math.nan
    if not math.isfinite(value):
        raise ValueError(text)
    return value


class Seconds(click.ParamType[float]):
    """A finite number of seconds."""

    name = "float"

    def convert(self, value: Any, param: click.Parameter | None, ctx: click.Context | None) -> float:
        try:
            return finite_seconds(str(value))
        except ValueError:
            self.fail(f"{value!r} is not a valid float.", param, ctx)

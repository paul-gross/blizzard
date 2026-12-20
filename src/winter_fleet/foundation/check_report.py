"""Versioned shell evidence shared by runner and hub. Only process status determines the outcome."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass, fields
from typing import Literal, Self, cast

from winter_fleet.foundation.check_definitions import valid_check_slug
from winter_fleet.foundation.roles import domain_model

STREAM_LIMIT = 8192


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("duplicate check-report field")
    return values


def _object(value: object, model: type[Tail | Result | Report]) -> dict[str, object]:
    if not isinstance(value, dict) or value.keys() != {field.name for field in fields(model)}:
        raise ValueError(f"invalid {model.__name__} fields")
    return cast(dict[str, object], value)


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("expected text")
    value.encode("utf-8")  # Reject unpaired surrogates escaped in the input JSON.
    return value


def _optional_text(value: object) -> str | None:
    return None if value is None else _text(value)


def _flag(value: object) -> bool:
    if not isinstance(value, bool):
        raise ValueError("expected boolean")
    return value


@domain_model
@dataclass(frozen=True)
class Tail:
    """The byte suffix of one output stream, decoded after truncation."""

    text: str
    truncated: bool

    @classmethod
    def decode(cls, value: object) -> Self:
        data = _object(value, cls)
        text = _text(data["text"])
        # A replacement character may represent just one invalid source byte.
        if len(text.replace("\ufffd", "?").encode("utf-8")) > STREAM_LIMIT:
            raise ValueError("check output exceeds the stream limit")
        return cls(text=text, truncated=_flag(data["truncated"]))

    @classmethod
    def from_bytes(cls, data: bytes, limit: int) -> Self:
        if limit < 0:
            raise ValueError("tail limit must be nonnegative")
        start = max(0, len(data) - limit)
        return cls(text=data[start:].decode("utf-8", errors="replace"), truncated=start > 0)


@domain_model
@dataclass(frozen=True)
class Result:
    """One workspace or repository check in execution order."""

    repository_id: str | None
    repository_slug: str | None
    repository_name: str | None
    slug: str
    exit_code: int | None
    timed_out: bool
    passed: bool
    stdout: Tail
    stderr: Tail

    @classmethod
    def decode(cls, value: object) -> Self:
        data = _object(value, cls)
        code = data["exit_code"]
        if code is not None and not isinstance(code, int):
            raise ValueError("invalid exit code")
        return cls(
            repository_id=_optional_text(data["repository_id"]),
            repository_slug=_optional_text(data["repository_slug"]),
            repository_name=_optional_text(data["repository_name"]),
            slug=_text(data["slug"]),
            exit_code=code,
            timed_out=_flag(data["timed_out"]),
            passed=_flag(data["passed"]),
            stdout=Tail.decode(data["stdout"]),
            stderr=Tail.decode(data["stderr"]),
        )

    def __post_init__(self) -> None:
        if self.exit_code is not None and type(self.exit_code) is not int:
            raise ValueError("invalid exit code")
        if not valid_check_slug(self.slug):
            raise ValueError("invalid check slug")
        identity = (self.repository_id, self.repository_slug, self.repository_name)
        if any(part is not None for part in identity) and not all(part and part.strip() for part in identity):
            raise ValueError("repository identity must be complete or all null")
        if self.timed_out is not (self.exit_code is None):
            raise ValueError("only a timeout has no exit code")
        if self.passed is not (self.exit_code == 0):
            raise ValueError("passed must agree with exit status")


def _reduce(results: Sequence[Result]) -> tuple[Literal["pass", "fail"], str]:
    total = len(results)
    passed = sum(result.passed for result in results)
    return (
        "pass" if passed == total else "fail",
        f"{passed}/{total} checks passed" if total else "No checks run",
    )


@domain_model
@dataclass(frozen=True)
class Report:
    """The single check-report asset submitted for a completed shell visit."""

    version: Literal[1]
    outcome: Literal["pass", "fail"]
    summary: str
    results: tuple[Result, ...]

    @classmethod
    def from_results(cls, results: list[Result]) -> Self:
        outcome, summary = _reduce(results)
        return cls(version=1, outcome=outcome, summary=summary, results=tuple(results))

    @classmethod
    def model_validate_json(cls, content: str) -> Self:
        """Decode the exact v1 shape, verifying the submitted aggregates against process facts."""
        try:
            data = _object(json.loads(content, object_pairs_hook=_unique_fields), cls)
        except RecursionError as exc:
            raise ValueError("check-report nested too deeply") from exc
        version = data["version"]
        if type(version) is not int or version != 1:
            raise ValueError("unsupported check-report version")
        rows = data["results"]
        if not isinstance(rows, list):
            raise ValueError("expected check results array")
        outcome = _text(data["outcome"])
        if outcome != "pass" and outcome != "fail":
            raise ValueError("invalid check outcome")
        return cls(
            version=1,
            outcome=outcome,
            summary=_text(data["summary"]),
            results=tuple(Result.decode(row) for row in cast(list[object], rows)),
        )

    def model_dump_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, allow_nan=False, separators=(",", ":"))

    def __post_init__(self) -> None:
        if type(self.version) is not int or self.version != 1:
            raise ValueError("unsupported check-report version")
        if len({(r.repository_id, r.slug) for r in self.results}) != len(self.results):
            raise ValueError("duplicate check identity")
        if (self.outcome, self.summary) != _reduce(self.results):
            raise ValueError("outcome and summary must agree with results")

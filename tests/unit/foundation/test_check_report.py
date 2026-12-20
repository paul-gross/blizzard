"""The shared report contract is strict about process facts, never output prose."""

from __future__ import annotations

import json

import pytest

from winter_fleet.foundation.check_report import Report, Result, Tail


def _result(repo: str | None, code: int | None = 0) -> Result:
    return Result(
        repository_id=repo,
        repository_slug=repo,
        repository_name="Shared" if repo else None,
        slug="test",
        exit_code=code,
        timed_out=code is None,
        passed=code == 0,
        stdout=Tail.from_bytes(b"pass" if repo else b"", 3),
        stderr=Tail.from_bytes(b"fail" if repo else b"", 4),
    )


def test_empty_and_silent_checks_pass() -> None:
    assert json.loads(Report.from_results([]).model_dump_json()) == {
        "version": 1,
        "outcome": "pass",
        "summary": "No checks run",
        "results": [],
    }
    assert Report.from_results([_result(None)]).summary == "1/1 checks passed"
    assert Report.from_results([_result("web")]).outcome == "pass"


@pytest.mark.parametrize("code", [1, -9, None])
def test_failure_survives_later_success_and_round_trip(code: int | None) -> None:
    report = Report.from_results([_result(None), _result("api", code), _result("web")])
    assert report.outcome == "fail"
    assert report.summary == "2/3 checks passed"
    assert Report.model_validate_json(report.model_dump_json()) == report
    assert report.results[1].stdout.truncated and not report.results[1].stderr.truncated
    assert Tail.from_bytes("é".encode(), 1) == Tail(text="\ufffd", truncated=True)


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_decoded_stream_must_fit_a_raw_byte_tail(stream: str) -> None:
    data = json.loads(Report.from_results([_result(None)]).model_dump_json())
    tail = data["results"][0][stream]
    for text in ("a" * 8192, "é" * 4096, "\ufffd" * 8192):
        tail["text"] = text
        Report.model_validate_json(json.dumps(data))
        tail["text"] += "x"
        with pytest.raises(ValueError, match="stream limit"):
            Report.model_validate_json(json.dumps(data))


def test_duplicate_identity_refused() -> None:
    with pytest.raises(ValueError):
        Report.from_results([_result(None), _result(None)])


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("slug", "Bad name"),
        ("repository_name", None),
        ("repository_id", ""),
        ("repository_slug", None),
        ("passed", False),
        ("passed", 1),
        ("exit_code", False),
        ("exit_code", None),
        ("timed_out", True),
        ("stdout", {"text": "Ok", "truncated": 0}),
        ("stderr", {"text": "\ud800", "truncated": False}),
        ("extra", True),
    ],
)
def test_inconsistent_result_refused(field: str, value: object) -> None:
    data = json.loads(Report.from_results([_result("api")]).model_dump_json())
    data["results"][0][field] = value
    with pytest.raises(ValueError):
        Report.model_validate_json(json.dumps(data))


@pytest.mark.parametrize(
    ("field", "value"), [("version", 2), ("version", True), ("version", 1.0), ("summary", "OK"), ("outcome", "fail")]
)
def test_forged_report_refused(field: str, value: object) -> None:
    data = json.loads(Report.from_results([]).model_dump_json())
    data[field] = value
    with pytest.raises(ValueError):
        Report.model_validate_json(json.dumps(data))


@pytest.mark.parametrize(
    "body",
    [
        "null",
        "[]",
        "{}",
        "[" * 5000,
        '{"version":1,"version":1,"outcome":"pass","summary":"No checks run","results":[]}',
    ],
)
def test_invalid_json_or_shape_refused(body: str) -> None:
    with pytest.raises(ValueError):
        Report.model_validate_json(body)

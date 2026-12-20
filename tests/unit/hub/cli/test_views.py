"""``winter_fleet.hub.cli.views.Cost`` (unit tier): one amount, ``~`` when estimated, ``+`` when partial."""

from __future__ import annotations

from winter_fleet.hub.cli.views import Cost, RunnerLine, pointer_label
from winter_fleet.wire.runner import RunnerRegistryView


def test_neither_marker_renders_a_bare_figure() -> None:
    assert Cost.of({"cost_usd": 4.00}).rendered == "$4.00"


def test_an_estimate_prefixes_a_tilde_and_folds_into_the_one_figure() -> None:
    assert Cost.of({"cost_usd": 4.00, "estimated_cost_usd": 0.05}).rendered == "~$4.05"


def test_a_partial_total_suffixes_a_plus() -> None:
    assert Cost.of({"cost_usd": 4.00, "cost_partial": True}).rendered == "$4.00+"


def test_an_estimated_partial_total_carries_both_markers() -> None:
    assert Cost.of({"cost_usd": 4.00, "estimated_cost_usd": 0.05, "cost_partial": True}).rendered == "~$4.05+"


def test_an_entirely_estimated_total_still_reads_as_estimated() -> None:
    assert Cost.of({"cost_usd": 0.0, "estimated_cost_usd": 0.07}).rendered == "~$0.07"


def test_cost_of_none_renders_a_bare_zero() -> None:
    assert Cost.of(None).rendered == "$0.00"


def test_an_estimate_of_exactly_zero_still_prefixes_a_tilde() -> None:
    assert Cost.of({"cost_usd": 4.00, "estimated_cost_usd": 0.0}).rendered == "~$4.00"


def test_a_pointer_reads_as_its_hub_rendered_label_over_everything_else() -> None:
    row: dict[str, object] = {"label": "Fix the thing", "slug": "gh", "source": "github", "ref": "12"}

    assert pointer_label(row) == "Fix the thing"


def test_a_pointer_without_a_label_reads_as_slug_hash_ref() -> None:
    assert pointer_label({"slug": "gh", "source": "github", "ref": "12"}) == "gh#12"


def test_a_pointer_with_an_empty_label_falls_through_to_the_slug() -> None:
    assert pointer_label({"label": "", "slug": "gh", "source": "github", "ref": "12"}) == "gh#12"


def test_a_pointer_without_a_slug_reads_as_source_hash_ref() -> None:
    assert pointer_label({"source": "github", "ref": "12"}) == "github#12"


def test_a_pointer_with_a_null_slug_falls_through_to_the_source() -> None:
    assert pointer_label({"label": None, "slug": None, "source": "github", "ref": "12"}) == "github#12"


def _declining(lever_kind: str, **extra: str) -> str:
    reason = {"lever": "stale", "lever_kind": lever_kind, "detail": "at 95%", **extra}
    row = RunnerRegistryView.model_validate(
        {
            "runner_id": "rn_1",
            "runner_name": "r",
            "connection": "online",
            "online": True,
            "added_at": "2026-07-16T00:00:00Z",
            "hub_paused": False,
            "declining": [reason],
        }
    )
    return RunnerLine(row).declining


def test_the_floor_is_worded_with_its_subscription_and_reset() -> None:
    line = _declining("floor", subscription="max", until="2026-07-16T13:00:00+00:00")
    assert line == " [declining: floor — max at 95%, resets 13:00Z]"


def test_a_known_non_floor_lever_reads_through_the_generic_branch() -> None:
    assert _declining("pace", until="2026-07-16T13:00:00+00:00") == " [declining: pace — at 95%, until 13:00Z]"


def test_a_lever_outside_the_vocabulary_is_worded_from_lever_kind_verbatim() -> None:
    assert _declining("some_future_lever") == " [declining: some_future_lever — at 95%]"

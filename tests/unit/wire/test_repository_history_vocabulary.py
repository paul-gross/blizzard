"""Repository history responses retain unknown values as an open vocabulary."""

import pytest
from pydantic import BaseModel, TypeAdapter

from winter_fleet.foundation.repository_history import RepositoryHistory
from winter_fleet.foundation.unrecognized import Unrecognized
from winter_fleet.wire.chunk import ChunkRepositoryTargetView
from winter_fleet.wire.queue import RepositoryTarget
from winter_fleet.wire.repository import RepositorySummary


@pytest.mark.parametrize("model", [ChunkRepositoryTargetView, RepositoryTarget, RepositorySummary])
def test_history_is_open_and_round_trips(model: type[BaseModel]) -> None:
    field = model.model_fields["history"]
    adapter = TypeAdapter(field.rebuild_annotation())
    assert adapter.validate_python("linear") == RepositoryHistory.LINEAR
    unknown = adapter.validate_python("future-rule")
    assert unknown == Unrecognized("future-rule")
    assert adapter.dump_python(unknown) == "future-rule"
    assert adapter.json_schema()["x-blizzard-open"] is True

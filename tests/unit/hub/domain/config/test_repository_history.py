"""Repository history is a required, sparse-editable configuration field."""

import pytest
from pydantic import ValidationError

from winter_fleet.foundation.repository_history import RepositoryHistory
from winter_fleet.hub.domain.config.credential_naming import CredentialId
from winter_fleet.hub.domain.config.errors import ConfigFieldError
from winter_fleet.hub.domain.config.forges import ForgeId
from winter_fleet.hub.domain.config.repositories import RepositoryEdit, RepositoryFields, merge
from winter_fleet.wire.repository import RepositoryCreateRequest


def test_history_defaults_and_sparse_edit() -> None:
    fields = RepositoryFields(ForgeId("fg_1"), "owner", "repo", "main", credential_id=CredentialId("cred_gh"))
    assert fields.history == RepositoryHistory.ANY
    changed = merge(fields, RepositoryEdit(history=RepositoryHistory.LINEAR))
    assert changed.history == RepositoryHistory.LINEAR
    assert merge(changed, RepositoryEdit()).history == RepositoryHistory.LINEAR
    with pytest.raises(ConfigFieldError):
        merge(changed, RepositoryEdit(history=None))


def test_create_rejects_unknown_history() -> None:
    body = {"slug": "repo", "owner": "owner", "repo": "repo", "base_branch": "main"}
    assert RepositoryCreateRequest.model_validate(body).history == RepositoryHistory.ANY
    assert RepositoryCreateRequest.model_validate({**body, "history": "single-commit"}).history == (
        RepositoryHistory.SINGLE_COMMIT
    )
    with pytest.raises(ValidationError):
        RepositoryCreateRequest.model_validate({**body, "history": "unknown"})

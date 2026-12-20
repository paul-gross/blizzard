"""GitHub's browser address binding, independent of credentialed API calls."""

from dataclasses import dataclass
from urllib.parse import quote

from winter_fleet.foundation.roles import adapter_model
from winter_fleet.hub.domain.config.repositories import RepositoryFields


@adapter_model
@dataclass(frozen=True)
class GitHubWebLinks:
    web_origin: str

    def branch_url(self, repository: RepositoryFields, branch_name: str) -> str:
        return f"{self.web_origin}/{repository.owner}/{repository.repo}/tree/{branch_name}"

    def commit_url(self, repository: RepositoryFields, sha: str) -> str:
        return f"{self.web_origin}/{repository.owner}/{repository.repo}/commit/{quote(sha, safe='')}"

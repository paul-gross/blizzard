"""The GitHub REST adapter behind the landing seam's three roles (package-private).

One adapter speaks to one repository with that repository's credential. It maps GitHub's vocabulary into the seam's
words and classifies every answer into the seam's failures, retrying an unavailable forge twice — after one second,
then three — and never anything else. Its client is created on the loop that first calls it, the action loop, and
closed there: :meth:`GitHubLanding.close` is the cache's synchronous close, scheduling ``aclose()`` onto that loop."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, ClassVar, NamedTuple, NoReturn
from urllib.parse import urlsplit, urlunsplit

import httpx2

from blizzard.foundation.clock import IClock
from blizzard.foundation.logging import get_logger
from blizzard.foundation.roles import adapter_model
from blizzard.foundation.untyped import as_list, as_table
from blizzard.hub.domain.config.capabilities import Capability
from blizzard.hub.domain.kernel.forge_refusals import (
    ClassifiedRefusal,
    ForgeDiagnostic,
    ForgeMintRefused,
    sanitize_forge_text,
)
from blizzard.hub.forge.internal.github_grants import variant_refusals
from blizzard.hub.forge.internal.github_reads import KeptAnswer, KeptAnswers, KeptComparisons, is_object_id
from blizzard.hub.forge.internal.github_refusals import CallCredential, classify_auth_refusal, diagnostic_of
from blizzard.hub.forge.landing import (
    OPERATION_CAPABILITY,
    BranchRule,
    BranchRules,
    Change,
    ChangeListing,
    ChangeState,
    Check,
    CheckOutcome,
    CheckSource,
    CommitEvidence,
    CommitPresence,
    CommitSummary,
    Comparison,
    ComparisonStatus,
    FileChange,
    ForgeAuthRefused,
    ForgeNotFound,
    ForgeObject,
    ForgeRateLimited,
    ForgeRejected,
    ForgeUnavailable,
    LandingOptions,
    Mergeability,
    MergeMethod,
    Rerun,
    RerunOutcome,
    TreeEntry,
    Update,
    UpdateMethod,
    UpdateOutcome,
)
from blizzard.hub.forge.registry import ForgeBinding

_log = get_logger("blizzard.hub.forge.github_landing")

# The user the hub names on the pull requests and merges it makes.
_HUB_USER = "blizzard-hub"

#: Bounds one attempt at a forge call.
ATTEMPT_TIMEOUT_SECONDS = 30.0
#: The waits before the second and third attempts at an unavailable forge.
RETRY_DELAYS_SECONDS = (1.0, 3.0)
#: How long the repository probe's answer is kept.
PROBE_MEMO = timedelta(seconds=60)

_PAGE_SIZE = 100
_PAGE_MAX = 10
#: GitHub's cap on a comparison's file list; a list this long may be cut short.
_COMPARE_FILES_MAX = 300


def _comparison_commits(payload: dict[str, Any]) -> tuple[CommitSummary, ...]:
    return tuple(CommitSummary(c["sha"], tuple(p["sha"] for p in c["parents"])) for c in payload["commits"])


#: How each refusal is worded by GitHub and the mock, matched by prefix since both append detail.
_STALE_PREFIXES = ("update is not a fast forward",)
_PROTECTED_PREFIXES = (
    "protected branch update failed",
    "cannot update this protected ref",
    "repository rule violations found",
    "required status check",
    "changes must be made through a pull request",
)
_EXISTS_PREFIXES = ("reference already exists",)
_METHOD_PREFIXES = (
    "merge commits are not allowed",
    "squash merges are not allowed",
    "rebase merges are not allowed",
)
_UNREBASEABLE_PREFIXES = ("this branch can't be rebased",)
#: How a merge refused because the head or base moved under it is worded.
_STALE_MERGE_PHRASES = ("head branch was modified", "base branch was modified")
#: The phrases naming each branch rule in a merge refusal, matched anywhere in it.
_RULE_PHRASES: tuple[tuple[str, BranchRule], ...] = (
    ("must not contain merge commits", BranchRule.LINEAR_HISTORY),
    ("verified signatures", BranchRule.SIGNATURES),
    ("approving review", BranchRule.REVIEW),
    ("review is required", BranchRule.REVIEW),
    ("code owner review", BranchRule.REVIEW),
    ("required status check", BranchRule.REQUIRED_CHECK),
)
#: Each ruleset rule type :meth:`GitHubLanding.branch_rules` reads.
_LINEAR_HISTORY_RULE = "required_linear_history"
_SIGNATURES_RULE = "required_signatures"
_REVIEW_RULE = "pull_request"
_REQUIRED_CHECKS_RULE = "required_status_checks"

_MERGEABILITY = {
    "clean": Mergeability.MERGEABLE,
    "unstable": Mergeability.MERGEABLE,
    "blocked": Mergeability.BLOCKED,
    "behind": Mergeability.BEHIND,
    "dirty": Mergeability.CONFLICTING,
    "draft": Mergeability.DRAFT,
}
_CONCLUSION_OUTCOME = {
    "success": CheckOutcome.PASSED,
    "neutral": CheckOutcome.NEUTRAL,
    "skipped": CheckOutcome.NEUTRAL,
    "failure": CheckOutcome.FAILED,
    "timed_out": CheckOutcome.FAILED,
    "action_required": CheckOutcome.FAILED,
}


@adapter_model
class _Call(NamedTuple):
    """The seam operation a request serves, and its method and route template — never the filled-in path."""

    operation: str
    endpoint: str


_ROUTE = "/repos/{owner}/{repo}"
_PROBE_ENDPOINT = f"GET {_ROUTE}"
_BRANCH_RULESETS = _Call("branch_rules", f"GET {_ROUTE}/rules/branches/{{branch}}")
_BRANCH_PROTECTION = _Call("branch_rules", f"GET {_ROUTE}/branches/{{branch}}")
_BRANCH_TIP = _Call("branch_tip", f"GET {_ROUTE}/git/ref/heads/{{branch}}")
_COMPARE = _Call("compare", f"GET {_ROUTE}/compare/{{basehead}}")
_COMMIT_EXISTS = _Call("commit_exists", f"GET {_ROUTE}/commits/{{ref}}")
_COMMIT_EVIDENCE = _Call("commit_evidence", f"GET {_ROUTE}/git/commits/{{sha}}")
_TREE_EVIDENCE = _Call("tree_evidence", f"GET {_ROUTE}/git/trees/{{sha}}")
_BLOB_EVIDENCE = _Call("blob_evidence", f"GET {_ROUTE}/git/blobs/{{sha}}")
_ADVANCE_REF = _Call("advance_ref", f"PATCH {_ROUTE}/git/refs/heads/{{branch}}")
_MERGE_INTO = _Call("merge_into", f"POST {_ROUTE}/merges")
_CREATE_REF = _Call("create_ref", f"POST {_ROUTE}/git/refs")
_DELETE_REF = _Call("delete_ref", f"DELETE {_ROUTE}/git/refs/heads/{{branch}}")
_CHANGES = _Call("changes", f"GET {_ROUTE}/pulls")
_RECENTLY_CLOSED = _Call("recently_closed", f"GET {_ROUTE}/pulls")
_OPEN_CHANGE = _Call("open_change", f"POST {_ROUTE}/pulls")
_CHANGE = _Call("change", f"GET {_ROUTE}/pulls/{{pull_number}}")
_UPDATE_FROM_BASE = _Call("update_from_base", f"PUT {_ROUTE}/pulls/{{pull_number}}/update-branch")
_LANDING_OPTIONS = _Call("landing_options", f"GET {_ROUTE}")
_REBASE_UPDATE = _Call("update_from_base", "POST /graphql")
_MERGE = _Call("merge", f"PUT {_ROUTE}/pulls/{{pull_number}}/merge")
_CHECKS = _Call("checks", f"GET {_ROUTE}/commits/{{ref}}/check-runs")
_STATUSES = _Call("checks", f"GET {_ROUTE}/commits/{{ref}}/status")
_RERUN_CHECK = _Call("rerun_check", f"POST {_ROUTE}/actions/jobs/{{job_id}}/rerun")


def mergeability_of(mergeable_state: object) -> Mergeability:
    """The named mergeable states map to their Mergeability; any other state is ``PENDING``."""
    if not isinstance(mergeable_state, str):
        return Mergeability.PENDING
    return _MERGEABILITY.get(mergeable_state, Mergeability.PENDING)


def outcome_of(status: object, conclusion: object) -> CheckOutcome:
    """A completed run's conclusion decides; a cancelled, stale, unstarted, unknown, or unfinished run waits."""
    if status != "completed" or not isinstance(conclusion, str):
        return CheckOutcome.PENDING
    return _CONCLUSION_OUTCOME.get(conclusion, CheckOutcome.PENDING)


class GitHubLanding:
    #: Every capability the seam names; held equal to ``FORGE_KIND_CAPABILITIES["github"]``.
    OFFERED: ClassVar[frozenset[Capability]] = frozenset(Capability)

    def __init__(
        self,
        binding: ForgeBinding,
        *,
        clock: IClock,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        transport: httpx2.AsyncBaseTransport | None = None,
        instrument: Callable[[httpx2.AsyncClient], None] | None = None,
    ) -> None:
        self._binding = binding
        self._repo = f"/repos/{binding.owner}/{binding.repo}"
        self._full_name = f"{binding.owner}/{binding.repo}"
        self._clock = clock
        self._sleep = sleep
        self._transport = transport
        self._instrument = instrument
        self._client: httpx2.AsyncClient | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._closing: set[asyncio.Task[None]] = set()
        self._probed: tuple[bool, datetime] | None = None
        self._answers = KeptAnswers()
        self._comparisons = KeptComparisons()

    def close(self) -> None:
        """Schedule the client's ``aclose()`` on the loop it ran on and return at once; a loop already gone drops it."""
        client, loop = self._client, self._loop
        self._client = None
        if client is None or loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._aclose, client)
        except RuntimeError:
            _log.warning("forge client dropped unclosed: its loop has stopped", api_url=self._binding.api_url)

    def _aclose(self, client: httpx2.AsyncClient) -> None:
        task = asyncio.ensure_future(client.aclose())
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    # IForgeRefs

    async def branch_tip(self, branch: str) -> str | None:
        response = await self._send("GET", f"{self._repo}/git/ref/heads/{branch}")
        # The mock forge names an absent ref with this precise 422, rather than GitHub's 404.
        missing_ref = f"ref does not resolve in {self._binding.owner}/{self._binding.repo}: {branch}"
        if response.status_code == 422 and _message(response) == missing_ref:
            return None
        if response.status_code == 404 and not await self._repository_missing(_BRANCH_TIP):
            return None
        payload = await self._answered(response, ForgeObject.BRANCH, _BRANCH_TIP)
        table = as_table(payload)
        ref = as_table(table.get("object") or {}) if table is not None else None
        sha = ref.get("sha") if ref is not None else None
        return self._text(sha, "branch tip")

    async def branch_rules(self, branch: str) -> BranchRules:
        """Folded from the branch's rulesets and its classic protection's required checks. A classic linear-history,
        signature or review rule is not read here — the merge refusal names it — so those stay ``None`` unless a
        ruleset requires them."""
        rules: list[dict[str, object]] = []
        for page in range(1, _PAGE_MAX + 1):
            listed = as_list(
                await self._read(
                    "GET",
                    f"{self._repo}/rules/branches/{branch}?per_page={_PAGE_SIZE}&page={page}",
                    ForgeObject.BRANCH,
                    _BRANCH_RULESETS,
                )
            )
            tables = [table for item in listed or () if (table := as_table(item)) is not None]
            if listed is None or len(tables) != len(listed):
                raise ForgeUnavailable(f"unreadable rules of {branch}")
            rules.extend(tables)
            if len(listed) < _PAGE_SIZE:
                break
        else:
            raise ForgeUnavailable(f"truncated rules of {branch}")
        protection = await self._read("GET", f"{self._repo}/branches/{branch}", ForgeObject.BRANCH, _BRANCH_PROTECTION)
        types = {rule.get("type") for rule in rules}
        reviewed = any(
            rule.get("type") == _REVIEW_RULE
            and _count((as_table(rule.get("parameters")) or {}).get("required_approving_review_count")) > 0
            for rule in rules
        )
        required = [*_ruleset_checks(rules), *_classic_checks(protection)]
        return BranchRules(
            linear_history=True if _LINEAR_HISTORY_RULE in types else None,
            signatures=True if _SIGNATURES_RULE in types else None,
            review=True if reviewed else None,
            required_checks=tuple(dict.fromkeys(required)),
        )

    async def compare(self, base: str, head: str, *, complete: bool = False) -> Comparison:
        fixed = is_object_id(base) and is_object_id(head)
        if fixed and (kept := self._comparisons.get(f"{base}...{head}")) is not None:
            return kept
        comparison = await self._compare(base, head, complete=complete)
        if fixed and not comparison.commits_truncated:
            self._comparisons.put(f"{base}...{head}", comparison)
        return comparison

    async def _compare(self, base: str, head: str, *, complete: bool) -> Comparison:
        payload = await self._answered(
            await self._send("GET", f"{self._repo}/compare/{base}...{head}"), ForgeObject.REVISION, _COMPARE
        )
        try:
            status = ComparisonStatus(payload["status"])
            ahead, behind = int(payload["ahead_by"]), int(payload["behind_by"])
            total = int(payload.get("total_commits", ahead))
            commits = _comparison_commits(payload)
            files = tuple(_file_change(f) for f in payload.get("files") or ())
            base_commit: dict[str, Any] = payload.get("merge_base_commit") or {}
            merge_base: str | None = base_commit.get("sha")
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ForgeUnavailable(f"unreadable comparison {base}...{head}: {exc}") from exc
        if complete and len(commits) == 250 and len(commits) < total and is_object_id(base) and is_object_id(head):
            commits = await self._comparison_pages(base, head, status, ahead, behind, total)
        return Comparison(
            status=status,
            ahead=ahead,
            behind=behind,
            merge_base=merge_base,
            commits=commits,
            commits_truncated=len(commits) < total,
            files=files,
            files_truncated=len(files) >= _COMPARE_FILES_MAX,
        )

    async def _comparison_pages(
        self, base: str, head: str, status: ComparisonStatus, ahead: int, behind: int, total: int
    ) -> tuple[CommitSummary, ...]:
        commits: list[CommitSummary] = []
        for page in range(1, _PAGE_MAX + 1):
            payload = await self._read(
                "GET",
                f"{self._repo}/compare/{base}...{head}?per_page={_PAGE_SIZE}&page={page}",
                ForgeObject.REVISION,
                _COMPARE,
            )
            try:
                if (
                    ComparisonStatus(payload["status"]) != status
                    or int(payload["ahead_by"]) != ahead
                    or int(payload["behind_by"]) != behind
                    or int(payload.get("total_commits", ahead)) != total
                ):
                    raise ValueError("comparison changed between pages")
                batch = _comparison_commits(payload)
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                raise ForgeUnavailable(f"unreadable comparison {base}...{head}: {exc}") from exc
            commits.extend(batch)
            if len({commit.revision for commit in commits}) != len(commits) or len(commits) > total:
                raise ForgeUnavailable(f"unreadable comparison {base}...{head}: inconsistent pages")
            if len(batch) < _PAGE_SIZE or len(commits) == total:
                break
        return tuple(commits)

    async def commit_exists(self, revision: str) -> CommitPresence:
        response = await self._send("GET", f"{self._repo}/commits/{revision}")
        if response.status_code == 404 and not await self._repository_missing(_COMMIT_EXISTS):
            return CommitPresence(False)
        payload = await self._answered(response, ForgeObject.REVISION, _COMMIT_EXISTS)
        return CommitPresence(True, _authored_at(payload))

    async def commit_evidence(self, revision: str) -> CommitEvidence:
        if not is_object_id(revision):
            raise ForgeUnavailable("commit evidence requires an immutable object id")
        payload = await self._read(
            "GET", f"{self._repo}/git/commits/{revision}", ForgeObject.REVISION, _COMMIT_EVIDENCE
        )
        try:
            if payload["sha"] != revision:
                raise ValueError("object id mismatch")
            author = payload["author"]
            result = CommitEvidence(
                revision,
                payload["tree"]["sha"],
                tuple(parent["sha"] for parent in payload["parents"]),
                author["name"],
                author["email"],
                author["date"],
                payload["message"],
            )
            if not is_object_id(result.tree) or any(not is_object_id(parent) for parent in result.parents):
                raise ValueError("invalid object id")
            if any(
                not _is_text(value)
                for value in (result.author_name, result.author_email, result.author_date, result.message)
            ):
                raise ValueError("invalid commit identity")
            return result
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ForgeUnavailable(f"unreadable commit evidence: {exc}") from exc

    async def tree_evidence(self, revision: str) -> tuple[TreeEntry, ...]:
        if not is_object_id(revision):
            raise ForgeUnavailable("tree evidence requires an immutable object id")
        payload = await self._read(
            "GET", f"{self._repo}/git/trees/{revision}?recursive=1", ForgeObject.REVISION, _TREE_EVIDENCE
        )
        try:
            if payload["sha"] != revision or payload["truncated"] is not False or not isinstance(payload["tree"], list):
                raise ValueError("incomplete tree")
            all_entries = tuple(TreeEntry(e["path"], e["mode"], e["type"], e["sha"]) for e in payload["tree"])
            if any(
                not all(_is_text(v) and v for v in (e.path, e.mode, e.kind))
                or not is_object_id(e.revision)
                or (e.mode, e.kind)
                not in {
                    ("040000", "tree"),
                    ("100644", "blob"),
                    ("100755", "blob"),
                    ("120000", "blob"),
                    ("160000", "commit"),
                }
                or any(part in {"", ".", ".."} for part in e.path.split("/"))
                for e in all_entries
            ):
                raise ValueError("invalid tree entry")
            if len({entry.path for entry in all_entries}) != len(all_entries):
                raise ValueError("duplicate tree entry")
            entries = tuple(e for e in all_entries if e.kind != "tree")
            # Leaf-only evidence cannot represent an empty subtree. Discarding one
            # would hide a tree transition from the rewrite proof.
            if any(
                not any(leaf.path.startswith(e.path + "/") for leaf in entries) for e in all_entries if e.kind == "tree"
            ):
                raise ValueError("empty subtree is unsupported")
            return entries
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ForgeUnavailable(f"unreadable tree evidence: {exc}") from exc

    async def blob_evidence(self, revision: str) -> bytes:
        if not is_object_id(revision):
            raise ForgeUnavailable("blob evidence requires an immutable object id")
        payload = await self._read("GET", f"{self._repo}/git/blobs/{revision}", ForgeObject.REVISION, _BLOB_EVIDENCE)
        try:
            if payload["sha"] != revision or payload["encoding"] != "base64":
                raise ValueError("invalid blob")
            data = base64.b64decode("".join(payload["content"].split()), validate=True)
            if len(data) != payload["size"]:
                raise ValueError("incomplete blob")
            return data
        except (KeyError, TypeError, ValueError, AttributeError, binascii.Error) as exc:
            raise ForgeUnavailable(f"unreadable blob evidence: {exc}") from exc

    async def advance_ref(self, branch: str, expected: str, revision: str) -> None:
        if await self.branch_tip(branch) != expected:
            raise ForgeRejected(ForgeRejected.STALE, f"{branch} is not at {expected}")
        response = await self._send(
            "PATCH", f"{self._repo}/git/refs/heads/{branch}", {"sha": revision, "force": False}, write=True
        )
        if response.status_code == 422:
            self._refuse_ref(response, _ADVANCE_REF, stale=_STALE_PREFIXES)
        await self._answered(response, ForgeObject.BRANCH, _ADVANCE_REF)

    async def merge_into(self, branch: str, revision: str, message: str) -> str | None:
        body = {"base": branch, "head": revision, "commit_message": message, "user": _HUB_USER}
        response = await self._send("POST", f"{self._repo}/merges", body, write=True)
        if response.status_code == 204:
            return None
        if response.status_code == 409:
            raise ForgeRejected(ForgeRejected.CONFLICT, _message(response))
        if response.status_code == 422:
            self._refuse_ref(response, _MERGE_INTO)
        result = await self._answered(response, ForgeObject.BRANCH, _MERGE_INTO)
        merged = as_table(result)
        return self._text(merged.get("sha") if merged is not None else None, "merge commit")

    async def create_ref(self, branch: str, revision: str) -> None:
        response = await self._send(
            "POST", f"{self._repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": revision}, write=True
        )
        if response.status_code == 422:
            if _has_prefix(_message(response), _EXISTS_PREFIXES):
                if await self.branch_tip(branch) == revision:
                    return
                raise ForgeRejected(ForgeRejected.STALE, _message(response))
            self._refuse_ref(response, _CREATE_REF)
        await self._answered(response, ForgeObject.BRANCH, _CREATE_REF)

    async def delete_ref(self, branch: str) -> None:
        response = await self._send("DELETE", f"{self._repo}/git/refs/heads/{branch}", write=True)
        if response.status_code in (404, 422) and not _has_prefix(_message(response), _PROTECTED_PREFIXES):
            return
        if response.status_code == 422:
            self._refuse_ref(response, _DELETE_REF)
        await self._answered(response, ForgeObject.BRANCH, _DELETE_REF)

    def _refuse_ref(self, response: httpx2.Response, call: _Call, stale: tuple[str, ...] = ()) -> NoReturn:
        """Raise the named reason a 422's message carries, or the forge's own words."""
        message = _message(response)
        if _has_prefix(message, stale):
            raise ForgeRejected(ForgeRejected.STALE, message)
        diagnostic = self._diagnostic(response, call)
        if _has_prefix(message, _PROTECTED_PREFIXES):
            raise ForgeRejected(ForgeRejected.PROTECTED, message, diagnostic=diagnostic)
        raise ForgeRejected(message or "HTTP 422", diagnostic=diagnostic)

    # IForgeChanges

    async def changes(self, state: ChangeListing, base: str, head: str | None = None) -> tuple[Change, ...]:
        query = f"state={state}&base={base}&sort=created&direction=desc&per_page={_PAGE_SIZE}"
        if head is not None:
            query += f"&head={self._binding.owner}:{head}"
        found: list[Change] = []
        for page in range(1, _PAGE_MAX + 1):
            listed = await self._read(
                "GET", f"{self._repo}/pulls?{query}&page={page}", ForgeObject.REPOSITORY, _CHANGES
            )
            pulls = as_list(listed)
            if pulls is None:
                raise ForgeUnavailable(f"unreadable pull request list into {base}")
            found.extend(
                change
                for change in (_change(pull) for pull in pulls)
                if change.base == base and (head is None or change.head == head)
            )
            if len(pulls) < _PAGE_SIZE:
                break
        return tuple(found)

    async def recently_closed(self, base: str, limit: int) -> tuple[Change, ...]:
        query = f"state=closed&base={base}&sort=updated&direction=desc&per_page={limit}"
        listed = await self._read("GET", f"{self._repo}/pulls?{query}", ForgeObject.REPOSITORY, _RECENTLY_CLOSED)
        pulls = as_list(listed)
        if pulls is None:
            raise ForgeUnavailable(f"unreadable pull request list into {base}")
        return tuple(change for change in (_change(pull) for pull in pulls) if change.base == base)[:limit]

    async def open_change(self, head: str, base: str, title: str, body: str) -> Change:
        body_json = {"title": title, "head": head, "base": base, "body": body, "user": _HUB_USER}
        return _change(
            await self._read("POST", f"{self._repo}/pulls", ForgeObject.BRANCH, _OPEN_CHANGE, body_json, write=True)
        )

    async def change(self, number: int) -> Change:
        return _change(await self._read("GET", f"{self._repo}/pulls/{number}", ForgeObject.CHANGE, _CHANGE))

    async def landing_options(self) -> LandingOptions:
        payload = await self._read("GET", self._repo, ForgeObject.REPOSITORY, _LANDING_OPTIONS)
        table = as_table(payload)
        keys = ("allow_merge_commit", "allow_rebase_merge", "allow_squash_merge")
        if table is None or any(not isinstance(table.get(key), bool) for key in keys):
            raise ForgeUnavailable("unreadable repository merge settings")
        methods = tuple(
            method
            for key, method in zip(keys, (MergeMethod.MERGE, MergeMethod.REBASE, MergeMethod.SQUASH), strict=True)
            if table[key]
        )
        return LandingOptions(methods, UpdateMethod.MERGE if table[keys[0]] else UpdateMethod.REBASE)

    async def update_from_base(
        self, number: int, expected_head: str, method: UpdateMethod = UpdateMethod.MERGE
    ) -> Update:
        if method == UpdateMethod.REBASE:
            return await self._rebase_from_base(number, expected_head)
        response = await self._send(
            "PUT", f"{self._repo}/pulls/{number}/update-branch", {"expected_head_sha": expected_head}, write=True
        )
        status = response.status_code
        if status < 400:
            return Update(UpdateOutcome.ACCEPTED, UpdateMethod.MERGE)
        if status in (401, 403, 404):
            await self._fail(response, ForgeObject.CHANGE, _UPDATE_FROM_BASE)
        message = _message(response)
        detail = f"HTTP {status}: {message}" if message else f"HTTP {status}"
        if status == 422 and "conflict" in message.lower():
            return Update(UpdateOutcome.CONFLICT, UpdateMethod.MERGE, detail)
        return Update(UpdateOutcome.REFUSED, UpdateMethod.MERGE, detail)

    async def _rebase_from_base(self, number: int, expected_head: str) -> Update:
        pull = await self._read("GET", f"{self._repo}/pulls/{number}", ForgeObject.CHANGE, _CHANGE)
        table = as_table(pull)
        node_id = self._text(table.get("node_id") if table is not None else None, "pull request node id")
        api = urlsplit(self._binding.api_url)
        path = api.path.rstrip("/")
        graphql_path = f"{path[:-2]}graphql" if path.endswith("/v3") else f"{path}/graphql"
        if api.netloc == "api.github.com" and not path:
            graphql_path = "/graphql"
        endpoint = urlunsplit((api.scheme, api.netloc, graphql_path, "", ""))
        body = {
            "query": "mutation($input: UpdatePullRequestBranchInput!) { "
            "updatePullRequestBranch(input: $input) { pullRequest { id } } }",
            "variables": {
                "input": {"pullRequestId": node_id, "expectedHeadOid": expected_head, "updateMethod": "REBASE"}
            },
        }
        response = await self._send("POST", endpoint, body, write=True)
        payload = await self._answered(response, ForgeObject.CHANGE, _REBASE_UPDATE)
        result = as_table(payload)
        if result is None:
            raise ForgeUnavailable("unreadable rebase update response")
        errors = as_list(result.get("errors"))
        if "errors" in result and errors is None:
            raise ForgeUnavailable("unreadable GraphQL errors")
        if errors:
            kinds = [entry.get("type") for error in errors if (entry := as_table(error)) is not None]
            messages = [entry.get("message") for error in errors if (entry := as_table(error)) is not None]
            message = sanitize_forge_text("; ".join(m for m in messages if isinstance(m, str)))
            lowered = message.lower()
            if "RATE_LIMITED" in kinds:
                resume_at = self._binding.dialect.refusal(
                    403, response.headers, f"rate limit: {message}", self._clock.now()
                )
                assert resume_at is not None
                raise ForgeRateLimited(resume_at, message or "GraphQL rebase update rate limited")
            if any(kind in {"INTERNAL_SERVER_ERROR", "SERVICE_UNAVAILABLE"} for kind in kinds):
                raise ForgeUnavailable(message or "GraphQL rebase update unavailable")
            if "conflict" in lowered:
                return Update(UpdateOutcome.CONFLICT, UpdateMethod.REBASE, message)
            if any(
                phrase in lowered for phrase in ("expected head", "head oid", "head sha", "head branch was modified")
            ):
                raise ForgeRejected(ForgeRejected.STALE, message)
            if any(word in lowered for word in ("permission", "not authorized", "resource not accessible")):
                refused = httpx2.Response(
                    403, json={"message": message}, headers=response.headers, request=response.request
                )
                await self._fail(refused, ForgeObject.CHANGE, _REBASE_UPDATE)
            raise ForgeRejected(message or "GraphQL rebase update refused")
        data = as_table(result.get("data"))
        updated = as_table(data.get("updatePullRequestBranch")) if data is not None else None
        updated_pull = as_table(updated.get("pullRequest")) if updated is not None else None
        if updated_pull is None or updated_pull.get("id") != node_id:
            raise ForgeUnavailable("unreadable rebase update response")
        return Update(UpdateOutcome.ACCEPTED, UpdateMethod.REBASE)

    async def merge(self, number: int, expected_head: str, method: MergeMethod, message: str) -> str:
        body = {"commit_message": message, "sha": expected_head, "merge_method": str(method), "user": _HUB_USER}
        response = await self._send("PUT", f"{self._repo}/pulls/{number}/merge", body, write=True)
        if response.status_code in (405, 409, 422):
            self._refuse_merge(response)
        result = await self._answered(response, ForgeObject.CHANGE, _MERGE)
        merged = as_table(result)
        if merged is not None and merged.get("merged") and isinstance(sha := merged.get("sha"), str) and sha:
            return sha
        # An ambiguous response must be reconciled by delivery, which checks that
        # the merged PR's head is still the exact revision it admitted and checked.
        raise ForgeRejected(
            _message(response) or f"pull request {number} merge response did not name a landed revision",
            diagnostic=self._diagnostic(response, _MERGE),
        )

    def _refuse_merge(self, response: httpx2.Response) -> None:
        """Raise the named reason a refused merge's message carries; return when it names none."""
        message = _message(response)
        lowered = message.lower()
        if any(phrase in lowered for phrase in _STALE_MERGE_PHRASES):
            raise ForgeRejected(ForgeRejected.STALE, message)
        if response.status_code == 405 and _has_prefix(message, _METHOD_PREFIXES):
            raise ForgeRejected(ForgeRejected.METHOD, message, diagnostic=self._diagnostic(response, _MERGE))
        if response.status_code == 405 and _has_prefix(message, _UNREBASEABLE_PREFIXES):
            raise ForgeRejected(ForgeRejected.UNREBASEABLE, message, diagnostic=self._diagnostic(response, _MERGE))
        rules = tuple(dict.fromkeys(rule for phrase, rule in _RULE_PHRASES if phrase in lowered))
        if rules or _has_prefix(message, _PROTECTED_PREFIXES):
            raise ForgeRejected(
                ForgeRejected.PROTECTED, message, diagnostic=self._diagnostic(response, _MERGE), rules=rules
            )

    # IForgeChecks

    async def checks(self, ref: str) -> tuple[Check, ...]:
        found: list[Check] = []
        for endpoint, key in (("check-runs", "check_runs"), ("status", "statuses")):
            seen = 0
            contexts: set[str] = set()
            for page in range(1, _PAGE_MAX + 1):
                payload = await self._answered(
                    await self._send("GET", f"{self._repo}/commits/{ref}/{endpoint}?per_page={_PAGE_SIZE}&page={page}"),
                    ForgeObject.REVISION,
                    _CHECKS if endpoint == "check-runs" else _STATUSES,
                )
                table = as_table(payload)
                entries = as_list(table.get(key)) if table is not None else None
                if entries is None:
                    raise ForgeUnavailable(f"unreadable {endpoint} on {ref}")
                assert table is not None
                total = table.get("total_count")
                if not isinstance(total, int) or isinstance(total, bool) or total < 0:
                    raise ForgeUnavailable(f"unreadable {endpoint} on {ref}")
                if endpoint == "status" and table.get("state") not in ("success", "failure", "error", "pending"):
                    raise ForgeUnavailable(f"unreadable status on {ref}")
                for item in entries:
                    entry = as_table(item)
                    name_key = "name" if endpoint == "check-runs" else "context"
                    if (
                        entry is None
                        or not isinstance(entry.get("id"), int)
                        or not isinstance(entry.get(name_key), str)
                        or not entry[name_key]
                    ):
                        raise ForgeUnavailable(f"unreadable {endpoint} on {ref}")
                    if endpoint == "status":
                        state = entry.get("state")
                        context = entry.get("context")
                        if (
                            not isinstance(context, str)
                            or state not in ("success", "failure", "error", "pending")
                            or context in contexts
                        ):
                            raise ForgeUnavailable(f"unreadable status on {ref}")
                        contexts.add(context)
                        target_url = entry.get("target_url")
                        found.append(
                            Check(
                                id=f"status:{entry['id']}",
                                name=context,
                                outcome={
                                    "success": CheckOutcome.PASSED,
                                    "failure": CheckOutcome.FAILED,
                                    "error": CheckOutcome.FAILED,
                                    "pending": CheckOutcome.PENDING,
                                }[state],
                                detail=state,
                                details_url=target_url if isinstance(target_url, str) else None,
                                source=CheckSource.STATUS,
                            )
                        )
                    else:
                        found.append(_check(entry))
                seen += len(entries)
                if total < seen:
                    raise ForgeUnavailable(f"unreadable {endpoint} on {ref}")
                if len(entries) < _PAGE_SIZE:
                    if seen != total:
                        raise ForgeUnavailable(f"truncated {endpoint} on {ref}")
                    break
            else:
                raise ForgeUnavailable(f"truncated {endpoint} on {ref}")
        return tuple(found)

    async def change_checks(self, number: int) -> tuple[Check, ...]:
        return await self.checks((await self.change(number)).head_revision)

    async def rerun_check(self, id: str) -> Rerun:
        if id.startswith("status:"):
            return Rerun(RerunOutcome.REFUSED, "commit statuses cannot be rerun")
        # A GitHub Actions check run's id is its job id, and a token can re-run a job; the check-run rerequest
        # route answers only the GitHub App that owns the run. A run that is no Actions job answers 404 or 422.
        response = await self._send("POST", f"{self._repo}/actions/jobs/{id}/rerun", write=True)
        status = response.status_code
        if status in (401, 403, 404, 422):
            message = _message(response)
            detail = f"HTTP {status}: {message}"
            if "already running" in message.lower():
                return Rerun(RerunOutcome.RUN_IN_PROGRESS, detail)
            return Rerun(RerunOutcome.REFUSED, detail)
        await self._answered(response, ForgeObject.CHECK, _RERUN_CHECK)
        return Rerun(RerunOutcome.ACCEPTED)

    # Answers

    async def _read(
        self,
        method: str,
        path: str,
        missing: ForgeObject,
        call: _Call,
        body: dict[str, Any] | None = None,
        *,
        write: bool = False,
    ) -> Any:
        return await self._answered(await self._send(method, path, body, write=write), missing, call)

    async def _answered(self, response: httpx2.Response, missing: ForgeObject, call: _Call) -> Any:
        """A 2xx answer's body, or the failure any other answer is — a 404 naming ``missing`` unless the probe finds
        the repository gone."""
        if response.status_code < 300:
            return _body(response)
        await self._fail(response, missing, call)

    async def _fail(self, response: httpx2.Response, missing: ForgeObject | None, call: _Call) -> NoReturn:
        """Raise the failure a non-2xx answer ``call`` got is; ``missing`` of ``None`` reads a 404 as any other
        refusal. A 401 or 403 reaching here is no rate refusal — :meth:`_attempt` has already raised those."""
        status = response.status_code
        if status in (401, 403):
            raise ForgeAuthRefused(
                classify_auth_refusal(
                    status,
                    response.headers,
                    _message(response),
                    documentation_url=_documentation_url(response),
                    operation=call.operation,
                    endpoint=call.endpoint,
                    repository=self._full_name,
                    credential=self._credential,
                    withheld=self._withheld(call),
                )
            )
        if status == 404 and missing is not None:
            if await self._repository_missing(call):
                raise ForgeNotFound(ForgeObject.REPOSITORY, self._repository_unseen())
            raise ForgeNotFound(missing)
        raise ForgeRejected(_message(response) or f"HTTP {status}", diagnostic=self._diagnostic(response, call))

    def _diagnostic(self, response: httpx2.Response, call: _Call) -> ForgeDiagnostic:
        return diagnostic_of(
            response.status_code,
            response.headers,
            _message(response),
            documentation_url=_documentation_url(response),
            operation=call.operation,
            endpoint=call.endpoint,
            repository=self._full_name,
            credential=self._credential,
        )

    @property
    def _credential(self) -> CallCredential:
        authorization = self._binding.authorization
        return CallCredential(authorization.credential_slug, authorization.binding, authorization.variant)

    def _withheld(self, call: _Call) -> bool:
        """Whether GitHub refusing ``call`` is a limit of the token's variant rather than a missing grant — a
        fine-grained token's check read, refused on a private repository — not what an installation's grant left
        unoffered, which is a missing permission."""
        capability = OPERATION_CAPABILITY.get(call.operation)
        return capability is not None and capability in variant_refusals(self._binding.authorization.variant)

    def _repository_unseen(self) -> str:
        """How a repository the forge answers 404 for is worded: a grant-scoped credential cannot see a repository its
        grant does not include, either."""
        if self._binding.authorization.grant_scoped:
            return f"{ForgeObject.REPOSITORY} not found, or the installation does not include it"
        return ""

    async def _repository_missing(self, call: _Call) -> bool:
        """Whether the repository itself answers 404 — read at most once a minute. GitHub hides a repository a
        credential cannot see, so a 404 here means it does not exist or this credential cannot reach it. A refusal
        of the probe is ``call``'s, since the probe was made for it."""
        now = self._clock.now()
        if self._probed is not None and now - self._probed[1] < PROBE_MEMO:
            return self._probed[0]
        response = await self._send("GET", self._repo)
        if response.status_code not in (200, 404):
            await self._fail(response, None, _Call(call.operation, _PROBE_ENDPOINT))
        missing = response.status_code == 404
        self._probed = (missing, now)
        return missing

    # Transport

    async def _send(
        self, method: str, path: str, body: dict[str, Any] | None = None, *, write: bool = False
    ) -> httpx2.Response:
        """One call's answer, retried while the forge is unavailable. A write holds the credential's lock around each
        attempt, never through the wait between them. A 4xx is returned for the operation to read; a 2xx body that
        needs interpreting is too."""
        for delay in (*RETRY_DELAYS_SECONDS, None):
            try:
                if write:
                    async with self._binding.write_lock():
                        return await self._attempt(method, path, body)
                if method == "GET":
                    return await self._read_conditionally(path)
                return await self._attempt(method, path, body)
            except ForgeRateLimited:
                raise
            except ForgeUnavailable:
                if delay is None:
                    raise
                await self._sleep(delay)
        raise AssertionError("unreachable")

    async def _read_conditionally(self, path: str) -> httpx2.Response:
        """A ``GET`` that sends the kept answer's ``ETag``; a ``304`` is answered from what was kept, and one with
        nothing kept to answer from is asked again unconditionally."""
        kept = self._answers.get(path)
        response = await self._attempt("GET", path, None, {"If-None-Match": kept.etag} if kept else None)
        if response.status_code == 304:
            if kept is not None:
                return _kept_response(kept, response)
            self._answers.drop(path)
            response = await self._attempt("GET", path, None)
        etag = response.headers.get("etag")
        if response.status_code < 300 and etag:
            self._answers.put(path, KeptAnswer(etag, response.status_code, response.content))
        return response

    async def _attempt(
        self, method: str, path: str, body: dict[str, Any] | None, headers: dict[str, str] | None = None
    ) -> httpx2.Response:
        try:
            response = await self._http().request(
                method,
                path,
                content=json.dumps(body).encode() if body is not None else None,
                headers=headers,
                timeout=ATTEMPT_TIMEOUT_SECONDS,
            )
        except ForgeMintRefused as exc:
            refused = exc.classified
            raise ForgeAuthRefused(
                ClassifiedRefusal(refused.refusal, replace(refused.diagnostic, repository=self._full_name))
            ) from exc
        except httpx2.HTTPError as exc:
            raise ForgeUnavailable(f"{method} {self._binding.api_url}{path}: {exc}") from exc
        if response.status_code >= 500:
            said = _message(response)
            raise ForgeUnavailable(
                f"{method} {self._binding.api_url}{path}: HTTP {response.status_code}" + (f": {said}" if said else "")
            )
        if response.status_code in (403, 429):
            now = self._clock.now()
            resume_at = self._binding.dialect.refusal(response.status_code, response.headers, _message(response), now)
            if resume_at is not None:
                raise ForgeRateLimited(resume_at, f"{method} {self._binding.api_url}{path}: rate limited")
        return response

    async def _learn(self, response: httpx2.Response) -> None:
        """The client's response hook: every answer's rate reading teaches the forge and credential's budget."""
        reading = self._binding.dialect.reading(response.headers, self._clock.now())
        if reading is not None:
            self._binding.learn(reading)

    def _http(self) -> httpx2.AsyncClient:
        if self._client is None:
            headers = {
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
            }
            self._loop = asyncio.get_running_loop()
            self._client = httpx2.AsyncClient(
                base_url=self._binding.api_url.rstrip("/"),
                headers=headers,
                auth=self._binding.authorization.auth,
                transport=self._transport,
                event_hooks={"response": [self._learn]},
            )
            if self._instrument is not None:
                self._instrument(self._client)
        return self._client

    @staticmethod
    def _text(value: object, what: str) -> str:
        if not isinstance(value, str) or not value:
            raise ForgeUnavailable(f"unreadable {what}")
        return value


def _has_prefix(message: str, prefixes: tuple[str, ...]) -> bool:
    return message.lower().startswith(prefixes)


def _is_text(value: object) -> bool:
    return isinstance(value, str)


def _kept_response(kept: KeptAnswer, answered: httpx2.Response) -> httpx2.Response:
    """The kept answer, standing in for the ``304`` that confirmed it still holds."""
    return httpx2.Response(kept.status_code, content=kept.content, request=answered.request)


def _body(response: httpx2.Response) -> Any:
    if not response.content:
        return None
    try:
        return json.loads(response.content)
    except ValueError:
        return {"message": response.content.decode(errors="replace")}


def _message(response: httpx2.Response) -> str:
    """The answer's ``message``, sanitized; empty when it has none."""
    message = _field(response, "message")
    return sanitize_forge_text(message) if message is not None else ""


def _documentation_url(response: httpx2.Response) -> str | None:
    return _field(response, "documentation_url") or None


def _field(response: httpx2.Response, name: str) -> str | None:
    table = as_table(_body(response))
    value = table.get(name) if table is not None else None
    return value if isinstance(value, str) else None


def _authored_at(payload: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(payload["commit"]["author"]["date"].replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _change(pull: Any) -> Change:
    try:
        merged = bool(pull.get("merged") or pull.get("merged_at"))
        state = ChangeState.OPEN if pull["state"] == "open" else ChangeState.MERGED if merged else ChangeState.CLOSED
        return Change(
            number=int(pull["number"]),
            head=pull["head"]["ref"],
            head_revision=pull["head"]["sha"],
            base=pull["base"]["ref"],
            base_revision=pull["base"].get("sha") or "",
            state=state,
            mergeability=mergeability_of(pull.get("mergeable_state")),
            web_url=pull.get("html_url") or "",
            merged_revision=(pull.get("merge_commit_sha") or None) if merged else None,
            closed_at=datetime.fromisoformat(pull["closed_at"].replace("Z", "+00:00"))
            if pull.get("closed_at")
            else None,
            # A listing omits it; only a single read carries the forge's answer.
            rebaseable=rebaseable if isinstance(rebaseable := pull.get("rebaseable"), bool) else None,
        )
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ForgeUnavailable(f"unreadable pull request: {exc}") from exc


def _check(run: dict[str, Any]) -> Check:
    conclusion = run.get("conclusion")
    return Check(
        id=str(run.get("id", "")),
        name=str(run.get("name", "")),
        outcome=outcome_of(run.get("status"), conclusion),
        detail=conclusion if isinstance(conclusion, str) else str(run.get("status") or ""),
        details_url=run.get("details_url") if isinstance(run.get("details_url"), str) else None,
    )


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _ruleset_checks(rules: list[dict[str, object]]) -> list[str]:
    """Each check a ``required_status_checks`` ruleset rule names."""
    names: list[str] = []
    for rule in rules:
        if rule.get("type") != _REQUIRED_CHECKS_RULE:
            continue
        parameters = as_table(rule.get("parameters"))
        checks = as_list(parameters.get("required_status_checks")) if parameters is not None else None
        for entry in checks or ():
            context = (as_table(entry) or {}).get("context")
            if not isinstance(context, str) or not context:
                raise ForgeUnavailable("unreadable required status checks rule")
            names.append(context)
    return names


def _classic_checks(branch: Any) -> list[str]:
    """Each check the branch's classic protection requires; none when it is unprotected."""
    table = as_table(branch)
    if table is None:
        raise ForgeUnavailable("unreadable branch")
    protection = as_table(table.get("protection"))
    if protection is None:
        return []
    required = as_table(protection.get("required_status_checks"))
    if required is None:
        return []
    names: list[str] = []
    for entry in as_list(required.get("checks")) or ():
        context = (as_table(entry) or {}).get("context")
        if isinstance(context, str) and context:
            names.append(context)
    for context in as_list(required.get("contexts")) or ():
        if isinstance(context, str) and context:
            names.append(context)
    return names


def _file_change(entry: dict[str, Any]) -> FileChange:
    return FileChange(
        path=entry["filename"],
        previous_path=entry.get("previous_filename"),
        status=entry.get("status") or "",
        blob=entry.get("sha"),
        patch=entry.get("patch"),
        additions=int(entry.get("additions") or 0),
        deletions=int(entry.get("deletions") or 0),
    )

"""Rehearse a seeded release's hub and runner upgrade, one baseline and backend per leg.

Upgrade the hub while its old runner works, then upgrade the runner. Walk both stores back
to the baseline and forward again. Run with ``mise run rehearsal`` and ``BLIZZARD_REHEARSAL_*`` inputs."""

from __future__ import annotations

import ast
import json
import subprocess
import time
import tomllib
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import httpx2
import yaml

from tests.rehearsal.claim_proxy import pause_on_claim
from tests.rehearsal.comparison import (
    Rows,
    project,
    response_schema,
    row_losses,
    view_mismatches,
)
from tests.rehearsal.installation import (
    FENCE_VAR,
    TICK_SECONDS,
    Host,
    Hub,
    Leg,
    baseline_daemon_port,
    point_mock_harness,
    shape_host_file,
)
from tests.rehearsal.stores import (
    baseline_contract,
    baseline_openapi,
    read_rows,
    seeded_only,
)
from tests.support.fleet_launchers import REPO, run_forge
from tests.support.fleet_world import REPO_NAME, mint_world
from tests.support.hub_tokens import opened_hub_token
from tests.support.repo_files import repo_root
from tests.support.scaffolding import (
    FIXTURE_FORGE_SECRET,
    RecordBody,
    ensure_fixture_credential,
    ensure_fixture_forge,
    ensure_fixture_secret,
    url_of,
)
from winter_fleet.foundation.runner_token_names import hub_token_variable
from winter_fleet.runner.hub.internal.token_file import HubTokenFile
from winter_fleet.tools.compat.releases import parse_release
from winter_fleet.tools.release_install import Installation
from winter_fleet.wire.route import CLAIM_PAUSED

_FIXTURE_TOKEN = "fixture-token"
_HARNESS_TOKEN = "rehearsal-harness"
_PROJECT = "rehearsal"
_CHUNK_VIEW = "/api/chunks/{chunk_id}"
_TIMEOUT = 180.0
_MOCK_RUNNER = "rn_01HK153X00KN8V0ED48ZHQNMA9"
HUB_SEED_TABLES = (
    "runner_registrations",
    "chunks",
    "lease_facts",
    "questions",
    "decisions",
    "escalations",
    "chunk_bounces",
    "artifacts",
    "usage_facts",
    "event_log",
)
RUNNER_SEED_TABLES = ("leases", "usage_facts", "local_pause_facts", "transcript_segments")

# Each chunk works its own branch, so a held PR is never pushed over by the next chunk's build.
_BUILD = (
    "import os, pathlib, subprocess\n"
    "chunk = os.environ['BLIZZARD_CHUNK_ID']\n"
    f"repo = {REPO_NAME!r}\n"
    "path = str(pathlib.Path(os.environ['BLIZZARD_ENV_WORKDIRS'].split(',')[0]) / repo)\n"
    "branch = 'rehearsal/' + chunk\n"
    "subprocess.run(['git', '-C', path, 'switch', '-C', branch], check=True)\n"
    "pathlib.Path(path, 'LANDED-' + chunk + '.md').write_text('landed\\n')\n"
    "subprocess.run(['git', '-C', path, 'add', '-A'], check=True)\n"
    "subprocess.run(['git', '-C', path, '-c', 'user.email=mock@blizzard.local', '-c', 'user.name=Mock Harness',\n"
    "                'commit', '-m', 'feat: land ' + chunk], check=True)\n"
    "subprocess.run(['git', '-C', path, 'push', 'origin', branch], check=True)\n"
    "sha = subprocess.run(['git', '-C', path, 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True)\n"
    "subprocess.run(['blizzard', 'runner', 'artifact', 'commit', '--repo', repo, '--branch', branch,\n"
    "                '--commit', sha.stdout.strip()], check=True)\n"
)


#: The first line whose hub nodes name an ``action:``; an older hub knows only ``run:``, a newer one refuses it.
_ACTIONS_LINE = (0, 3)

#: The first line whose source and repository records name a ``credential``; an older hub's name a secret, which a
#: newer one refuses.
_CREDENTIALS_LINE = (0, 6)

#: The first line whose ``runner init`` seals the runner's token in the host store; an older one's writes it to ``.env``.
_SEALED_TOKENS_LINE = (0, 6)

#: The first line whose runner reads a claim refusal's type alone; an older one's also keeps the id the refusal names.
_REFUSAL_TYPES_LINE = (0, 6)

#: The refusals whose denial carries the chunk's status, which every line reads, rather than an id.
_STATUS_REFUSALS = ("terminal", "not_ready")


def _at_least(baseline: str, line: tuple[int, int]) -> bool:
    """Whether the baseline release is on ``line`` or a later one."""
    release = parse_release(baseline)
    return release is not None and (release.major, release.minor) >= line


def _deliver_step(baseline: str) -> dict[str, Any]:
    """The deliver node's step in the baseline hub's own vocabulary."""
    if _at_least(baseline, _ACTIONS_LINE):
        return {"action": "land"}
    return {"run": [{"command": "python3 -m blizzard.hub.graphs.scripts.land_pr_ci"}]}


def _forge_access(client: httpx2.Client, baseline: str, forge: str) -> tuple[RecordBody, RecordBody]:
    """What a work source and a repository record each name to act on ``forge``, in the baseline hub's own vocabulary."""
    if _at_least(baseline, _CREDENTIALS_LINE):
        credential = ensure_fixture_credential(client, forge)
        return {"credential": credential}, {"credential": credential}
    ensure_fixture_secret(client)
    return {"secret": FIXTURE_FORGE_SECRET}, {"secret_name": FIXTURE_FORGE_SECRET}


def _graph_yaml(baseline: str) -> str:
    """Build, then deliver through a pull request that waits on the mock forge's checks."""
    return yaml.safe_dump(
        {
            "name": "default-delivery",
            "entry": "build",
            "nodes": {
                "build": {
                    "executor": "runner",
                    "prompt": _BUILD,
                    "judgement": {
                        "prompt": "verdict('pass', 'committed')\n",
                        "choices": {"pass": {"description": "Committed.", "to": "deliver"}},
                    },
                    "retries": {"max": 1, "exhausted": "escalate"},
                },
                "deliver": {
                    "executor": "hub",
                    "poll_interval": 1,
                    "poll_timeout": 3600,
                    **_deliver_step(baseline),
                    "judgement": {
                        "choices": {
                            "landed": {"description": "Merged.", "to": "done"},
                            "conflict": {"description": "Dirty.", "to": "build"},
                            "failure": {"description": "Timed out.", "to": "build"},
                            "inherited-failure": {"description": "Base red.", "to": "build"},
                        }
                    },
                },
            },
        },
        sort_keys=False,
    )


def forge_publishes(forge_bin: Path) -> bool:
    """Whether the checked-out ``blizzard-mock`` forge takes ``--listening-file`` (a baseline's own tag may not)."""
    help_text = subprocess.run(
        [str(forge_bin / "blizzard-mock-forge"), "--help"], capture_output=True, text=True
    ).stdout
    return "--listening-file" in help_text


class Rehearsal:
    """One leg's daemons, stores, and the facts recorded at step 1 that every later step is held to."""

    def __init__(
        self,
        leg: Leg,
        baseline: Installation,
        candidate: Installation,
        mock_bin: Path,
        forge_bin: Path,
        root: Path,
        db_url: str | None,
        stack: ExitStack,
    ) -> None:
        self.leg, self.baseline, self.candidate, self.mock_bin, self.root = leg, baseline, candidate, mock_bin, root
        self.forge_bin = forge_bin
        self.stack = stack
        # The hub and the work host first start under the baseline, which cannot bind ``--port 0``.
        self.hub = Hub(root / "hub", db_url, baseline_daemon_port())
        self.work = Host(root / "host", baseline_daemon_port())
        self.seed = Host(root / "seed")
        self.hub_contract = baseline_contract(repo_root(), leg.baseline, "hub")
        self.runner_contract = baseline_contract(repo_root(), leg.baseline, "runner")
        self.openapi = baseline_openapi(repo_root(), leg.baseline)
        self.landed: list[str] = []

    def run(self) -> None:
        world = mint_world(self.mock_bin, self.root / "scratch")
        self.workspace = world.workspace
        self.forge = self.stack.enter_context(
            run_forge(
                self.forge_bin,
                world.origins,
                pinned_port=None if forge_publishes(self.forge_bin) else baseline_daemon_port(),
            )
        )
        self.forge_api = url_of(self.forge)
        self.stack.callback(self.work.stop)
        self.stack.callback(self.hub.stop)
        self.seed_the_baseline()
        self.upgrade_the_hub()
        self.keep_the_old_runner()
        self.upgrade_the_runner()
        self.walk_the_stores()

    # ------------------------------------------------------------------ the journey

    def seed_the_baseline(self) -> None:
        step = "1 seed the baseline"
        # Only registered tokens authenticate, so every later forge call proves the hub still sends the baseline's token.
        assert self.forge.post("/_levers/strict_tokens", json={}).status_code == 200
        for token in (_FIXTURE_TOKEN, _HARNESS_TOKEN):
            registered = {"token": token, "token_kind": "classic", "scopes": ["repo"]}
            assert self.forge.post("/_levers/register_token", json=registered).status_code == 200
        self.hub.init(self.baseline)
        client = self._client(self.hub.start(self.baseline))
        hub_before = read_rows(self.hub.store_url, self.hub_contract)
        self.seed.init(self.baseline, self.hub.url)
        runner_before = read_rows(self.seed.store_url, self.runner_contract)
        self._seed_stores(step)
        seeded = new_seed_rows(read_rows(self.hub.store_url, self.hub_contract), hub_before)
        self.seeded_hub_keys = {table: set(rows) for table, rows in seeded.items()}
        self.seed_rows = new_seed_rows(read_rows(self.seed.store_url, self.runner_contract), runner_before)
        for store, rows, required in (
            ("hub", seeded, HUB_SEED_TABLES),
            ("runner", self.seed_rows, RUNNER_SEED_TABLES),
        ):
            missing = missing_seed_tables(rows, required)
            if missing:
                raise self._fail(step, f"{store} seed table {missing[0]} is empty")
        if not any(row["runner_id"] == repr(_MOCK_RUNNER) for row in seeded["runner_registrations"].values()):
            raise self._fail(step, f"hub seed table runner_registrations lacks {_MOCK_RUNNER}")
        self.seeded_chunks = [ast.literal_eval(row["chunk_id"]) for row in seeded.get("chunks", {}).values()]
        self.stand_up_the_project(client)
        self.work.scaffold(self.baseline)
        shape_host_file(
            self.work, name="rehearsal-work", hub_url=self.hub.url, project=_PROJECT,
            workspace=self.workspace, mock_bin=self.mock_bin,
        )  # fmt: skip
        self.workspace_id = tomllib.loads((self.work.dir / "blizzard-host.toml").read_text())["workspace"][0]["id"]
        self.work.init(self.baseline, self.hub.url)
        self.work.start(self.baseline, self.hub.url)
        assert self.forge.post("/_levers/checks_pending", json={"repo": REPO}).status_code == 200
        self.held = self.ingest(client, "held in delivering")
        self._await(
            client,
            self.held,
            step,
            "held in delivering",
            lambda d: d["status"] == "delivering" and d["pending"] is not None,
        )
        self.fingerprints = self._views(client)

    def _seed_stores(self, step: str) -> None:
        def create(store: str, verb: str, *args: str) -> str:
            target = ["--url", self.hub.store_url] if store == "hub" else ["--dir", str(self.seed.dir)]
            command = [str(self.mock_bin / "blizzard-mock-data"), "create", verb, "--store", store, *target, *args]
            result = subprocess.run(command, capture_output=True, text=True, check=False)
            if result.returncode:
                raise self._fail(step, f"create {verb} ({store}) failed:\n{result.stdout}\n{result.stderr}")
            return result.stdout.strip()

        runner = tomllib.loads((self.seed.dir / "blizzard-host.toml").read_text())["runner"][0]["id"]
        create("hub", "runner", "--runner-id", _MOCK_RUNNER)
        create("hub", "graph")
        chunk = create("hub", "chunk", "--status", "ready", "--runner-id", runner)
        create("hub", "chunk", "--status", "ready", "--runner-id", runner)
        create("hub", "lease", "--chunk", chunk, "--runner-id", runner)
        create("hub", "question", "--chunk", chunk, "--text", "Rehearsal question")
        create("hub", "decision", "--chunk", chunk, "--choice", "continue", "--node", "build")
        create("hub", "escalation", "--chunk", chunk)
        create("hub", "bounce", "--chunk", chunk)
        create(
            "hub",
            "artifact",
            "--chunk",
            chunk,
            "--name",
            "seed",
            "--kind",
            "asset",
            "--content",
            "seed",
            "--node",
            "build",
        )
        usage = ("--chunk", chunk, "--kind", "spawn", "--model", "seed", "--input-tokens", "1", "--no-cost")
        create("hub", "usage", *usage, "--node", "build")
        create("hub", "event", "--chunk", chunk, "--kind", "seed", "--severity", "info", "--message", "seed")
        create("runner", "lease", "--chunk", chunk)
        leases = read_rows(self.seed.store_url, self.runner_contract)["leases"]
        lease = ast.literal_eval(next(iter(leases.values()))["lease_id"])
        create("runner", "usage", *usage, "--node", "build", "--epoch", "1", "--lease-id", lease)
        create("runner", "runner-pause", "--local")
        create(
            "runner",
            "transcript-segment",
            "--chunk",
            chunk,
            "--node",
            "build",
            "--lease-id",
            lease,
            "--session-id",
            "seed-session",
        )

    def upgrade_the_hub(self) -> None:
        step = "2 upgrade the hub"
        self.hub.stop()
        self.hub_rows = self._seeded_hub_rows()
        self.migrate(step, self.hub.migrate(self.candidate), "hub migrate")
        client = self._client(self.hub.start(self.candidate))
        self._hold_views(client, step)
        probe = subprocess.run(
            [str(self.baseline.bin_dir / "python"), "-I", str(Path(__file__).with_name("release_chunks.py")),
             self.hub.url],
            env=self.baseline.env(), capture_output=True, text=True, check=False, timeout=120,
        )  # fmt: skip
        if probe.returncode:
            raise self._fail(step, f"release chunk-page probe failed:\n{probe.stdout}\n{probe.stderr}")
        self._hold_the_carried_credentials(client, step)

    def _hold_the_carried_credentials(self, client: httpx2.Client, step: str) -> None:
        """The baseline's repository and source each name a ``github.token`` credential after the upgrade."""
        for route in (f"/api/repositories/{REPO_NAME}", f"/api/work-sources/{REPO_NAME}"):
            record = client.get(route)
            assert record.status_code == 200, record.text
            slug = record.json().get("credential_slug")
            if not slug:
                raise self._fail(step, f"{route} names no credential after the carry-over")
            binding = client.get(f"/api/credentials/{slug}").json().get("binding")
            if binding != "github.token":
                raise self._fail(step, f"{route} carried over onto credential {slug!r} bound {binding!r}")

    def keep_the_old_runner(self) -> None:
        step = "3 keep the old runner"
        client = self._client(httpx2.Client(base_url=self.hub.url, timeout=30.0))
        settings = client.get("/api/admin/settings")
        if settings.status_code != 200:
            raise self._fail(step, f"reading live settings failed: {settings.status_code} {settings.text}")
        edited = client.patch(
            "/api/admin/settings",
            headers={"If-Match": str(settings.json()["revision"])},
            json={"set": {"action_pass_seconds": 5}},
        )
        if edited.status_code != 200:
            raise self._fail(step, f"writing live settings failed: {edited.status_code} {edited.text}")
        current = client.get("/api/admin/settings")
        if current.status_code != 200 or not any(
            setting["key"] == "action_pass_seconds" and setting["value"] == 5 for setting in current.json()["settings"]
        ):
            raise self._fail(step, f"live setting not retained: {current.status_code} {current.text}")
        assert self.forge.delete("/_levers/checks_pending", params={"repo": REPO}).status_code == 200
        self._await_landed(client, self.ingest(client, "the baseline runner against the candidate hub"), step)
        self._await_landed(client, self.held, step)
        self._rehearse_refusals(client, step)

    def _rehearse_refusals(self, client: httpx2.Client, step: str) -> None:
        routes = ("/api/fleet/routes", "/api/hosts", "/api/fleet/chunks/{chunk_id}/release")
        paths = self.openapi.get("paths", {})
        (self.root / "release-refusal-routes.json").write_text(
            json.dumps({route: "available" if route in paths else "unavailable" for route in routes}, indent=2) + "\n"
        )
        token = self._baseline_runner_token()
        if not token:
            raise self._fail(step, "baseline runner has no token")
        identity = client.get("/api/fleet/identity", headers={"Authorization": f"Bearer {token}"})
        assert identity.status_code == 200, identity.text
        runner_id = identity.json()["runner_id"]
        self._release_refusal_probe(token, self.held, "terminal", "done", step)
        self._other_claim_refusals(client, token, runner_id, step)

        self.work.stop()
        host_file = self.work.dir / "blizzard-host.toml"
        original = host_file.read_text()
        with pause_on_claim(self.hub.url, runner_id) as (proxy, observed, answers):
            host_file.write_text(original.replace(f'hub_url = "{self.hub.url}"', f'hub_url = "{proxy}"'))
            try:
                self.work.start(self.baseline, proxy)
                waiting = self.ingest(client, "claim refused in flight")
                if not observed.wait(_TIMEOUT):
                    raise self._fail(step, "runner never sent a claim through the pause proxy")
                assert answers[0][0] == 403, answers
                if _at_least(self.leg.baseline, _REFUSAL_TYPES_LINE):
                    assert answers[0][1]["type"] == CLAIM_PAUSED, answers
                else:
                    assert answers[0][1]["chunk_id"] == waiting, answers
                    assert answers[0][1]["runner_id"] == runner_id, answers
                with httpx2.Client(base_url=f"http://127.0.0.1:{self.work.port}", timeout=30.0) as runner:
                    self._await_runner_pause(runner, runner_id, True, step)
                    detail = client.get(f"/api/chunks/{waiting}").json()
                    assert detail["status"] == "ready" and detail["route"] is None, detail
                    self._release_refusal_probe(token, waiting, "paused", runner_id, step)
                    log = self.work.dir / "daemon.log"
                    events = [json.loads(line) for line in log.read_text().splitlines() if line.startswith("{")]
                    assert any(
                        event.get("event") == "route claim denied — the hub refused this runner"
                        and event.get("chunk_id") == waiting
                        for event in events
                    ), "runner did not classify the in-flight refusal"
                    resumed = client.post(f"/api/runners/{runner_id}/resume", json={"by": "rehearsal"})
                    assert resumed.status_code == 200, resumed.text
                    self._await_runner_pause(runner, runner_id, False, step)
                self._await_landed(client, waiting, step)
            finally:
                self.work.stop()
                host_file.write_text(original)
        self.work.start(self.baseline, self.hub.url)

    def _baseline_runner_token(self) -> str:
        """The work runner's hub token, read from where the baseline's ``runner init`` put it; ``""`` for none."""
        if not _at_least(self.leg.baseline, _SEALED_TOKENS_LINE):
            return HubTokenFile.of(self.work.dir, hub_token_variable("rehearsal-work")).held()
        runner = tomllib.loads((self.work.dir / "blizzard-host.toml").read_text())["runner"][0]["id"]
        return opened_hub_token(self.work.dir, self.work.store_url, runner, environ={}).value

    def _other_claim_refusals(self, client: httpx2.Client, token: str, runner_id: str, step: str) -> None:
        self.work.stop()
        not_ready = self.ingest(client, "not ready", promote=False)
        self._release_refusal_probe(token, not_ready, "not_ready", "not_ready", step)

        prerequisite = self.ingest(client, "prerequisite", promote=False)
        dependent = self.ingest(client, "dependent", promote=False)
        edge = {"prerequisite_chunk_id": prerequisite, "by": "rehearsal"}
        declared = client.post(f"/api/chunks/{dependent}/dependencies", json=edge)
        assert declared.status_code == 202, declared.text
        assert client.post(f"/api/chunks/{dependent}/promote").status_code == 202
        self._release_refusal_probe(token, dependent, "dependency", prerequisite, step)

        incompatible = self.ingest(client, "incompatible", promote=False)
        patched = client.patch(f"/api/chunks/{incompatible}", json={"default_harnesses": ["unavailable-harness"]})
        assert patched.status_code == 202, patched.text
        assert client.post(f"/api/chunks/{incompatible}/promote").status_code == 202
        self._release_refusal_probe(token, incompatible, "incompatible", runner_id, step)

        conflict = self.ingest(client, "conflict")
        claim = client.post(
            "/api/fleet/routes", headers={"Authorization": f"Bearer {token}"},
            json={"chunk_id": conflict, "workspace_id": self.workspace_id, "environment_ids": ["env-1"]},
        )  # fmt: skip
        assert claim.status_code == 201, claim.text
        self._release_refusal_probe(token, conflict, "conflict", runner_id, step)
        for chunk in (not_ready, prerequisite, dependent, incompatible, conflict):
            stopped = client.post(f"/api/chunks/{chunk}/stop", json={"by": "rehearsal"})
            assert stopped.status_code == 202, stopped.text
        self.work.start(self.baseline, self.hub.url)

    def _release_refusal_probe(self, token: str, chunk: str, expected: str, value: str, step: str) -> None:
        """Hold the release client to reading the refusal as ``expected``, carrying ``value`` where its line keeps it."""
        if expected not in _STATUS_REFUSALS and _at_least(self.leg.baseline, _REFUSAL_TYPES_LINE):
            value = ""
        probe = subprocess.run(
            [str(self.baseline.bin_dir / "python"), "-I", str(Path(__file__).with_name("release_refusals.py")),
             self.hub.url, chunk, expected, value, self.workspace_id],
            input=token, env=self.baseline.env(), capture_output=True, text=True, check=False, timeout=60,
        )  # fmt: skip
        if probe.returncode:
            raise self._fail(step, f"release client {expected} probe failed:\n{probe.stdout}\n{probe.stderr}")

    def _await_runner_pause(self, runner: httpx2.Client, runner_id: str, paused: bool, step: str) -> None:
        deadline = time.monotonic() + _TIMEOUT
        while time.monotonic() < deadline:
            response = runner.get(f"/runners/{runner_id}/api/runner")
            if response.status_code == 200 and response.json().get("pause", {}).get("hub") is paused:
                return
            time.sleep(0.5)
        raise self._fail(step, f"runner did not mirror hub_paused={paused}")

    def upgrade_the_runner(self) -> None:
        step = "4 upgrade the runner"
        self.work.stop()
        for host in (self.work, self.seed):
            self.migrate(step, host.migrate(self.candidate), f"runner migrate {host.dir.name}")
        point_mock_harness(self.work, self.forge_bin)
        self.work.start(self.candidate, self.hub.url)
        client = self._client(httpx2.Client(base_url=self.hub.url, timeout=30.0))
        self._await_landed(client, self.ingest(client, "the candidate runner"), step)
        self._rehearse_the_seeded_interval(step)
        self._rehearse_seeded_settings(step)

    def _rehearse_the_seeded_interval(self, step: str) -> None:
        """A host whose file states no tick_seconds keeps the variable's interval: the upgrade seeds it as the host's
        entry, and the host is seen ticking at it."""
        with httpx2.Client(base_url=f"http://127.0.0.1:{self.work.port}", timeout=30.0) as api:
            view = api.get("/api/host/settings")
            if view.status_code != 200:
                raise self._fail(step, f"GET /api/host/settings answered {view.status_code}: {view.text}")
            row = next(row for row in view.json()["settings"] if row["key"] == "tick_seconds")
            if (row["value"], row["source"]) != (TICK_SECONDS, "entry"):
                raise self._fail(step, f"the variable's interval was not seeded as the host's entry: {row}")
            runner_id = api.get("/api/host/runners").json()["items"][0]["runner_id"]
            # Observed, not inferred: distinct last-tick stamps, against a default interval a hundred times longer.
            ticks: list[str] = []
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and len(ticks) < 6:
                stamp = api.get(f"/runners/{runner_id}/api/runner").json().get("last_tick_at")
                if stamp is not None and stamp not in ticks:
                    ticks.append(stamp)
                time.sleep(TICK_SECONDS / 3)
        if len(ticks) < 6:
            raise self._fail(step, f"the host ticked {len(ticks)} times in 5s, not every {TICK_SECONDS}s: {ticks}")

    def _rehearse_seeded_settings(self, step: str) -> None:
        """The first candidate boot seeds the authored file once; an unset remains authoritative."""
        host_file = self.work.dir / "blizzard-host.toml"
        original = host_file.read_text()
        with httpx2.Client(base_url=f"http://127.0.0.1:{self.work.port}", timeout=30.0) as api:
            runners = api.get("/api/host/runners")
            assert runners.status_code == 200, runners.text
            runner_id = runners.json()["items"][0]["runner_id"]
            route = f"/runners/{runner_id}/api/settings"

            def settings() -> dict[str, Any]:
                response = api.get(route)
                assert response.status_code == 200, response.text
                return response.json()

            def entry(view: dict[str, Any]) -> dict[str, Any]:
                return next(row for row in view["settings"] if row["key"] == "worker.env_passthrough")

            seeded = settings()
            assert entry(seeded)["source"] == "entry"
            assert entry(seeded)["value"] == [FENCE_VAR]
            response = api.patch(
                route, headers={"If-Match": str(seeded["revision"])}, json={"unset": ["worker.env_passthrough"]}
            )
            assert response.status_code == 200, response.text
            self.work.stop()
            try:
                host_file.write_text(
                    original.replace(f'env_passthrough = ["{FENCE_VAR}"]', 'env_passthrough = ["EDITED_AFTER_SEED"]')
                )
                self.work.start(self.candidate, self.hub.url)
                after = entry(settings())
                assert after["source"] == "default", (step, after)
                assert after["value"] == [], (step, after)
                current = settings()
                restored = api.patch(
                    route,
                    headers={"If-Match": str(current["revision"])},
                    json={"set": {"worker.env_passthrough": [FENCE_VAR]}},
                )
                assert restored.status_code == 200, restored.text
            finally:
                host_file.write_text(original)

    # ------------------------------------------------------------------ the store walk

    def walk_the_stores(self) -> None:
        step = "walk down"
        self.hub.stop()
        self.work.stop()
        hub_head, runner_head = self.hub_contract["head_revision"], self.runner_contract["head_revision"]
        self.migrate(step, self.hub.migrate(self.candidate, down=hub_head), f"hub migrate --down {hub_head}")
        for host in (self.work, self.seed):
            self.migrate(step, host.migrate(self.candidate, down=runner_head), f"runner migrate --down {runner_head}")
        losses = [
            *(f"hub store: {loss}" for loss in row_losses(self.hub_rows, self._seeded_hub_rows())),
            *(f"seed runner store: {loss}" for loss in row_losses(self.seed_rows, read_rows(self.seed.store_url, self.runner_contract))),
        ]  # fmt: skip
        if losses:
            raise self._fail(step, "seeded rows lost on the walk back:\n" + "\n".join(losses))
        client = self._client(self.hub.start(self.baseline))
        point_mock_harness(self.work, self.mock_bin)
        self.work.start(self.baseline, self.hub.url)
        self._hold_views(client, step)
        for chunk_id in self.landed:
            detail = client.get(f"/api/chunks/{chunk_id}").json()
            if detail.get("status") != "done" or detail.get("landed") is not True:
                raise self._fail(
                    step, f"chunk {chunk_id} landed before the walk reads back as {detail.get('status')!r}"
                )
        # The seeded version walks back as the baseline wrote it — from 0.2, carried onto `land` and back to its `run:`.
        carried = self.ingest(client, "the baseline hub on the walked-back version")
        pinned = client.get(f"/api/chunks/{carried}").json().get("graph_id")
        if pinned != self.graph_id:
            raise self._fail(step, f"chunk {carried} pinned {pinned!r}, not the carried version {self.graph_id!r}")
        self._await_landed(client, carried, step)

        step = "walk forward"
        self.hub.stop()
        self.work.stop()
        self.migrate(step, self.hub.migrate(self.candidate), "hub migrate")
        for host in (self.work, self.seed):
            self.migrate(step, host.migrate(self.candidate), f"runner migrate {host.dir.name}")
        self.hub.start(self.candidate).close()
        point_mock_harness(self.work, self.forge_bin)
        self.work.start(self.candidate, self.hub.url)

    # ------------------------------------------------------------------ helpers

    def stand_up_the_project(self, client: httpx2.Client) -> None:
        """The journey's own project, source, and repository, so the working runner never claims a seeded chunk."""
        created = client.post("/api/projects", json={"name": "Rehearsal", "slug": _PROJECT})
        assert created.status_code == 201, created.text
        forge = ensure_fixture_forge(client, self.forge_api)
        source_access, repository_access = _forge_access(client, self.leg.baseline, forge)
        source = {
            "slug": REPO_NAME,
            "provider": "github",
            "locator": REPO,
            "forge": forge,
            "annotate": False,
            **source_access,
        }
        sourced = client.post("/api/work-sources", json=source)
        assert sourced.status_code == 201, sourced.text
        assert client.put(f"/api/projects/{_PROJECT}/source-links/{source['slug']}").status_code == 200
        owner, _, repo = REPO.partition("/")
        repository = {
            "slug": repo,
            "forge": forge,
            "owner": owner,
            "repo": repo,
            "base_branch": "main",
            **repository_access,
        }
        recorded = client.post("/api/repositories", json=repository)
        assert recorded.status_code == 201, recorded.text
        assert client.put(f"/api/projects/{_PROJECT}/repository-links/{repo}").status_code == 200
        minted = client.post("/api/graphs", json={"definition_yaml": _graph_yaml(self.leg.baseline)})
        assert minted.status_code == 201, minted.text
        self.graph_id = minted.json()["graph_id"]

    def ingest(self, client: httpx2.Client, title: str, *, promote: bool = True) -> str:
        issue = self.forge.post(
            f"/repos/{REPO}/issues",
            json={"title": title, "body": title},
            headers={"Authorization": f"Bearer {_HARNESS_TOKEN}"},
        )
        assert issue.status_code == 201, issue.text
        ingested = client.post(
            "/api/chunks", json={"tokens": [f"{REPO_NAME}:{issue.json()['number']}"], "project": _PROJECT}
        )
        assert ingested.status_code == 201, ingested.text
        chunk_id = ingested.json()["chunk_id"]
        if promote:
            assert client.post(f"/api/chunks/{chunk_id}/promote").status_code == 202
        return chunk_id

    def _await(
        self, client: httpx2.Client, chunk_id: str, step: str, what: str, done: Callable[[dict[str, Any]], bool]
    ) -> dict[str, Any]:
        deadline = time.monotonic() + _TIMEOUT
        detail: dict[str, Any] = {}
        while time.monotonic() < deadline:
            response = client.get(f"/api/chunks/{chunk_id}")
            if response.status_code == 200:
                detail = response.json()
                if done(detail):
                    return detail
            time.sleep(0.5)
        raise self._fail(step, f"chunk {chunk_id} never reached {what}; last status {detail.get('status')!r}")

    def _await_landed(self, client: httpx2.Client, chunk_id: str, step: str) -> None:
        self._await(client, chunk_id, step, "done and landed", lambda d: d["status"] == "done" and d["landed"] is True)
        self.landed.append(chunk_id)

    def _views(self, client: httpx2.Client) -> dict[str, Any]:
        schema = response_schema(self.openapi, _CHUNK_VIEW)
        views: dict[str, Any] = {}
        for chunk_id in self.seeded_chunks:
            response = client.get(f"/api/chunks/{chunk_id}")
            views[chunk_id] = project(response.json(), schema, self.openapi) if response.status_code == 200 else None
        return views

    def _hold_views(self, client: httpx2.Client, step: str) -> None:
        mismatches = view_mismatches(self.fingerprints, self._views(client))
        if mismatches:
            raise self._fail(step, "seeded chunk views changed:\n" + "\n".join(mismatches))

    def _seeded_hub_rows(self) -> Rows:
        rows = read_rows(self.hub.store_url, self.hub_contract)
        return {
            table: {key: values for key, values in rows.get(table, {}).items() if key in keys}
            for table, keys in self.seeded_hub_keys.items()
        }

    def migrate(self, step: str, done: subprocess.CompletedProcess[str], what: str) -> None:
        if done.returncode != 0:
            raise self._fail(step, f"{what} failed:\n{done.stdout}\n{done.stderr}")

    def _client(self, client: httpx2.Client) -> httpx2.Client:
        self.stack.callback(client.close)
        return client

    def _fail(self, step: str, detail: str) -> AssertionError:
        logs = "\n".join(f"{log}:\n{_tail(log)}" for log in (self.hub.dir / "daemon.log", self.work.dir / "daemon.log"))
        return self.leg.fail(step, f"{detail}\n{logs}")


def _tail(path: Path, lines: int = 20) -> str:
    return "\n".join(path.read_text().splitlines()[-lines:]) if path.is_file() else "<no log>"


def new_seed_rows(after: Rows, before: Rows) -> Rows:
    return seeded_only(
        {
            table: {key: row for key, row in rows.items() if key not in before.get(table, {})}
            for table, rows in after.items()
        }
    )


def missing_seed_tables(rows: Rows, required: tuple[str, ...]) -> list[str]:
    return [table for table in required if not rows.get(table)]

"""Scaffolding for the kill-9 sweep (``blizzard:crash-sweep``).

The sweep runs the daemons as **real subprocesses** so a crash point can SIGKILL a whole
process the way ``kill -9`` would. It reuses the platform stack (mock forge + mock harness +
fixture workspace + real hub/runner) and arms a registry crash point via the environment.
"""

from __future__ import annotations

import contextlib
import dataclasses
import os
import subprocess
import sys
import time
from collections.abc import Generator, Sequence
from dataclasses import dataclass
from pathlib import Path

import httpx2
from sqlalchemy import Connection, select

from tests.support.fleet_launchers import WORKER_BIN
from tests.support.fleet_world import REPO_NAME, basic_workspace, scripted_build
from tests.support.harness_sections import claude_code, opencode, sections
from tests.support.host_files import (
    init_runner_environment,
    load_runner_config,
    sampler_without_credentials,
    state_tick_seconds,
    write_host_file,
)
from tests.support.runner_fakes import (
    runner_store_errors,
)
from tests.support.runner_join import join_runner, runner_spawn_env
from tests.support.scaffolding import (
    LISTENING_FILE,
    RecordBody,
    await_listening_url,
    create_repositories,
    create_work_sources,
    ensure_fixture_forge,
    fixture_repositories,
    fixture_work_source,
    listening_args,
    published_port,
    spawn_daemon,
    write_mock_harness_credentials,
)
from winter_fleet.foundation.clock import SystemClock
from winter_fleet.foundation.store.engine import create_engine_from_url
from winter_fleet.runner.config import RunnerConfig
from winter_fleet.runner.route_paths import runner_prefix
from winter_fleet.runner.store import schema as runner_schema
from winter_fleet.runner.store.wiring import build_host_stores

OWNER = "blizzard"
REPO = f"{OWNER}/{REPO_NAME}"

# A brisk tick so a scenario converges in seconds, not the daemon's 30s production cadence.
TICK_SECONDS = 0.3


def default_work_sources(forge: str) -> tuple[RecordBody, ...]:
    """The one source the crash sweep's ``build -> deliver`` scenarios ingest against, on ``forge``."""
    return (fixture_work_source(REPO_NAME, REPO, forge),)


# Env var names the crash mechanism and the mock-harness fence read.
ENV_CRASH_POINT = "BLIZZARD_CRASH_POINT"
ENV_CRASH_FENCE = "BLIZZARD_CRASH_FENCE"
ENV_TEST_ACTIONS = "WH_TEST_ACTIONS"
ENV_HARNESS_FENCE = "BLIZZARD_MOCK_HARNESS_FENCE"


@dataclass(frozen=True)
class CrashEnv:
    """The session-shared fixture world the sweep runs every point against."""

    bin_dir: Path
    workspace: Path
    origins: Path
    forge_url: str
    forge: httpx2.Client


# Workspace-layout discovery


def blizzard_root() -> Path:
    return Path(__file__).resolve().parents[2]


def mock_bin_dir() -> Path | None:
    mock = blizzard_root().parent / "blizzard-mock"
    bin_dir = mock / ".venv" / "bin"
    if (
        (bin_dir / "blizzard-mock-fixture").is_file()
        and (bin_dir / "mock-claude-code").is_file()
        # An older-provisioned sibling predating `mock-opencode` should skip here, not
        # fail obscurely inside an OpenCode-lineage scenario's crash-armed subprocess.
        and (bin_dir / "mock-opencode").is_file()
    ):
        return bin_dir
    return None


# The build → deliver sweep graph (prompt-is-the-program)


@scripted_build
def build_script(landed_file: str) -> str:
    """A scripted build node that makes a real commit adding ``landed_file``, then pushes
    its branch and declares it through the real `blizzard runner artifact commit` verb
    """
    return (
        "import subprocess, pathlib\n"
        f"repo = {REPO_NAME!r}\n"
        f"(pathlib.Path(repo) / {landed_file!r}).write_text('landed by the crash sweep\\n')\n"
        'subprocess.run(["git", "-C", repo, "add", "-A"], check=True)\n'
        'if subprocess.run(["git", "-C", repo, "diff", "--cached", "--quiet"]).returncode != 0:\n'
        "    subprocess.run(\n"
        '        ["git", "-C", repo,\n'
        '         "-c", "user.email=mock@blizzard.local", "-c", "user.name=Mock Harness",\n'
        '         "commit", "-m", "feat: land a change from the crash sweep"],\n'
        "        check=True,\n"
        "    )\n"
        "_branch = subprocess.run(\n"
        '    ["git", "-C", repo, "rev-parse", "--abbrev-ref", "HEAD"],\n'
        "    check=True, capture_output=True, text=True,\n"
        ").stdout.strip()\n"
        "_commit = subprocess.run(\n"
        '    ["git", "-C", repo, "rev-parse", "HEAD"],\n'
        "    check=True, capture_output=True, text=True,\n"
        ").stdout.strip()\n"
        'subprocess.run(["git", "-C", repo, "push", "--force-with-lease", "origin", _branch], check=True)\n'
        "subprocess.run(\n"
        '    ["blizzard", "runner", "artifact", "commit",\n'
        '     "--repo", repo, "--branch", _branch, "--commit", _commit],\n'
        "    check=True,\n"
        ")\n"
    )


@scripted_build
def usage_limited_build_script(landed_file: str) -> str:
    """:func:`build_script`'s twin for the usage-limit crash scenario: commits,
    pushes, and declares the same as always — so ``produces: commit`` is already met and the
    resumed session (after the pause lifts) can proceed straight to judging rather than
    nudging forever — then calls ``usage_limited()`` last in place of ending the turn plainly.
    The generation exits with no verdict at all, the shape the runner's own classifier reacts
    to organically (``AdvanceSweep._advance_exited_worker``), with no external pause API call."""
    return (
        "import subprocess, pathlib\n"
        f"repo = {REPO_NAME!r}\n"
        f"(pathlib.Path(repo) / {landed_file!r}).write_text('landed by the crash sweep\\n')\n"
        'subprocess.run(["git", "-C", repo, "add", "-A"], check=True)\n'
        "subprocess.run(\n"
        '    ["git", "-C", repo,\n'
        '     "-c", "user.email=mock@blizzard.local", "-c", "user.name=Mock Harness",\n'
        '     "commit", "-m", "feat: land a change from the crash sweep"],\n'
        "    check=True,\n"
        ")\n"
        "_branch = subprocess.run(\n"
        '    ["git", "-C", repo, "rev-parse", "--abbrev-ref", "HEAD"],\n'
        "    check=True, capture_output=True, text=True,\n"
        ").stdout.strip()\n"
        "_commit = subprocess.run(\n"
        '    ["git", "-C", repo, "rev-parse", "HEAD"],\n'
        "    check=True, capture_output=True, text=True,\n"
        ").stdout.strip()\n"
        'subprocess.run(["git", "-C", repo, "push", "--force-with-lease", "origin", _branch], check=True)\n'
        "subprocess.run(\n"
        '    ["blizzard", "runner", "artifact", "commit",\n'
        '     "--repo", repo, "--branch", _branch, "--commit", _commit],\n'
        "    check=True,\n"
        ")\n"
        "usage_limited()\n"
    )


def usage_limited_judgement_script(marker: Path) -> str:
    """The judgement prompt for the usage-limit **judge** crash scenario: usage-limited on
    the first elicitation, a real ``verdict()`` once resumed past the pause — ``marker``
    (an absolute host path, :func:`pre_declare_build_script`'s own pattern) is how a stateless
    per-invocation script tells its first call from its post-unpause resume."""
    return (
        "import pathlib\n"
        f"_marker = pathlib.Path({str(marker)!r})\n"
        "if _marker.exists():\n"
        "    verdict('pass', 'the mock harness committed the change; checks are green')\n"
        "else:\n"
        "    _marker.write_text('hit\\n')\n"
        "    usage_limited()\n"
    )


def usage_limited_judge_graph_yaml(landed_file: str, marker: Path) -> str:
    """:func:`graph_yaml`'s ``build -> deliver`` shape, but the **judge elicitation** — not
    the worker generation — is the one that exits usage-limited: ``build`` commits and exits
    normally, same as the generic sweep's own node, but its
    ``judgement.prompt`` is :func:`usage_limited_judgement_script` in place of the ordinary
    ``verdict()`` call. Named ``default-delivery`` like :func:`graph_yaml` so ingest resolves it."""
    import yaml

    graph = {
        "name": "default-delivery",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": build_script(landed_file),
                "produces": _GIT_COMMIT_PRODUCES,
                "judgement": {
                    "prompt": usage_limited_judgement_script(marker),
                    "choices": {
                        "pass": {
                            "description": "The change is committed and the node's checks are green.",
                            "to": "deliver",
                        }
                    },
                },
                "retries": {"max": 1, "exhausted": "escalate"},
            },
            "deliver": land_node(),
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


def usage_limited_graph_yaml(landed_file: str) -> str:
    """A single-node ``build`` graph whose entry node's own generation calls
    ``usage_limited()`` and never reaches its judgement — the classifier in
    ``AdvanceSweep._advance_exited_worker`` intercepts the exit before any judge is launched.
    Named ``default-delivery`` like :func:`graph_yaml` so ingest resolves it."""
    import yaml

    graph = {
        "name": "default-delivery",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": usage_limited_build_script(landed_file),
                "produces": _GIT_COMMIT_PRODUCES,
                "judgement": {
                    "prompt": _JUDGEMENT_SCRIPT,
                    "choices": {
                        "pass": {
                            "description": "The change is committed and the node's checks are green.",
                            "to": "deliver",
                        }
                    },
                },
                "retries": {"max": 1, "exhausted": "escalate"},
            },
            "deliver": land_node(),
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


@scripted_build
def opencode_build_script(landed_file: str) -> str:
    """:func:`build_script`'s twin, but every ``subprocess.run`` call passes
    ``capture_output=True`` — unlike ``build_script``'s plain calls, ``mock-opencode``
    reads the spawned worker process's own first stdout line as session identity, so any
    uncaptured child-process stdout leaking into the worker's own stdout would corrupt
    that protocol (the crash tier's own ``landed_file``/``REPO_NAME``/git-push idiom).
    The commit is idempotent (only if dirty), :func:`pre_declare_build_script`'s own
    pattern: the two-phase spawn's own crash points confirm the launched process
    durable — and so free-running, no longer bounded by the launch trampoline — BEFORE the
    authoritative session record lands, so an orphaned worker from an armed kill in that
    window can race a fresh re-attempt to the SAME commit; a plain ``git commit`` there
    would find nothing to commit and raise, leaving the produce forever undeclared."""
    return (
        "import subprocess, pathlib\n"
        f"repo = {REPO_NAME!r}\n"
        f"(pathlib.Path(repo) / {landed_file!r}).write_text('landed by the crash sweep\\n')\n"
        'subprocess.run(["git", "-C", repo, "add", "-A"], check=True, capture_output=True)\n'
        "_dirty = subprocess.run(\n"
        '    ["git", "-C", repo, "status", "--porcelain"],\n'
        "    check=True, capture_output=True, text=True,\n"
        ").stdout.strip()\n"
        "if _dirty:\n"
        "    subprocess.run(\n"
        '        ["git", "-C", repo,\n'
        '         "-c", "user.email=mock@blizzard.local", "-c", "user.name=Mock Harness",\n'
        '         "commit", "-m", "feat: land a change from the crash sweep"],\n'
        "        check=True, capture_output=True,\n"
        "    )\n"
        "_branch = subprocess.run(\n"
        '    ["git", "-C", repo, "rev-parse", "--abbrev-ref", "HEAD"],\n'
        "    check=True, capture_output=True, text=True,\n"
        ").stdout.strip()\n"
        "_commit = subprocess.run(\n"
        '    ["git", "-C", repo, "rev-parse", "HEAD"],\n'
        "    check=True, capture_output=True, text=True,\n"
        ").stdout.strip()\n"
        'subprocess.run(\n    ["git", "-C", repo, "push", "--force-with-lease", "origin", _branch],\n'
        "    check=True, capture_output=True,\n"
        ")\n"
        "subprocess.run(\n"
        '    ["blizzard", "runner", "artifact", "commit",\n'
        '     "--repo", repo, "--branch", _branch, "--commit", _commit],\n'
        "    check=True, capture_output=True,\n"
        ")\n"
    )


def sigint_trap_hang_script(body: str) -> str:
    """``body`` (typically :func:`build_script`) then ``hang()``, both guarded by a SIGINT
    trap installed before ``body`` runs — a caller's readiness poll can observe ``body``'s
    last ``subprocess.run`` durable before that call itself returns, so trapping only
    around the hang would race a signal landing mid ``body``."""
    indented = "".join(f"    {line}\n" if line else "\n" for line in (body + "hang()\n").splitlines())
    return (
        "import signal\n"
        "from blizzard_mock.harness.engine import RunResult, current_context\n"
        "\n"
        "class _Interrupted(Exception):\n"
        "    pass\n"
        "\n"
        "def _on_sigint(signum, frame):\n"
        "    raise _Interrupted()\n"
        "\n"
        "signal.signal(signal.SIGINT, _on_sigint)\n"
        "try:\n"
        f"{indented}"
        "except _Interrupted:\n"
        "    _ctx = current_context()\n"
        "    _ctx.result = RunResult(\n"
        "        session_id=_ctx.session.session_id,\n"
        "        is_error=True,\n"
        "        subtype='error_during_execution',\n"
        "        text='interrupted by SIGINT',\n"
        "        exit_code=0,\n"
        "    )\n"
    )


@scripted_build
def pre_declare_build_script(landed_file: str, pushed_marker: Path, go_marker: Path) -> str:
    """:func:`build_script`'s commit + push, then an in-test fence (``bzh:crash-sweep``):
    write ``pushed_marker`` once pushed, then block on ``go_marker`` before declaring — pinning
    the pre-declaration window deterministically. The commit is idempotent (only if dirty): a
    retried attempt reuses the same workdir, which already carries the first attempt's commit,
    and a plain ``git commit`` there would find nothing to commit and raise."""
    return (
        "import subprocess, pathlib, time\n"
        f"repo = {REPO_NAME!r}\n"
        f"(pathlib.Path(repo) / {landed_file!r}).write_text('landed by the crash sweep\\n')\n"
        'subprocess.run(["git", "-C", repo, "add", "-A"], check=True)\n'
        "_dirty = subprocess.run(\n"
        '    ["git", "-C", repo, "status", "--porcelain"],\n'
        "    check=True, capture_output=True, text=True,\n"
        ").stdout.strip()\n"
        "if _dirty:\n"
        "    subprocess.run(\n"
        '        ["git", "-C", repo,\n'
        '         "-c", "user.email=mock@blizzard.local", "-c", "user.name=Mock Harness",\n'
        '         "commit", "-m", "feat: land a change from the crash sweep"],\n'
        "        check=True,\n"
        "    )\n"
        "_branch = subprocess.run(\n"
        '    ["git", "-C", repo, "rev-parse", "--abbrev-ref", "HEAD"],\n'
        "    check=True, capture_output=True, text=True,\n"
        ").stdout.strip()\n"
        "_commit = subprocess.run(\n"
        '    ["git", "-C", repo, "rev-parse", "HEAD"],\n'
        "    check=True, capture_output=True, text=True,\n"
        ").stdout.strip()\n"
        'subprocess.run(["git", "-C", repo, "push", "--force-with-lease", "origin", _branch], check=True)\n'
        f"pathlib.Path({str(pushed_marker)!r}).write_text('pushed\\n')\n"
        f"_go = pathlib.Path({str(go_marker)!r})\n"
        "while not _go.exists():\n"
        "    time.sleep(0.05)\n"
        "subprocess.run(\n"
        '    ["blizzard", "runner", "artifact", "commit",\n'
        '     "--repo", repo, "--branch", _branch, "--commit", _commit],\n'
        "    check=True,\n"
        ")\n"
    )


_JUDGEMENT_SCRIPT = "verdict('pass', 'the mock harness committed the change; checks are green')\n"

#: The ``git_commit`` ``produces:`` every genuinely-committing build node declares
#: (``bzh:crash-sweep``) — arms ``land``'s empty-delivery refusal.
_GIT_COMMIT_PRODUCES = [{"name": "commit", "kind": "git_commit"}]

# The migrate scenario's source-graph judgement (#90): the build node hands the chunk to
# the `triage-delivery` graph instead of delivering in place.
_MIGRATE_JUDGEMENT_SCRIPT = "verdict('migrate', 'hand the chunk to the triage-delivery graph')\n"


def land_node(*, back: str = "build") -> dict[str, object]:
    """A hub node taking ``land`` against the mock forge, re-polled each second: ``landed`` finishes, the rest go ``back``."""
    return {
        "executor": "hub",
        "action": "land",
        "poll_interval": 1,
        "judgement": {
            "choices": {
                "landed": {"description": "Every repo landed.", "to": "done"},
                "conflict": {"description": "A repo's branch conflicts with its base.", "to": back},
                "failure": {"description": "Failed to deliver.", "to": back},
                "inherited-failure": {"description": "The base branch's own check is red.", "to": back},
            }
        },
    }


def graph_yaml(landed_file: str) -> str:
    """A minimal ``build -> deliver`` graph, named ``default-delivery`` so ingest reuses it.

    Every GENERIC crash point (reap, pull, fill, spawn, advance, flush) is traversed; each
    scenario lands a **unique** file so successive points never collide in the shared origins.
    """
    import yaml

    graph = {
        "name": "default-delivery",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": build_script(landed_file),
                "produces": _GIT_COMMIT_PRODUCES,
                "judgement": {
                    "prompt": _JUDGEMENT_SCRIPT,
                    "choices": {
                        "pass": {
                            "description": "The change is committed and the node's checks are green.",
                            "to": "deliver",
                        }
                    },
                },
                "retries": {"max": 1, "exhausted": "escalate"},
            },
            "deliver": land_node(),
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


#: The graph-level named session an OpenCode-lineage ``build`` node resumes
#: (``bzh:crash-sweep``) — constrained to ``harnesses: [opencode]`` so the
#: fresh mint that opens it is a real OpenCode dispatch, not a default Claude Code one.
OPENCODE_SESSION_NAME = "crash-sweep-opencode"


def opencode_graph_yaml(landed_file: str) -> str:
    """:func:`graph_yaml`'s ``build -> deliver`` shape, but ``build`` resumes
    :data:`OPENCODE_SESSION_NAME`, a graph-level session declared
    ``harnesses: [opencode]``. These are the SAME harness-neutral ``spawn.*``/``advance.*``
    registry windows :func:`graph_yaml` already exercises under Claude Code, reached here
    under an OpenCode lineage instead of a declared ``opencode.*`` mirror family."""
    import yaml

    graph = {
        "name": "default-delivery",
        "entry": "build",
        "sessions": {OPENCODE_SESSION_NAME: {"harnesses": ["opencode"]}},
        "nodes": {
            "build": {
                "executor": "runner",
                "session": f"resume:{OPENCODE_SESSION_NAME}",
                "prompt": opencode_build_script(landed_file),
                "produces": _GIT_COMMIT_PRODUCES,
                "judgement": {
                    "prompt": _JUDGEMENT_SCRIPT,
                    "choices": {
                        "pass": {
                            "description": "The change is committed and the node's checks are green.",
                            "to": "deliver",
                        }
                    },
                },
                "retries": {"max": 1, "exhausted": "escalate"},
            },
            "deliver": land_node(),
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


def checks_graph_yaml(landed_file: str) -> str:
    """:func:`graph_yaml`'s ``build -> deliver`` shape, plus a real ``checks:`` on ``build``
    — what opens the `checks.*` crash windows the dedicated scenario arms.

    The check is ``true``: a green check that names no toolchain and runs in any env. Named
    ``default-delivery`` like :func:`graph_yaml` so ingest resolves to it."""
    import yaml

    graph = {
        "name": "default-delivery",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": build_script(landed_file),
                "produces": _GIT_COMMIT_PRODUCES,
                "checks": ["true"],
                "judgement": {
                    "prompt": _JUDGEMENT_SCRIPT,
                    "choices": {
                        "pass": {
                            "description": "The change is committed and the node's checks are green.",
                            "to": "deliver",
                        }
                    },
                },
                "retries": {"max": 1, "exhausted": "escalate"},
            },
            "deliver": land_node(),
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


#: The nudge scenario's unattached `produces:` name — declared by `build`,
#: never attached, keeping the `nudge.*` windows open every pass.
NUDGE_PRODUCES_NAME = "finding"


def nudge_graph_yaml(landed_file: str) -> str:
    """:func:`graph_yaml`'s shape, plus one unattached ``produces:`` name on ``build``:
    declared but never attached, so every pass opens the `nudge.*` windows
    the dedicated scenario arms. Named ``default-delivery`` so ingest resolves to it."""
    import yaml

    graph = {
        "name": "default-delivery",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": build_script(landed_file),
                "produces": [NUDGE_PRODUCES_NAME, *_GIT_COMMIT_PRODUCES],
                "judgement": {
                    "prompt": _JUDGEMENT_SCRIPT,
                    "choices": {
                        "pass": {
                            "description": "The change is committed and the node's checks are green.",
                            "to": "deliver",
                        }
                    },
                },
                "retries": {"max": 1, "exhausted": "escalate"},
            },
            "deliver": land_node(),
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


def migrate_source_yaml() -> str:
    """A source graph (`default-delivery`) whose `build` node migrates the chunk to
    `triage-delivery` (#90) instead of delivering in place — a no-op prompt, since the
    real commit + deliver happens at the target's own `build` after the re-queue."""
    import yaml

    graph = {
        "name": "default-delivery",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": "pass\n",
                "judgement": {
                    "prompt": _MIGRATE_JUDGEMENT_SCRIPT,
                    "choices": {
                        "migrate": {"description": "Hand off to triage-delivery.", "to": "graph:triage-delivery"},
                    },
                },
                "retries": {"max": 1, "exhausted": "escalate"},
            },
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


def migrate_target_yaml(landed_file: str) -> str:
    """The migration target (`triage-delivery`, #90) — a standard `build -> deliver` graph
    whose `build` node name-matches the source's, so the migration lands there."""
    return graph_yaml(landed_file).replace("name: default-delivery", "name: triage-delivery", 1)


def migrate_hub_source_yaml() -> str:
    """A source graph (`default-delivery`, so ingest pins it) whose `build` migrates to the
    hub-landing target `triage-hub` rather than the runner-landing
    `triage-delivery` :func:`migrate_source_yaml` uses. Same no-op build prompt: the source
    node commits nothing, so the target's landing hub node has no branches to merge — the
    scenario asserts on convergence, not a landed file (see the test)."""
    return migrate_source_yaml().replace("graph:triage-delivery", "graph:triage-hub", 1)


def migrate_hub_target_yaml() -> str:
    """The hub-landing migration target (`triage-hub`): its **entry** node
    `build` name-matches the source's migrating `build`, so the migration lands there, and
    is **hub-executed** through ``land``. This graph declares no `git_commit` `produces:`, so
    ``land``'s empty-delivery refusal never arms here — with nothing submitted, it answers ``landed``
    and routes to `done`."""
    import yaml

    graph = {
        "name": "triage-hub",
        "entry": "build",
        "nodes": {
            "build": land_node(),
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


def intended_migrate_source_yaml() -> str:
    """A plain single-graph source (`default-delivery`, so ingest pins it) for the
    **intended**-migration crash scenario — no `graph:<name>` cross-graph edge
    anywhere, unlike :func:`migrate_source_yaml`; the migration is driven out of band by a
    PATCHed `intended_migration`. `deliver` is a dummy hub node, never actually reached:
    the scenario arms a `forced` intent naming the migration target's own `build` node."""
    import yaml

    graph = {
        "name": "default-delivery",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": "pass\n",
                "judgement": {
                    "prompt": _JUDGEMENT_SCRIPT,
                    "choices": {
                        "pass": {"description": "Ready.", "to": "deliver"},
                    },
                },
                "retries": {"max": 1, "exhausted": "escalate"},
            },
            "deliver": {
                "executor": "hub",
                "action": "pass",
                "judgement": {
                    "choices": {
                        "success": {"description": "Delivered.", "to": "done"},
                        "failure": {"description": "Failed to deliver.", "to": "build"},
                    }
                },
            },
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


# Process helpers


def git_bare(bare: Path, *args: str) -> str:
    return subprocess.run(["git", "--git-dir", str(bare), *args], check=True, capture_output=True, text=True).stdout


def await_http(
    client: httpx2.Client, path: str, *, proc: subprocess.Popen[str] | None = None, timeout: float = 40.0
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            raise AssertionError(f"process exited early ({proc.returncode}) before answering {path}")
        with contextlib.suppress(httpx2.HTTPError):
            if client.get(path).status_code == 200:
                return
        time.sleep(0.1)
    raise AssertionError(f"process did not answer {path} within {timeout}s")


def terminate(proc: subprocess.Popen[str] | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=10)
    if proc.poll() is None:
        proc.kill()


def wait_death(proc: subprocess.Popen[str], *, timeout: float = 60.0) -> int:
    """Block until the process dies; return its exit code. -9 is the SIGKILL self-crash."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        code = proc.poll()
        if code is not None:
            return code
        time.sleep(0.05)
    raise AssertionError("armed daemon did not reach its crash point within the timeout")


# The forge (session) and the two daemons (per point)


@contextlib.contextmanager
def forge_daemon(bin_dir: Path, origins: Path) -> Generator[httpx2.Client]:
    """The mock forge over ``origins``, on a kernel-picked port; the client's ``base_url`` is its URL."""
    log = origins.parent / "forge.log"
    listening = origins.parent / f"forge.{LISTENING_FILE}"
    proc = spawn_daemon(
        [
            str(bin_dir / "blizzard-mock-forge"),
            "--repos-dir",
            str(origins),
            "--host",
            "127.0.0.1",
            *listening_args(listening, 0),
        ],
        log=log,
    )
    try:
        client = httpx2.Client(base_url=await_listening_url(proc, listening, log=log), timeout=15.0)
    except BaseException:
        terminate(proc)
        raise
    try:
        await_http(client, "/healthz", proc=proc)
        yield client
    finally:
        client.close()
        terminate(proc)


def start_hub(
    hub_dir: Path,
    *,
    forge_url: str,
    crash_point: str | None,
    work_sources: Sequence[RecordBody] | None = None,
    new_session: bool = False,
    extra_env: dict[str, str] | None = None,
) -> subprocess.Popen[str]:
    """Start (or restart) the hub daemon; arm ``crash_point`` when it is a deliver point.

    ``new_session`` makes the hub a process-group leader so a caller can ``os.killpg`` the
    whole tree, including any spawned ``run:`` subprocess — required for a faithful
    kill -9 mid-script. A first start binds a kernel-picked port and returns once the hub has
    published its URL (read it back with :func:`daemon_url`); a restart pins the port the former
    start published, so clients already holding the URL reach it again. A first start seeds
    ``work_sources`` (the default source when ``None``) through the hub's own API once it answers;
    a restart finds them stored."""
    service_bin = str(Path(sys.executable).parent / "winter-fleet")
    first_start = not (hub_dir / "winter-hub.toml").exists()
    if first_start:
        subprocess.run([service_bin, "hub", "init", str(hub_dir)], check=True, capture_output=True, text=True)
    # Both test-action fences on every start: a fence with no armed point never kills.
    env = {**os.environ, ENV_TEST_ACTIONS: "1", ENV_CRASH_FENCE: "1"}
    _apply_crash_env(env, crash_point)
    if extra_env:
        env.update(extra_env)
    listening = hub_dir / LISTENING_FILE
    port = published_port(listening)
    proc = spawn_daemon(
        [service_bin, "hub", "host", "--dir", str(hub_dir), "--host", "127.0.0.1", *listening_args(listening, port)],
        env=env,
        log=hub_dir / "daemon.log",
        start_new_session=new_session,
    )
    if port == 0:
        url = await_listening_url(proc, listening, log=hub_dir / "daemon.log")
        if first_start:
            with httpx2.Client(base_url=url, timeout=30.0) as hub:
                await_http(hub, "/api/health", proc=proc)
                forge = ensure_fixture_forge(hub, forge_url)
                seeded = work_sources if work_sources is not None else default_work_sources(forge)
                create_work_sources(hub, seeded)
                # The fixture forge has no CI; these scenarios exercise crash recovery.
                repositories = fixture_repositories(seeded, forge)
                for repository in repositories:
                    repository["allow_no_ci"] = True
                create_repositories(hub, repositories)
    return proc


def daemon_url(daemon_dir: Path) -> str:
    """The URL the daemon over ``daemon_dir`` last published — the hub's once :func:`start_hub` returns."""
    return (daemon_dir / LISTENING_FILE).read_text().strip()


def write_runner_config(
    runner_dir: Path,
    *,
    workspace: Path,
    bin_dir: Path,
    hub_url: str,
    join: bool = True,
    opencode_binary: Path | None = None,
    passthrough: tuple[str, ...] = (),
) -> RunnerConfig:
    """Scaffold + persist a runner config on the fixture workspace and mock harness, its host file at ``port = 0``
    (:func:`start_runner` chooses the port). ``join`` first adds the runner at ``hub_url`` through ``runner init``;
    a scenario with no hub listening passes ``join=False``. ``opencode_binary`` replaces ``mock-opencode`` — an
    emitted OpenCode 2 engine composes OpenCode 2 — and ``passthrough`` names more daemon variables a worker inherits."""
    if join:
        join_runner(runner_dir, hub_url)
    base = init_runner_environment(runner_dir)
    claude_credentials, opencode_auth = write_mock_harness_credentials(runner_dir)
    config = dataclasses.replace(
        base,
        host="127.0.0.1",
        port=0,
        hub_url=hub_url,
        workspaces=(basic_workspace(workspace),),
        # The mock façade's own fence-relative default (``ClaudeTranscriptWriter``'s
        # ``transcripts_root``) — without this the real adapter's transcript reads (usage-limit
        # classification, the transcript-summed usage fallback) fall back to the real
        # ``~/.claude/projects`` and silently find nothing.
        transcripts_root=str(workspace / ".blizzard-mock-harness" / "transcripts"),
        harness_sections=sections(
            # The mock façade rejects any ``--permission-mode``, so ``None`` omits it; both health
            # probes read a fixture credential file, since neither mock is a logged-in provider CLI.
            dataclasses.replace(
                claude_code(base),
                binary=str(bin_dir / "mock-claude-code"),
                permission_mode=None,
                credentials_path=claude_credentials,
            ),
            # Without this, no crash-tier scenario can spawn an OpenCode worker (bzh:crash-sweep).
            dataclasses.replace(
                opencode(base), binary=str(opencode_binary or bin_dir / "mock-opencode"), auth_path=opencode_auth
            ),
            base=base.harness_sections,
        ),
        # Unset on purpose: the external-usage sampler's first soft-failure check (a
        # missing credentials file) trips before any request is built.
        subscriptions=sampler_without_credentials(runner_dir),
        # Both the harness fence and the isolated OpenCode data directory must reach workers.
        worker_env_passthrough=(ENV_HARNESS_FENCE, "XDG_DATA_HOME", *passthrough),
    )
    write_host_file(config)
    return config


def runner_api(runner_dir: Path, host_url: str) -> httpx2.Client:
    """A client addressing the runner ``runner_dir`` configures, under its prefix on the host at ``host_url``."""
    prefix = runner_prefix(load_runner_config(runner_dir).served_id())
    return httpx2.Client(base_url=f"{host_url}{prefix}", timeout=30.0)


def runner_socket_api(runner_dir: Path) -> httpx2.Client:
    """:func:`runner_api` over the host's own Unix socket, which serves whether or not the runner's hub answers."""
    config = load_runner_config(runner_dir)
    transport = httpx2.HTTPTransport(uds=str(config.socket_path))
    return httpx2.Client(
        transport=transport, base_url=f"http://runner{runner_prefix(config.served_id())}", timeout=30.0
    )


def await_host(runner_dir: Path, proc: subprocess.Popen[str]) -> str:
    """Wait until the host over ``runner_dir`` publishes its URL and answers its root health probe; return the URL."""
    url = await_listening_url(proc, runner_dir / LISTENING_FILE, log=runner_dir / "daemon.log")
    with httpx2.Client(base_url=url, timeout=30.0) as host:
        await_http(host, "/api/health", proc=proc)
    return url


def start_runner(
    runner_dir: Path, *, crash_point: str | None, extra_env: dict[str, str] | None = None
) -> subprocess.Popen[str]:
    """Start (or restart) the runner daemon; arm ``crash_point`` for a runner-side point. A first start
    binds a kernel-picked port; a restart pins the port the former start published, so the hub and any
    client already holding the URL reach it again. Returns at once — :func:`await_host` waits for it."""
    service_bin = str(Path(sys.executable).parent / "winter-fleet")
    state_tick_seconds(runner_dir, TICK_SECONDS)
    env = runner_spawn_env(
        load_runner_config(runner_dir).hub_url,
        {ENV_HARNESS_FENCE: "1", "XDG_DATA_HOME": str(runner_dir / "xdg-data"), **(extra_env or {})},
    )
    env["PATH"] = f"{WORKER_BIN}{os.pathsep}{env.get('PATH', os.defpath)}"
    _apply_crash_env(env, crash_point)
    listening = runner_dir / LISTENING_FILE
    return spawn_daemon(
        [
            service_bin,
            "runner",
            "host",
            "--dir",
            str(runner_dir),
            *listening_args(listening, published_port(listening)),
        ],
        env=env,
        log=runner_dir / "daemon.log",
    )


def _apply_crash_env(env: dict[str, str], crash_point: str | None) -> None:
    if crash_point is not None:
        env[ENV_CRASH_FENCE] = "1"
        env[ENV_CRASH_POINT] = crash_point
    else:
        env.pop(ENV_CRASH_POINT, None)


def wait_status(client: httpx2.Client, chunk_id: str, targets: set[str], *, timeout: float = 90.0) -> str:
    """Poll the hub for the chunk's derived status until it is one of ``targets``."""
    deadline = time.monotonic() + timeout
    status = "unknown"
    while time.monotonic() < deadline:
        with contextlib.suppress(httpx2.HTTPError):
            resp = client.get(f"/api/chunks/{chunk_id}")
            if resp.status_code == 200:
                status = resp.json()["status"]
                if status in targets:
                    return status
        time.sleep(0.25)
    return status


@contextlib.contextmanager
def _audit_connection(runner_dir: Path) -> Generator[Connection]:
    """A read connection over every runner's rows in the runner's sqlite, as the invariant checker's audit opens one."""
    engine = create_engine_from_url(load_runner_config(runner_dir).db_url)
    try:
        audit = build_host_stores(engine, errors=runner_store_errors(), clock=SystemClock()).runner_audit
        with audit.connect() as conn:
            yield conn
    finally:
        engine.dispose()


def leases_for_chunk(runner_dir: Path, chunk_id: str) -> list[tuple[str, int, str | None, int | None]]:
    """Every lease row (active or closed) for a chunk: (lease_id, epoch, session_id, pid)."""
    with _audit_connection(runner_dir) as conn:
        rows = conn.execute(
            select(
                runner_schema.leases.c.lease_id,
                runner_schema.leases.c.epoch,
                runner_schema.leases.c.session_id,
                runner_schema.leases.c.pid,
            ).where(runner_schema.leases.c.chunk_id == chunk_id)
        ).all()
    return [(str(r[0]), int(r[1]), r[2], r[3]) for r in rows]


@scripted_build
def _hang_once_build_script(landed_file: str, marker: Path) -> str:
    """Commit ``landed_file``, then ``hang()`` — but only the *first* time, so a fresh
    re-claim after the detach finds the marker and returns normally instead of hanging
    a second time."""
    return (
        "import pathlib, subprocess\n"
        f"repo = {REPO_NAME!r}\n"
        f"marker = pathlib.Path({str(marker)!r})\n"
        f"(pathlib.Path(repo) / {landed_file!r}).write_text('landed by the crash sweep\\n')\n"
        'subprocess.run(["git", "-C", repo, "add", "-A"], check=True)\n'
        "subprocess.run(\n"
        '    ["git", "-C", repo,\n'
        '     "-c", "user.email=mock@blizzard.local", "-c", "user.name=Mock Harness",\n'
        '     "commit", "-m", "feat: land a change from the crash sweep"],\n'
        "    check=True,\n"
        ")\n"
        "_branch = subprocess.run(\n"
        '    ["git", "-C", repo, "rev-parse", "--abbrev-ref", "HEAD"],\n'
        "    check=True, capture_output=True, text=True,\n"
        ").stdout.strip()\n"
        "_commit = subprocess.run(\n"
        '    ["git", "-C", repo, "rev-parse", "HEAD"],\n'
        "    check=True, capture_output=True, text=True,\n"
        ").stdout.strip()\n"
        'subprocess.run(["git", "-C", repo, "push", "--force-with-lease", "origin", _branch], check=True)\n'
        "subprocess.run(\n"
        '    ["blizzard", "runner", "artifact", "commit",\n'
        '     "--repo", repo, "--branch", _branch, "--commit", _commit],\n'
        "    check=True,\n"
        ")\n"
        "if not marker.exists():\n"
        "    marker.write_text('hung once\\n')\n"
        "    hang()\n"
    )


def abandon_graph_yaml(landed_file: str, marker: Path) -> str:
    """The hang-once ``build -> deliver`` graph this scenario detaches mid-flight."""
    import yaml

    graph = {
        "name": "default-delivery",
        "entry": "build",
        "nodes": {
            "build": {
                "executor": "runner",
                "prompt": _hang_once_build_script(landed_file, marker),
                "judgement": {
                    "prompt": "verdict('pass', 'committed before the detach; checks are green')\n",
                    "choices": {
                        "pass": {
                            "description": "The change is committed and the node's checks are green.",
                            "to": "deliver",
                        }
                    },
                },
                "retries": {"max": 1, "exhausted": "escalate"},
            },
            "deliver": land_node(),
        },
    }
    return yaml.safe_dump(graph, sort_keys=False)


def await_marker(marker: Path, *, timeout: float = 30.0) -> None:
    """Block until ``marker`` exists — proof the first attempt reached its hang, past the
    commit, so the detach it races is pinned strictly after that point rather than racing
    the pre-commit write."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if marker.exists():
            return
        time.sleep(0.2)
    raise AssertionError(f"the build worker never reached its hang-once marker ({marker}) before the timeout")


def _closure_reason(runner_dir: Path, lease_id: str) -> str | None:
    """The closure reason recorded for ``lease_id``, or ``None`` if it is still active."""
    with _audit_connection(runner_dir) as conn:
        row = conn.execute(
            select(runner_schema.lease_closures.c.reason).where(runner_schema.lease_closures.c.lease_id == lease_id)
        ).first()
    return str(row[0]) if row is not None else None


def wait_for_closure(runner_dir: Path, lease_id: str, *, timeout: float = 30.0) -> str | None:
    """Poll until ``lease_id`` closes, or the timeout elapses (return whatever was last seen)."""
    deadline = time.monotonic() + timeout
    reason = None
    while time.monotonic() < deadline:
        reason = _closure_reason(runner_dir, lease_id)
        if reason is not None:
            return reason
        time.sleep(0.25)
    return reason

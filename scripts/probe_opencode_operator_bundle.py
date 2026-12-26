"""Exercise the production OpenCode bundle binding with a real, authenticated CLI.

Run with BLIZZARD_TMPDIR set, from the blizzard repo root. The login is copied into
lease scratch; never print the credential or include it in the report. This probe
uses a harmless hook-command recorder instead of a live runner lease endpoint.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
from concurrent.futures import Executor as FuturesExecutor
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NotRequired, TypedDict

from winter_fleet.foundation.clock import SystemMonotonicClock
from winter_fleet.foundation.node_steps import Executor, JudgedBy
from winter_fleet.runner.environments.provider import AcquiredEnvironment
from winter_fleet.runner.harness.adapter import WorkerPreamble
from winter_fleet.runner.harness.bundle import HarnessBundleError
from winter_fleet.runner.harness.internal.bundle_publisher import published_snapshot
from winter_fleet.runner.harness.internal.process_launcher import ProcessLauncher
from winter_fleet.runner.harness.internal.version_probe import VersionProbe
from winter_fleet.runner.harness.opencode.adapter import OpenCodeAdapter
from winter_fleet.runner.harness.opencode.bundle import check_ambient_plugins
from winter_fleet.runner.harness.opencode.declaration import OPENCODE_DECLARATION
from winter_fleet.runner.harness.opencode.model_limits import OpenCodeModelLimits
from winter_fleet.runner.harness.opencode.permissions.permission_resolver import SubprocessOpenCodePermissionResolver
from winter_fleet.runner.harness.opencode.section import OpenCodeSection
from winter_fleet.runner.harness.process_launch import LaunchedProcess
from winter_fleet.runner.harness.wiring import first_bindings, publish_harness_bundle
from winter_fleet.runner.node_steps.envelope import Envelope, EnvelopeNode
from winter_fleet.runner.process.child_env import AllowlistedEnv, ChildEnv
from winter_fleet.runner.process.child_processes import IChildProcesses, StreamTarget
from winter_fleet.runner.process.internal.linux_process_probe import LinuxProcessProbe
from winter_fleet.runner.process.internal.subprocess_child_processes import SubprocessChildProcesses
from winter_fleet.runner.process.probe import IProcessProbe
from winter_fleet.wire.graph import SessionMode


def _write_plugin(path: Path, label: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        'import { appendFileSync } from "node:fs";\n'
        f'export const Marker = async () => ({{ "tool.execute.after": async (input) => '
        f"appendFileSync(process.env.PROBE_EVENT_FILE, `{label} ${{input.tool}}\\n`) }});\n"
    )


def _login(source: Path, destination: Path) -> None:
    credential = json.loads(source.read_text())
    expires = credential.get("openai", {}).get("expires")
    if not isinstance(expires, int) or expires / 1000 - time.time() < 3600:
        raise RuntimeError("an unexpired OpenAI login with at least one hour remaining is required")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def _setup(root: Path, login: Path, model: str) -> tuple[Path, Path, Path, Path]:
    home = root / "home"
    user = home / ".config" / "opencode"
    project = root / "project"
    source = root / "bundle" / "opencode"
    runtime = root / "runtime"
    for directory in (user, project, source / "plugins", source / "prompts", runtime):
        directory.mkdir(parents=True, exist_ok=True)
    _login(login, home / ".local" / "share" / "opencode" / "auth.json")
    (user / "opencode.json").write_text('{"username":"bundle-probe"}')
    _write_plugin(user / "plugins" / "global.js", "global")
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    (project / "note.txt").write_text("hello from bundle probe\n")
    (project / "opencode.json").write_text(json.dumps({"model": model}))
    _write_plugin(project / ".opencode" / "plugins" / "local.js", "local")
    _write_plugin(source / "plugins" / "marker.js", "operator")
    (source / "prompts" / "explore.txt").write_text("Explore only, probe companion loaded.")
    (source / "opencode.json").write_text(
        json.dumps({"permission": {"bash": "deny"}, "agent": {"explore": {"prompt": "{file:./prompts/explore.txt}"}}})
    )
    OPENCODE_DECLARATION.scaffold_runtime(
        OpenCodeSection(worker_config_path=str(runtime / "opencode-worker-config.json")),
        runtime,
        worker_shell="/bin/bash",
    )
    snapshot = publish_harness_bundle(source.parent, runtime, selection=first_bindings())
    previous = published_snapshot(runtime)
    assert previous == snapshot.path.resolve()
    native = source / "opencode.json"
    original = native.read_text()
    companion = json.loads(original)["agent"]
    try:
        native.write_text(json.dumps({"permission": {"question": "allow"}, "agent": companion}))
        try:
            publish_harness_bundle(source.parent, runtime, selection=first_bindings())
        except HarnessBundleError as exc:
            assert exc.path == native
        else:
            raise AssertionError("runner-owned question collision was accepted")
        assert published_snapshot(runtime) == previous
        runner_plugins = json.loads((runtime / "opencode-worker-config.json").read_text())["plugin"]
        native.write_text(json.dumps({"plugin": runner_plugins, "agent": companion}))
        try:
            publish_harness_bundle(source.parent, runtime, selection=first_bindings())
        except HarnessBundleError as exc:
            assert exc.path == native
        else:
            raise AssertionError("runner plugin collision was accepted")
        assert published_snapshot(runtime) == previous
        native.write_text(json.dumps({"plugin": [(source / "plugins" / "marker.js").as_uri()], "agent": companion}))
        try:
            publish_harness_bundle(source.parent, runtime, selection=first_bindings())
        except HarnessBundleError as exc:
            assert str(native) in str(exc) and str(source / "plugins" / "marker.js") in str(exc)
        else:
            raise AssertionError("operator JSON/directory duplicate was accepted")
        assert published_snapshot(runtime) == previous
    finally:
        native.write_text(original)
    effective = snapshot.path / "opencode"
    duplicate = project / ".opencode" / "plugins" / "MARKER.ts"
    duplicate.write_text("export const Duplicate = async () => ({});")
    try:
        try:
            check_ambient_plugins(effective, project, {"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")})
        except HarnessBundleError as exc:
            assert str(effective / "plugins" / "marker.js") in str(exc) and str(duplicate) in str(exc)
        else:
            raise AssertionError("ambient duplicate was accepted")
    finally:
        duplicate.unlink()
    for config in (project / "opencode.json", user / "opencode.json"):
        original_config = config.read_text()
        try:
            document = json.loads(original_config)
            document["plugin"] = ["file:///elsewhere/marker.ts"]
            config.write_text(json.dumps(document))
            try:
                check_ambient_plugins(effective, project, {"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")})
            except HarnessBundleError as exc:
                assert str(effective / "plugins" / "marker.js") in str(exc) and str(config) in str(exc)
            else:
                raise AssertionError(f"ambient JSON duplicate was accepted: {config}")
        finally:
            config.write_text(original_config)
    return home, project, runtime, effective


class _EventPart(TypedDict):
    tool: str
    state: dict[str, str]


class _Event(TypedDict):
    type: str
    part: NotRequired[_EventPart]
    sessionID: NotRequired[str]


def _events(path: Path) -> tuple[list[str], list[_Event]]:
    records: list[_Event] = [json.loads(line) for line in path.read_text().splitlines() if line.startswith("{")]
    errors = [entry for entry in records if entry.get("type") == "error"]
    assert not errors, errors
    tools: list[str] = []
    for entry in records:
        part = entry.get("part")
        if entry.get("type") == "tool_use" and part is not None:
            state = part.get("state")
            tool = part.get("tool")
            if state.get("status") == "completed":
                tools.append(tool)
    return tools, records


def _wait(pid: int, timeout: float = 100) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        waited, status = os.waitpid(pid, os.WNOHANG)
        if waited:
            assert os.waitstatus_to_exitcode(status) == 0, (pid, status)
            return
        time.sleep(0.1)
    os.killpg(pid, signal.SIGTERM)
    os.waitpid(pid, 0)
    raise TimeoutError(f"OpenCode pid {pid} did not exit in {timeout}s")


class _ProbeCatalog:
    def limits_for(self, provider: str, model: str) -> OpenCodeModelLimits:
        return OpenCodeModelLimits(context=100000, output=4000)


class _InspectingLauncher(ProcessLauncher):
    def __init__(
        self, process: IProcessProbe, *, executor: FuturesExecutor, children: IChildProcesses, binary: str, model: str
    ) -> None:
        super().__init__(process, executor=executor, children=children)
        self.binary = binary
        self.model = model
        self.expected_reserve = 0
        self.expected_output = 0
        self.invocation = ""
        self.checks: list[dict[str, object]] = []

    def launch(
        self,
        argv: list[str],
        *,
        cwd: str | None,
        env: ChildEnv,
        stdout: StreamTarget,
        stderr: StreamTarget,
        stdin: str | None = None,
        defer_disarm: bool = False,
    ) -> LaunchedProcess:
        result = subprocess.run(
            [self.binary, "debug", "config", "--pure"],
            cwd=cwd,
            env=env.variables,
            text=True,
            capture_output=True,
            timeout=90,
            check=True,
        )
        document = json.loads(result.stdout)
        provider, model = self.model.split("/", 1)
        limit = document["provider"][provider]["models"][model]["limit"]
        assert limit["input"] == 8000 + self.expected_reserve, limit
        assert limit["output"] == self.expected_output, limit
        assert document["permission"]["bash"] == document["permission"]["question"] == "deny"
        assert document["username"] == "bundle-probe" and document["model"] == self.model
        assert document["agent"]["explore"]["prompt"] == "Explore only, probe companion loaded."
        assert any("blizzard-heartbeat" in plugin for plugin in document["plugin"])
        self.checks.append(
            {
                "invocation": self.invocation,
                "input": limit["input"],
                "output": limit["output"],
                "reserve": self.expected_reserve,
            }
        )
        return super().launch(
            argv, cwd=cwd, env=env, stdout=stdout, stderr=stderr, stdin=stdin, defer_disarm=defer_disarm
        )


def _run(
    adapter: OpenCodeAdapter, project: Path, root: Path, name: str, prompt: str, session: str | None, model: str
) -> tuple[str, list[str]]:
    out = root / f"{name}.jsonl"
    preamble = WorkerPreamble(
        environments=[AcquiredEnvironment("probe", str(project))],
        lease_id="lease_probe",
        local_api_url="http://127.0.0.1:9",
        stdout_path=str(out),
        stderr_path=str(root / f"{name}.err"),
        lease_token="token-probe",
    )
    if name in {"fresh", "resume"}:
        node = EnvelopeNode(
            node_id="nd_probe",
            node_name="build",
            executor=Executor.RUNNER,
            session=SessionMode.FRESH,
            judged_by=JudgedBy.WORKER,
        )
        envelope = Envelope(
            chunk_id="ch_probe",
            graph_id="gr_probe",
            epoch=1,
            node=node,
            prompt=prompt,
            judgement_prompt="assess",
        )
        handle = adapter.spawn(
            envelope,
            preamble,
            None,
            resume_from=session,
            model=model,
            compaction_window="8k",
            session_settings=adapter.launch_settings(model=model, compaction_window="8k"),
        )
        handle.confirm_durable()
        minted = handle.await_identity(10).session_id if name == "fresh" else session
    elif name == "judge":
        assert session
        handle = adapter.judge(
            str(project),
            session,
            prompt,
            str(out),
            preamble=preamble,
            chunk_id="ch_probe",
            model=model,
            compaction_window="8k",
            session_settings=adapter.launch_settings(model=model, compaction_window="8k"),
        )
        handle.confirm_durable()
        minted = session
    else:
        assert session
        handle = adapter.resume_with_message(
            str(project),
            session,
            prompt,
            str(out),
            preamble=preamble,
            chunk_id="ch_probe",
            model=model,
            compaction_window="8k",
            session_settings=adapter.launch_settings(model=model, compaction_window="8k"),
        )
        handle.confirm_durable()
        minted = session
    _wait(handle.pid)
    tools, records = _events(out)
    if name == "fresh":
        assert minted == records[0].get("sessionID")
    return minted or "", tools


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--login", type=Path, required=True, help="explicit credential file for this authorized probe")
    parser.add_argument("--model", default="openai/gpt-5.6-luna")
    parser.add_argument("--binary", default="opencode")
    args = parser.parse_args()
    temp = os.environ.get("BLIZZARD_TMPDIR")
    if not temp:
        raise RuntimeError("BLIZZARD_TMPDIR must name this lease's scratch directory")
    with tempfile.TemporaryDirectory(dir=temp) as work:
        root = Path(work)
        home, project, _runtime, effective = _setup(root, args.login, args.model)
        stub = root / "bin" / "winter"
        stub.parent.mkdir()
        stub.write_text('#!/bin/sh\n/usr/bin/printf "runner heartbeat\\n" >> "$PROBE_EVENT_FILE"\n')
        stub.chmod(0o755)
        events = root / "events.txt"
        os.environ.update(
            HOME=str(home),
            XDG_CONFIG_HOME=str(home / ".config"),
            XDG_DATA_HOME=str(home / ".local/share"),
            PROBE_EVENT_FILE=str(events),
            PATH=f"{stub.parent}:{os.environ['PATH']}",
        )
        worker_env = AllowlistedEnv.of(("XDG_CONFIG_HOME", "XDG_DATA_HOME", "PROBE_EVENT_FILE"))
        version = subprocess.run(
            [args.binary, "--version"], env=worker_env.tool().variables, text=True, capture_output=True, check=True
        ).stdout.strip()
        process = LinuxProcessProbe()
        children = SubprocessChildProcesses(SystemMonotonicClock())
        with ThreadPoolExecutor(max_workers=2) as executor:
            launcher = _InspectingLauncher(
                process, executor=executor, children=children, binary=args.binary, model=args.model
            )
            adapter = OpenCodeAdapter(
                binary=args.binary,
                worker_env=worker_env,
                worker_config_path=str(effective / "opencode.json"),
                effective_config_dir=str(effective),
                process=process,
                monotonic_clock=SystemMonotonicClock(),
                launcher=launcher,
                limits_catalog=_ProbeCatalog(),
                permission_resolver=SubprocessOpenCodePermissionResolver(args.binary, children=children),
                versions=VersionProbe(children, worker_env.tool()),
            )
            preamble = WorkerPreamble([AcquiredEnvironment("probe", str(project))], "lease_probe", "http://127.0.0.1:9")
            resolved = subprocess.run(
                [args.binary, "debug", "config"],
                cwd=project,
                env=adapter.identity_env(preamble, "ch_probe", "ses_probe"),
                text=True,
                capture_output=True,
                timeout=90,
                check=True,
            )
            document = json.loads(resolved.stdout)
            assert document["permission"]["bash"] == document["permission"]["question"] == "deny"
            assert document["username"] == "bundle-probe" and document["model"] == args.model
            assert document["agent"]["explore"]["prompt"] == "Explore only, probe companion loaded."
            origins = [Path(item["spec"]).name for item in document["plugin_origins"]]
            assert len(origins) == len(set(origins)) == 4, origins
            assert set(origins) == {"global.js", "local.js", "marker.js", "blizzard-heartbeat.ts"}, origins
            provider, model = args.model.split("/", 1)
            output = 6000
            config = {
                "model": args.model,
                "provider": {provider: {"models": {model: {"limit": {"context": 100000, "output": output}}}}},
            }
            config["compaction"] = {"reserved": 1234}
            (project / "opencode.json").write_text(json.dumps(config))
            launcher.expected_reserve = 1234
            launcher.expected_output = output
            launcher.invocation = "fresh"
            counts: dict[str, list[str]] = {}
            session, counts["fresh"] = _run(
                adapter,
                project,
                root,
                "fresh",
                "Read note.txt with the read tool exactly once. Then report the contents.",
                None,
                args.model,
            )
            prompts = {
                "resume": "Read note.txt once more and say resumed.",
                "nudge": "Read note.txt again and say nudged.",
                "judge": "Read note.txt, then say pass.",
                "deny_bash": "Use the bash tool to run pwd. Do not use other tools.",
                "deny_question": "Use the question tool to ask whether to proceed. Do not use other tools.",
                "child": "Use the task tool to ask a subagent to read note.txt exactly once.",
            }
            for name, prompt in prompts.items():
                launcher.invocation = name
                if name in {"resume", "judge"}:
                    config.pop("compaction", None)
                    launcher.expected_reserve = output
                else:
                    config["compaction"] = {"reserved": 1234}
                    launcher.expected_reserve = 1234
                (project / "opencode.json").write_text(json.dumps(config))
                _, counts[name] = _run(adapter, project, root, name, prompt, session, args.model)
        for name in ("fresh", "resume", "nudge", "judge"):
            assert counts[name] == ["read"], (name, counts[name])
        assert counts["deny_bash"] == counts["deny_question"] == []
        assert counts["child"] == ["task"], counts["child"]
        lines = events.read_text().splitlines()
        plugin_tools = {
            name: [line.removeprefix(f"{name} ") for line in lines if line.startswith(f"{name} ")]
            for name in ("global", "local", "operator")
        }
        assert plugin_tools["global"] == plugin_tools["local"] == plugin_tools["operator"], plugin_tools
        assert len(plugin_tools["global"]) >= sum(map(len, counts.values())), (plugin_tools, counts)
        assert lines.count("runner heartbeat") == len(plugin_tools["global"]), lines
        report = {
            "version": version,
            "source_paths": {
                "operator": str(root / "bundle" / "opencode" / "opencode.json"),
                "user": str(home / ".config" / "opencode" / "opencode.json"),
                "project": str(project / "opencode.json"),
            },
            "effective_config": str(effective / "opencode.json"),
            "effective_sha256": hashlib.sha256((effective / "opencode.json").read_bytes()).hexdigest(),
            "settings": ["username", "model", "permission.bash", "permission.question", "agent.explore.prompt"],
            "plugin_origins": origins,
            "tool_calls_by_invocation": counts,
            "plugin_calls_each": len(plugin_tools["global"]),
            "runner_heartbeat_calls": lines.count("runner heartbeat"),
            "native_collisions_rejected": True,
            "ambient_duplicate_rejected": True,
            "numeric_window_config_checks": launcher.checks,
        }
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()

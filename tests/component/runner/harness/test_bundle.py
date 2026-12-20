"""The operator harness-config bundle: config key, loader validation, atomic publish, startup
wiring on ``host``/``tick``, the ``harness status`` verb, and the no-bundle identity."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Any, TypedDict

import pytest
from click.testing import CliRunner

import winter_fleet.runner.composition as runner_composition
from tests.support.config_inputs import load_host_config
from tests.support.harness_bundle import SECRET as _SECRET
from tests.support.harness_bundle import bundle as _bundle
from tests.support.harness_bundle import runtime as _runtime
from tests.support.host_files import load_runner_config
from tests.support.runner_init_fakes import FakeInitHub, init_runner
from winter_fleet.runner.cli import runner as runner_group
from winter_fleet.runner.cli import runtime as cli_runtime
from winter_fleet.runner.config import ConfigError
from winter_fleet.runner.harness.bundle import CompanionEscapes, HarnessBundleError, HarnessComposition, companion_path
from winter_fleet.runner.harness.claude_code.bundle import composer
from winter_fleet.runner.harness.internal import bundle_publisher as bundle_module
from winter_fleet.runner.harness.internal.bundle_publisher import published_snapshot
from winter_fleet.runner.harness.opencode.bundle import check_ambient_plugins, plugin_identity
from winter_fleet.runner.harness.wiring import first_bindings, publish_harness_bundle
from winter_fleet.runner.host_layout import HOST_CONFIG_FILENAME


def test_composed_opencode_config_preserves_settings_and_denials(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    runtime = _runtime(tmp_path)
    native = bundle / "opencode" / "opencode.json"
    shutil.rmtree(bundle / "opencode" / "prompts")
    native.write_text(json.dumps({"model": "example/model", "permission": {"bash": "deny"}, "plugin": ["extra@1"]}))
    snapshot = publish_harness_bundle(bundle, runtime, selection=first_bindings())
    composed = json.loads((snapshot.path / "opencode" / "opencode.json").read_text())
    assert composed["model"] == "example/model"
    assert composed["permission"] == {"bash": "deny", "question": "deny"}
    worker = json.loads((runtime / "opencode-worker-config.json").read_text())
    assert composed["plugin"] == ["extra@1", *worker["plugin"]]


def test_collision_keeps_previous_snapshot(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    runtime = _runtime(tmp_path)
    first = publish_harness_bundle(bundle, runtime, selection=first_bindings())
    native = bundle / "opencode" / "opencode.json"
    shutil.rmtree(bundle / "opencode" / "prompts")
    native.write_text('{"permission": {"question": "allow"}}')
    with pytest.raises(HarnessBundleError) as raised:
        publish_harness_bundle(bundle, runtime, selection=first_bindings())
    assert raised.value.path == native
    assert published_snapshot(runtime) == first.path.resolve()


def test_runner_plugin_collision_names_native_source_and_keeps_snapshot(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    runtime = _runtime(tmp_path)
    first = publish_harness_bundle(bundle, runtime, selection=first_bindings())
    worker = json.loads((runtime / "opencode-worker-config.json").read_text())
    native = bundle / "opencode" / "opencode.json"
    shutil.rmtree(bundle / "opencode" / "prompts")
    native.write_text(json.dumps({"plugin": worker["plugin"]}))

    with pytest.raises(HarnessBundleError) as raised:
        publish_harness_bundle(bundle, runtime, selection=first_bindings())
    assert raised.value.path == native
    assert str(runtime / "opencode-worker-config.json") in str(raised.value)
    assert published_snapshot(runtime) == first.path.resolve()


def test_plugin_identities_across_scopes(tmp_path: Path) -> None:
    assert plugin_identity("@vendor/extra@1.2") == "@vendor/extra"
    assert plugin_identity("file:///tmp/Extra.ts") == "extra"
    bundle = _bundle(tmp_path)
    runtime = _runtime(tmp_path)
    (bundle / "opencode" / "plugins").mkdir()
    (bundle / "opencode" / "plugins" / "extra.ts").write_text("export default () => ({})")
    shutil.rmtree(bundle / "opencode" / "prompts")
    (bundle / "opencode" / "opencode.json").write_text('{"plugin": ["file:///tmp/extra.ts"]}')
    with pytest.raises(HarnessBundleError, match="duplicate plugin"):
        publish_harness_bundle(bundle, runtime, selection=first_bindings())
    (bundle / "opencode" / "opencode.json").write_text("{}")
    snapshot = publish_harness_bundle(bundle, runtime, selection=first_bindings())
    project = tmp_path / "project"
    (project / ".opencode").mkdir(parents=True)
    (project / ".opencode" / "opencode.json").write_text('{"plugin": ["file:///elsewhere/extra.js"]}')
    with pytest.raises(HarnessBundleError, match=r"extra\.ts.*opencode\.json"):
        check_ambient_plugins(snapshot.path / "opencode", project, {"HOME": str(tmp_path / "empty")})
    (project / ".opencode" / "opencode.json").write_text("{}")
    home = tmp_path / "home"
    user = home / ".config" / "opencode"
    user.mkdir(parents=True)
    (user / "opencode.jsonc").write_text('// user plugins\n{"plugin": ["file:///elsewhere/extra.js",],}')
    with pytest.raises(HarnessBundleError, match=r"extra\.ts.*opencode\.jsonc"):
        check_ambient_plugins(snapshot.path / "opencode", project, {"HOME": str(home)})


def test_ambient_directory_plugins_collide_with_operator_and_each_other(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    runtime = _runtime(tmp_path)
    (bundle / "opencode" / "plugins").mkdir()
    (bundle / "opencode" / "plugins" / "duplicate.ts").write_text("export const Plugin = () => ({})")
    snapshot = publish_harness_bundle(bundle, runtime, selection=first_bindings())
    project = tmp_path / "project"
    local_plugins = project / ".opencode" / "plugins"
    local_plugins.mkdir(parents=True)
    (local_plugins / "DUPLICATE.js").write_text("export const Plugin = () => ({})")
    home = tmp_path / "home"
    global_plugins = home / ".config" / "opencode" / "plugins"
    global_plugins.mkdir(parents=True)
    with pytest.raises(HarnessBundleError, match=r"duplicate\.ts.*DUPLICATE\.js"):
        check_ambient_plugins(snapshot.path / "opencode", project, {"HOME": str(home)})
    (bundle / "opencode" / "plugins" / "duplicate.ts").unlink()
    snapshot = publish_harness_bundle(bundle, runtime, selection=first_bindings())
    (global_plugins / "duplicate.mjs").write_text("export const Plugin = () => ({})")
    with pytest.raises(HarnessBundleError, match=r"duplicate\.mjs.*DUPLICATE\.js"):
        check_ambient_plugins(snapshot.path / "opencode", project, {"HOME": str(home)})


def _fingerprint(root: Path) -> dict[str, tuple[str, int, int]]:
    return {
        str(p.relative_to(root)): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mode, p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


# --------------------------------------------------------------------------- #
# Config key.


def test_config_dir_absent_is_none(tmp_path: Path) -> None:
    assert load_runner_config(_runtime(tmp_path)).harness_config_dir is None


def test_config_dir_expands_tilde(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    config = load_runner_config(_runtime(tmp_path, "~/harness"))
    assert config.harness_config_dir == tmp_path / "harness"


def test_relative_config_dir_names_key_and_toml(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, "rel/dir")
    with pytest.raises(ConfigError, match=r"\[harness\] config_dir.*rel/dir.*blizzard-host\.toml"):
        load_runner_config(runtime)


def test_config_dir_inside_effective_root_is_rejected(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    inside = runtime.resolve() / "harness-config" / "snapshots"
    path = runtime / HOST_CONFIG_FILENAME
    path.write_text(path.read_text().replace("[runner.harness]\n", f'[runner.harness]\nconfig_dir = "{inside}"\n', 1))
    with pytest.raises(ConfigError, match="inside it"):
        load_runner_config(runtime)


def test_scaffold_round_trip_has_no_bundle(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    assert "config_dir" not in (runtime / HOST_CONFIG_FILENAME).read_text()
    config = load_runner_config(runtime)
    assert config.harness_config_dir is None
    written = load_host_config(runtime).to_toml()
    (runtime / HOST_CONFIG_FILENAME).write_text(written)
    assert load_host_config(runtime).to_toml() == written


def test_to_toml_writes_a_set_config_dir(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, tmp_path / "b")
    assert f'config_dir = "{tmp_path / "b"}"' in load_host_config(runtime).to_toml()


# --------------------------------------------------------------------------- #
# Loader validation: every failure names its path.


def test_missing_config_dir_fails_naming_it(tmp_path: Path) -> None:
    with pytest.raises(HarnessBundleError, match="nope"):
        publish_harness_bundle(tmp_path / "nope", tmp_path / "rt", selection=first_bindings())


def test_stray_bundle_root_entry_fails(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    (bundle / "extra").mkdir()
    with pytest.raises(HarnessBundleError) as raised:
        publish_harness_bundle(bundle, tmp_path / "rt", selection=first_bindings())
    assert raised.value.path == bundle / "extra"


def test_stray_harness_entry_fails(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    (bundle / "claude-code" / "notes.txt").write_text("x")
    with pytest.raises(HarnessBundleError) as raised:
        publish_harness_bundle(bundle, tmp_path / "rt", selection=first_bindings())
    assert raised.value.path == bundle / "claude-code" / "notes.txt"


def test_malformed_json_names_file_line_and_column(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    (bundle / "opencode" / "opencode.json").write_text("{\n  nope")
    with pytest.raises(HarnessBundleError, match=r"opencode\.json.*line 2 column"):
        publish_harness_bundle(bundle, tmp_path / "rt", selection=first_bindings())


def test_json_that_is_not_an_object_fails(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    (bundle / "opencode" / "opencode.json").write_text("[]")
    with pytest.raises(HarnessBundleError, match="JSON object"):
        publish_harness_bundle(bundle, tmp_path / "rt", selection=first_bindings())


def test_companion_escaping_the_harness_dir_fails(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    (bundle / "opencode" / "opencode.json").write_text(json.dumps({"p": "{file:../claude-code/settings.json}"}))
    with pytest.raises(HarnessBundleError, match="escapes"):
        publish_harness_bundle(bundle, tmp_path / "rt", selection=first_bindings())


def test_missing_companion_fails_naming_it(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    (bundle / "opencode" / "prompts" / "p.txt").unlink()
    with pytest.raises(HarnessBundleError) as raised:
        publish_harness_bundle(bundle, tmp_path / "rt", selection=first_bindings())
    assert raised.value.path == bundle / "opencode" / "prompts" / "p.txt"


def test_a_harness_directory_is_validated_even_alone(tmp_path: Path) -> None:
    bundle = tmp_path / "bundle"
    (bundle / "claude-code").mkdir(parents=True)
    (bundle / "claude-code" / "bad.txt").write_text("x")
    with pytest.raises(HarnessBundleError):
        publish_harness_bundle(bundle, tmp_path / "rt", selection=first_bindings())


# --------------------------------------------------------------------------- #
# Companions and snapshot layout.


def test_snapshot_mirrors_layout_and_copies_relative_companions(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    snapshot = publish_harness_bundle(bundle, _runtime(tmp_path), selection=first_bindings())

    assert (snapshot.path / "opencode" / "prompts" / "p.txt").read_text() == _SECRET
    assert (snapshot.path / "claude-code" / "settings.json").is_file()
    assert [h.dirname for h in snapshot.harnesses] == ["claude-code", "opencode"]
    assert snapshot.harnesses[1].entry_points == ("opencode.json",)
    assert published_snapshot(tmp_path / "runner") == snapshot.path.resolve()


def test_absolute_references_are_left_alone(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("x")
    (bundle / "opencode" / "opencode.json").write_text(json.dumps({"p": f"{{file:{outside}}}"}))
    shutil.rmtree(bundle / "opencode" / "prompts")

    snapshot = publish_harness_bundle(bundle, _runtime(tmp_path), selection=first_bindings())

    assert not (snapshot.path / "opencode" / "prompts").exists()
    assert sorted(p.name for p in (snapshot.path / "opencode").iterdir()) == ["opencode.json"]


def test_symlinks_are_dereferenced(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    target = tmp_path / "real.json"
    target.write_text("{}")
    (bundle / "claude-code" / "mcp.json").symlink_to(target)

    snapshot = publish_harness_bundle(bundle, _runtime(tmp_path), selection=first_bindings())

    copied = snapshot.path / "claude-code" / "mcp.json"
    assert copied.is_file() and not copied.is_symlink()


# --------------------------------------------------------------------------- #
# Atomic publish.


def test_unchanged_bundle_reuses_its_snapshot(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    runtime = _runtime(tmp_path)
    first = publish_harness_bundle(bundle, runtime, selection=first_bindings())
    second = publish_harness_bundle(bundle, runtime, selection=first_bindings())

    assert first.path == second.path
    assert len(list((runtime / "harness-config" / "snapshots").iterdir())) == 1
    assert list((runtime / "harness-config" / "staging").iterdir()) == []


def test_changed_bundle_publishes_a_new_snapshot_and_keeps_the_old(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    runtime = _runtime(tmp_path)
    first = publish_harness_bundle(bundle, runtime, selection=first_bindings())
    (bundle / "claude-code" / "settings.json").write_text("{}")
    second = publish_harness_bundle(bundle, runtime, selection=first_bindings())

    assert first.path != second.path
    assert first.path.is_dir()
    assert published_snapshot(runtime) == second.path.resolve()


def test_failure_mid_stage_leaves_the_previous_snapshot_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _bundle(tmp_path)
    runtime = _runtime(tmp_path)
    first = publish_harness_bundle(bundle, runtime, selection=first_bindings())
    (bundle / "claude-code" / "settings.json").write_text("{}")

    def explode(*args: object, **kwargs: object) -> None:
        raise OSError("disk gone")

    monkeypatch.setattr(bundle_module.shutil, "copy2", explode)
    with pytest.raises(HarnessBundleError, match="disk gone"):
        publish_harness_bundle(bundle, runtime, selection=first_bindings())

    assert published_snapshot(runtime) == first.path.resolve()
    assert len(list((runtime / "harness-config" / "snapshots").iterdir())) == 1
    assert list((runtime / "harness-config" / "staging").iterdir()) == []


def test_failure_swapping_current_leaves_the_previous_pointer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = _bundle(tmp_path)
    runtime = _runtime(tmp_path)
    first = publish_harness_bundle(bundle, runtime, selection=first_bindings())
    (bundle / "claude-code" / "settings.json").write_text("{}")

    def explode(*args: object, **kwargs: object) -> None:
        raise OSError("swap failed")

    monkeypatch.setattr(os, "replace", explode)
    with pytest.raises(HarnessBundleError, match="swap failed"):
        publish_harness_bundle(bundle, runtime, selection=first_bindings())

    assert published_snapshot(runtime) == first.path.resolve()
    assert [p.name for p in (runtime / "harness-config").iterdir() if p.name.startswith(".")] == []


# --------------------------------------------------------------------------- #
# Startup wiring.


def test_tick_with_a_malformed_bundle_exits_naming_the_path(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    (bundle / "claude-code" / "settings.json").write_text("{")
    runtime = _runtime(tmp_path, bundle)

    result = CliRunner().invoke(runner_group, ["tick", "--dir", str(runtime)])

    assert result.exit_code != 0
    assert str(bundle / "claude-code" / "settings.json") in result.output
    assert "tick complete" not in result.output


def test_host_with_a_malformed_bundle_fails_before_serving(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = _bundle(tmp_path)
    (bundle / "claude-code" / "stray").write_text("x")
    runtime = _runtime(tmp_path, bundle)
    started: list[str] = []

    def serve(*args: object, **kwargs: object) -> None:
        started.append("served")

    monkeypatch.setattr(cli_runtime, "_serve_host", serve)

    result = CliRunner().invoke(runner_group, ["host", "--dir", str(runtime), "--port", "0"])

    assert result.exit_code != 0
    assert str(bundle / "claude-code" / "stray") in result.output
    assert started == []


def test_host_publishes_during_process_assembly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = _bundle(tmp_path)
    runtime = _runtime(tmp_path, bundle)
    seen: list[Path | None] = []

    def stop(*args: object, **kwargs: object) -> None:
        seen.append(published_snapshot(runtime))
        raise RuntimeError("stop here")

    monkeypatch.setattr(cli_runtime, "_serve_host", stop)
    result = CliRunner().invoke(runner_group, ["host", "--dir", str(runtime), "--port", "0"])

    assert isinstance(result.exception, RuntimeError)
    assert seen[0] is not None
    assert "harness config bundle" in result.output


@pytest.mark.parametrize("command", ["host", "tick"])
def test_runtime_assembles_one_selected_and_published_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    bundle = _bundle(tmp_path)
    runtime = _runtime(tmp_path, bundle)
    selections: list[object] = []
    publications: list[Any] = []
    select = runner_composition.select_harness_bindings
    publish = runner_composition.publish_harness_bundle

    def count_select(*args: Any, **kwargs: Any) -> Any:
        result = select(*args, **kwargs)
        selections.append(result)
        return result

    def count_publish(*args: Any, **kwargs: Any) -> Any:
        assert kwargs["selection"] is selections[0]
        result = publish(*args, **kwargs)
        publications.append(result)
        return result

    monkeypatch.setattr(runner_composition, "select_harness_bindings", count_select)
    monkeypatch.setattr(runner_composition, "publish_harness_bundle", count_publish)

    def serve(*args: object, **kwargs: object) -> None:
        pass

    if command == "host":
        monkeypatch.setattr(cli_runtime, "_serve_host", serve)
    args = [command, "--dir", str(runtime)]
    if command == "host":
        args += ["--port", "0"]
    result = CliRunner().invoke(runner_group, args)
    assert result.exit_code == 0, result.output
    assert len(selections) == len(publications) == 1
    assert publications[0].path == published_snapshot(runtime)


def test_a_tick_refused_over_a_foreign_store_publishes_no_bundle(tmp_path: Path, fake_init_hub: FakeInitHub) -> None:
    bundle = _bundle(tmp_path)
    runtime = _runtime(tmp_path, bundle, fake_init_hub)
    path = runtime / HOST_CONFIG_FILENAME
    path.write_text(path.read_text().replace('id = "rn_init1"', 'id = "rn_other"'))

    result = init_runner(fake_init_hub).invoke(runner_group, ["tick", "--dir", str(runtime)])

    assert result.exit_code != 0
    assert "the store belongs to runner rn_init1" in result.output
    assert published_snapshot(runtime) is None


def test_no_config_dir_creates_no_effective_directory(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    result = CliRunner().invoke(runner_group, ["tick", "--dir", str(runtime)])

    assert not (runtime / "harness-config").exists(), result.output


def test_bundle_is_untouched_by_publish_and_init(tmp_path: Path, fake_init_hub: FakeInitHub) -> None:
    bundle = _bundle(tmp_path)
    runtime = _runtime(tmp_path, bundle, fake_init_hub)
    before = _fingerprint(bundle)

    CliRunner().invoke(runner_group, ["tick", "--dir", str(runtime)])
    assert published_snapshot(runtime) is not None
    assert init_runner(fake_init_hub).invoke(runner_group, ["init", str(runtime)]).exit_code == 0

    assert _fingerprint(bundle) == before


# --------------------------------------------------------------------------- #
# `runner harness status`.


def test_status_reports_sources_and_snapshot_without_contents(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    runtime = _runtime(tmp_path, bundle)
    CliRunner().invoke(runner_group, ["tick", "--dir", str(runtime)])

    result = CliRunner().invoke(runner_group, ["harness", "status", "--dir", str(runtime)])

    assert result.exit_code == 0, result.output
    assert str(bundle / "claude-code") in result.output
    assert "settings.json" in result.output
    assert str(published_snapshot(runtime)) in result.output
    assert "autonomy: dangerous (from [harness] autonomy)" in result.output
    assert _SECRET not in result.output


def test_status_exits_one_when_configured_but_unpublished(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, _bundle(tmp_path))

    result = CliRunner().invoke(runner_group, ["harness", "status", "--dir", str(runtime)])

    assert result.exit_code == 1
    assert "no snapshot is published" in result.output


def test_status_without_a_bundle_names_the_generated_files(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)

    result = CliRunner().invoke(runner_group, ["harness", "status", "--dir", str(runtime)])

    assert result.exit_code == 0, result.output
    assert "config_dir: none" in result.output
    assert "worker-settings.json" in result.output
    assert "opencode-worker-config.json" in result.output


# --------------------------------------------------------------------------- #
# Claude Code composition at publish.


class _Hook(TypedDict):
    type: str
    command: str


class _HookGroup(TypedDict):
    hooks: list[_Hook]


class _Permissions(TypedDict):
    deny: list[str]


class _Settings(TypedDict):
    model: str
    hooks: dict[str, list[_HookGroup]]
    permissions: _Permissions
    disableAllHooks: bool


def _published_settings(runtime: Path) -> _Settings:
    snapshot = published_snapshot(runtime)
    assert snapshot is not None
    return json.loads((snapshot / "claude-code" / "settings.json").read_text())


def test_snapshot_settings_hold_the_operators_keys_and_the_runners_wiring(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    operator = {"model": "opus", "hooks": {"PostToolUse": [{"hooks": [{"type": "command", "command": "mine"}]}]}}
    (bundle / "claude-code" / "settings.json").write_text(json.dumps(operator))
    runtime = _runtime(tmp_path, bundle)

    assert CliRunner().invoke(runner_group, ["tick", "--dir", str(runtime)]).exit_code == 0

    settings = _published_settings(runtime)
    assert settings["model"] == "opus"
    commands = [h["command"] for g in settings["hooks"]["PostToolUse"] for h in g["hooks"]]
    assert commands == ["mine", "winter runner heartbeat"]
    assert "Monitor" in settings["permissions"]["deny"]
    assert settings["disableAllHooks"] is False


def test_snapshot_settings_exist_when_the_operator_supplied_none(tmp_path: Path) -> None:
    bundle = tmp_path / "bundle"
    (bundle / "claude-code").mkdir(parents=True)
    (bundle / "claude-code" / "mcp.json").write_text("{}")
    runtime = _runtime(tmp_path, bundle)

    CliRunner().invoke(runner_group, ["tick", "--dir", str(runtime)])

    assert "SessionEnd" in _published_settings(runtime)["hooks"]


@pytest.mark.parametrize("command", ["tick", "host"])
def test_a_collision_fails_startup_naming_the_native_path_and_keeps_current(tmp_path: Path, command: str) -> None:
    bundle = _bundle(tmp_path)
    runtime = _runtime(tmp_path, bundle)
    CliRunner().invoke(runner_group, ["tick", "--dir", str(runtime)])
    before = published_snapshot(runtime)
    (bundle / "claude-code" / "settings.json").write_text(json.dumps({"permissions": {"allow": ["Read", "Monitor"]}}))

    result = CliRunner().invoke(
        runner_group, [command, "--dir", str(runtime), *(["--port", "0"] if command == "host" else [])]
    )

    assert result.exit_code != 0
    assert str(bundle / "claude-code" / "settings.json") in result.output
    assert "permissions.allow[1]" in result.output
    assert published_snapshot(runtime) == before


def test_the_operators_source_tree_is_byte_identical_after_composition(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    runtime = _runtime(tmp_path, bundle)
    before = _fingerprint(bundle)

    CliRunner().invoke(runner_group, ["tick", "--dir", str(runtime)])

    assert _fingerprint(bundle) == before


def test_status_prints_the_effective_settings_path_and_flags_without_contents(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    (bundle / "claude-code" / "mcp.json").write_text("{}")
    runtime = _runtime(tmp_path, bundle)
    CliRunner().invoke(runner_group, ["tick", "--dir", str(runtime)])

    result = CliRunner().invoke(runner_group, ["harness", "status", "--dir", str(runtime)])

    snapshot = published_snapshot(runtime)
    assert f"claude-code effective settings: {snapshot}/claude-code/settings.json" in result.output
    assert f"--mcp-config={snapshot}/claude-code/mcp.json" in result.output
    assert _SECRET not in result.output


@pytest.mark.parametrize(
    ("reference", "expected"),
    [("./a/../b.json", "b.json"), ("sub/c.json", "sub/c.json"), ("/etc/x", None), ("~/x", None)],
)
def test_a_companion_reference_resolves_to_a_bundle_relative_path_or_is_skipped(
    reference: str, expected: str | None
) -> None:
    resolved = companion_path(reference)

    assert (str(resolved) if resolved is not None else None) == expected


@pytest.mark.parametrize("reference", ["../up.json", "a/../../up.json", "."])
def test_a_companion_reference_that_escapes_the_harness_directory_is_refused(reference: str) -> None:
    with pytest.raises(CompanionEscapes):
        companion_path(reference)


@pytest.mark.parametrize("document", [[], "text", 3, None])
def test_claude_code_compose_fails_a_non_object_settings_document_as_invalid_json_does(
    tmp_path: Path, document: object
) -> None:
    source, staged = tmp_path / "source", tmp_path / "staged"
    source.mkdir()
    staged.mkdir()
    (staged / "settings.json").write_text(json.dumps(document))
    compose = composer(None)

    with pytest.raises(json.JSONDecodeError):
        compose(HarnessComposition(source_dir=source, staged_dir=staged))
    (staged / "settings.json").write_text("{not json")
    with pytest.raises(json.JSONDecodeError):
        compose(HarnessComposition(source_dir=source, staged_dir=staged))

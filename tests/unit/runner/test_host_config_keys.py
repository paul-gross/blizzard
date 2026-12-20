"""Each key of a host file reaches the ``RunnerConfig`` field a reader takes, defaults when absent, is refused when
malformed, and survives ``to_toml`` and ``load`` unchanged."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.support.config_inputs import FLAG_REGISTRY, load_host_config
from tests.support.config_key_documents import document_carrying_every_key
from tests.support.harness_sections import claude_code, opencode
from tests.support.host_files import write_minimal_host
from tests.support.hub_tokens import projected_holding
from tests.support.runner_fakes import NO_TRACING
from winter_fleet.foundation.config_keys import (
    OPEN_TABLE,
    ConfigRegistry,
    ConfigView,
    UndeclaredConfigKey,
)
from winter_fleet.runner import host_config
from winter_fleet.runner.config import (
    DEFAULT_AUTH_SESSION_SECONDS,
    DEFAULT_CONTEXT_SAMPLE_INTERVAL_SECONDS,
    DEFAULT_RUNNER_CEILING_WINDOW_HOURS,
    DEFAULT_WORKER_STDOUT_RETENTION_DAYS,
    ConfigError,
    RunnerConfig,
    worker_shell_refusal,
)
from winter_fleet.runner.config_keys import HOST_REGISTRY
from winter_fleet.runner.harness.claude_code.transcript_limits import TranscriptLimits
from winter_fleet.runner.harness.harness_shared import env_file_text
from winter_fleet.runner.host_config import (
    GRADUATED_WORKSPACE_KEYS,
    RETIRED_KEYS,
    HostConfigError,
    graduated_raw,
    parse,
)
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.hosting.model import HaltedRunner

_TOKEN = "tok"


def _config(root: Path, **kwargs: Any) -> RunnerConfig:
    write_minimal_host(root, **kwargs)
    return load_host_config(root).runner_config()


def _refused_runner(root: Path, **kwargs: Any) -> str:
    """The runner errors a host file with these keys leaves its one runner halted by."""
    write_minimal_host(root, **kwargs)
    (halted,) = projected_holding(load_host_config(root), _TOKEN)
    assert isinstance(halted, HaltedRunner), "the file was accepted"
    return "; ".join(halted.errors)


def _refused_host(root: Path, **kwargs: Any) -> str:
    write_minimal_host(root, **kwargs)
    with pytest.raises(HostConfigError) as raised:
        load_host_config(root)
    return str(raised.value)


def _round_tripped(root: Path) -> RunnerConfig:
    """The runner the host file projects after being written out again from what it loaded. The written file always
    names the autonomy posture, so where it came from is the one thing a round trip is allowed to change."""
    loaded = load_host_config(root)
    (root / "blizzard-host.toml").write_text(loaded.to_toml())
    return replace(load_host_config(root).runner_config(), autonomy_source="")


def test_every_knob_defaults_when_its_key_is_absent(tmp_path: Path) -> None:
    config = _config(tmp_path)
    assert config.worker_scratch_root == (tmp_path / "tmp").resolve()
    assert config.transcripts_ship is False
    assert (config.transcript_record_max_bytes, config.transcript_chunk_max_bytes) == (None, None)
    assert config.worker_stdout_retention_days == DEFAULT_WORKER_STDOUT_RETENTION_DAYS
    assert config.auth_session_seconds == DEFAULT_AUTH_SESSION_SECONDS
    assert config.queue_strict is False
    assert (config.chunk_cap_usd, config.runner_ceiling_usd) == (None, None)
    assert config.runner_ceiling_window_hours == DEFAULT_RUNNER_CEILING_WINDOW_HOURS
    assert (config.context_warn_tokens, config.context_sample_interval_seconds) == (
        None,
        DEFAULT_CONTEXT_SAMPLE_INTERVAL_SECONDS,
    )
    assert (config.judgement_verdict_stale_after_seconds, config.judgement_check_output_chars) == (900, 4000)
    assert config.harness_identity_timeout_seconds == 60.0
    assert claude_code(config).default_model == "claude-opus-5"
    assert claude_code(config).transcript_limits == TranscriptLimits(
        max_file_bytes=64 * 1024 * 1024, max_batch_bytes=8 * 1024 * 1024, context_tail_bytes=1024 * 1024
    )
    assert config.worker_env_passthrough == () and config.worker_path_prepend == ()
    assert config.worker_shell == "/bin/bash"
    assert (config.runner_prompt, config.runner_prompt_file, config.transcripts_root) == ("", "", "")
    assert (config.home_workspace.prompt, config.home_workspace.prompt_file, config.home_workspace.prompt_package) == (
        "",
        "",
        "",
    )
    assert config.public_urls == () and config.trusted_proxies == ()
    assert config.subscriptions == () and config.gates == ()
    assert (claude_code(config).enabled, opencode(config).enabled) == (True, True)


@pytest.mark.parametrize("authored", ["relative/scratch", "/absolute/scratch", "~/scratch", "$HOME/scratch"])
def test_scratch_root_projects_and_round_trips(tmp_path: Path, authored: str) -> None:
    config = _config(tmp_path, top=f'[worker_scratch]\nroot = "{authored}"\n')
    expected = (tmp_path / authored).resolve()
    host = load_host_config(tmp_path)
    assert config.worker_scratch_root == expected
    assert host.resolved_worker_scratch_root == expected
    paths = {entry.path for entry in host.resolved_durable_paths()}
    assert str(expected) in paths
    assert str(expected / "r-<tail>" / "l-<tail>") in paths
    assert str(tmp_path / "worker-tmp") in paths
    assert f'root = "{authored}"' in host.to_toml()
    assert _round_tripped(tmp_path) == replace(config, autonomy_source="")


@pytest.mark.parametrize("value", ['""', '"   "', '"bad\\u0000path"', "42", "true", "[]"])
def test_invalid_scratch_root_refuses_the_host(tmp_path: Path, value: str) -> None:
    assert "worker_scratch.root" in _refused_host(tmp_path, top=f"[worker_scratch]\nroot = {value}\n")


def test_scratch_root_default_inventory_and_render(tmp_path: Path) -> None:
    _config(tmp_path)
    host = load_host_config(tmp_path)
    paths = {entry.path: entry for entry in host.resolved_durable_paths()}
    assert str(tmp_path / "tmp" / "r-<tail>" / "l-<tail>") in paths
    assert paths[str(tmp_path / "data" / "worker-scratch-root")].mode == 0o600
    assert "[worker_scratch]" not in host.to_toml()


def test_non_table_scratch_setting_refuses_the_host(tmp_path: Path) -> None:
    assert "worker_scratch" in _refused_host(tmp_path, top='worker_scratch = "invalid"\n')


def test_every_knob_parses_from_a_hand_written_file_and_survives_a_round_trip(tmp_path: Path) -> None:
    config = _config(
        tmp_path,
        top=(
            'public_url = ["https://a.example", "https://b.example"]\n'
            'trusted_proxies = ["127.0.0.1", "10.0.0.0/8"]\n'
            "\n[transcripts]\nship = true\nrecord_max_bytes = 5000\nchunk_max_bytes = 90000\n"
            "\n[worker_stdout]\nretention_days = 3\n"
            "\n[auth]\nsession_seconds = 3600\n"
        ),
        workspace='prompt_file = "wp.md"\n',
        runner=(
            'gates = ["review"]\nrunner_prompt = "be brief"\ntranscripts_root = "/tmp/t"\n'
            "\n[runner.queue]\nstrict = true\n"
            "\n[runner.cost]\nchunk_cap_usd = 5.0\nrunner_ceiling_usd = 50.0\nwindow_hours = 6.0\n"
            "\n[runner.context]\nwarn_tokens = 300000\nsample_interval_seconds = 15\n"
            "\n[runner.judgement]\nverdict_stale_after_seconds = 300\ncheck_output_chars = 8000\n"
            "\n[runner.harness]\nidentity_timeout_seconds = 12.5\n"
            '\n[runner.claude_code]\ndefault_model = "claude-sonnet-5"\n'
            "\n[runner.claude_code.transcript]\nmax_file_bytes = 4096\nmax_batch_bytes = 2048\ncontext_tail_bytes = 512\n"
            '\n[runner.worker]\nenv_passthrough = ["FOO"]\npath_prepend = ["/opt/bin"]\nshell = "/opt/bin/sh"\n'
        ),
    )
    assert config.public_urls == ("https://a.example", "https://b.example")
    assert config.trusted_proxies == ("127.0.0.1", "10.0.0.0/8")
    assert (config.transcripts_ship, config.transcript_record_max_bytes, config.transcript_chunk_max_bytes) == (
        True,
        5000,
        90000,
    )
    assert config.worker_stdout_retention_days == 3
    assert config.auth_session_seconds == 3600
    assert config.home_workspace.prompt_file == "wp.md"
    assert (config.gates, config.runner_prompt, config.transcripts_root) == (("review",), "be brief", "/tmp/t")
    assert config.queue_strict is True
    assert (config.chunk_cap_usd, config.runner_ceiling_usd, config.runner_ceiling_window_hours) == (5.0, 50.0, 6.0)
    assert (config.context_warn_tokens, config.context_sample_interval_seconds) == (300000, 15)
    assert (config.judgement_verdict_stale_after_seconds, config.judgement_check_output_chars) == (300, 8000)
    assert config.settings_values()["judgement.verdict_stale_after_seconds"] == 300
    assert config.settings_values()["judgement.check_output_chars"] == 8000
    assert config.harness_identity_timeout_seconds == 12.5
    assert config.settings_values()["harness.identity_timeout_seconds"] == 12.5
    assert claude_code(config).default_model == "claude-sonnet-5"
    assert claude_code(config).transcript_limits == TranscriptLimits(
        max_file_bytes=4096, max_batch_bytes=2048, context_tail_bytes=512
    )
    assert config.settings_values()["claude_code.default_model"] == "claude-sonnet-5"
    assert config.settings_values()["claude_code.transcript.max_file_bytes"] == 4096
    assert config.settings_values()["claude_code.transcript.max_batch_bytes"] == 2048
    assert config.settings_values()["claude_code.transcript.context_tail_bytes"] == 512
    assert (config.worker_env_passthrough, config.worker_path_prepend) == (("FOO",), ("/opt/bin",))
    assert config.worker_shell == "/opt/bin/sh"
    assert config.worker_env(NO_TRACING).worker({}, env_file_text()).variables["CLAUDE_CODE_SHELL"] == "/opt/bin/sh"

    assert _round_tripped(tmp_path) == replace(config, autonomy_source="")


@pytest.mark.parametrize(
    ("kwargs", "complaint"),
    [
        ({"top": "[transcripts]\nship = 1\n"}, "ship"),
        ({"top": "[transcripts]\nrecord_max_bytes = 0\n"}, "positive"),
        ({"top": "[auth]\nsession_seconds = 0\n"}, "session_seconds"),
        ({"top": '[transcripts]\nchunk_max_bytes = "big"\n'}, "integer"),
        ({"top": 'public_url = "not-a-url"\n'}, "public_url"),
        ({"top": 'trusted_proxies = ["not an address"]\n'}, "trusted_proxies"),
        ({"top": "[tracing]\nsettle_seconds = -1\n"}, "tracing"),
    ],
)
def test_a_malformed_host_level_value_refuses_the_file(tmp_path: Path, kwargs: dict[str, str], complaint: str) -> None:
    assert complaint in _refused_host(tmp_path, **kwargs)


@pytest.mark.parametrize(
    ("runner", "complaint"),
    [
        ("[runner.queue]\nstrict = 1\n", "strict"),
        ("[runner.judgement]\nverdict_stale_after_seconds = 0\n", "judgement.verdict_stale_after_seconds"),
        ('[runner.judgement]\ncheck_output_chars = "4k"\n', "judgement.check_output_chars"),
        ("[runner.judgement]\ncheck_output_chars = -1\n", "judgement.check_output_chars"),
        ("[runner.harness]\nidentity_timeout_seconds = 0\n", "harness.identity_timeout_seconds"),
        ("[runner.harness]\nidentity_timeout_seconds = -5.0\n", "harness.identity_timeout_seconds"),
        ('[runner.harness]\nidentity_timeout_seconds = "1m"\n', "harness.identity_timeout_seconds"),
        ("[runner.harness]\nidentity_timeout_seconds = true\n", "harness.identity_timeout_seconds"),
        ('[runner.claude_code]\ndefault_model = ""\n', "claude_code.default_model"),
        ("[runner.claude_code]\ndefault_model = 5\n", "claude_code.default_model"),
        ("[runner.claude_code.transcript]\nmax_file_bytes = 0\n", "claude_code.transcript.max_file_bytes"),
        ('[runner.claude_code.transcript]\nmax_batch_bytes = "8M"\n', "claude_code.transcript.max_batch_bytes"),
        ("[runner.claude_code.transcript]\ncontext_tail_bytes = -1\n", "claude_code.transcript.context_tail_bytes"),
        ("[runner.claude_code.transcript]\nmax_file_bytes = 1.5\n", "claude_code.transcript.max_file_bytes"),
        ('[runner.worker]\npath_prepend = ["relative/bin"]\n', "absolute"),
        ('[runner.worker]\nshell = "bash"\n', "shell must be absolute"),
        ('runner_prompt_file = "nowhere.md"\n[runner.claude_code]\nenabled = "yes"\n', "enabled"),
        ('harness_binary = "/a/claude"\n[runner.claude_code]\nbinary = "/b/claude"\n', "not both"),
        ("[runner.claude_code]\nenabled = false\n[runner.opencode]\nenabled = false\n", "enable at least one"),
        ('[runner.harness]\nautonomy = "reckless"\n', "autonomy"),
    ],
)
def test_a_malformed_runner_table_halts_that_runner(tmp_path: Path, runner: str, complaint: str) -> None:
    assert complaint in _refused_runner(tmp_path, runner=runner)


def test_a_worker_path_prepend_expands_a_leading_tilde(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    config = _config(tmp_path / "host", runner='[runner.worker]\npath_prepend = ["~/bin"]\n')
    assert config.worker_path_prepend == (str(tmp_path / "home" / "bin"),)
    assert config.worker_env(NO_TRACING).path_prepend == config.worker_path_prepend


def test_the_missing_path_prepend_entries_name_only_what_is_absent(tmp_path: Path) -> None:
    present = tmp_path / "present"
    present.mkdir()
    config = _config(
        tmp_path / "host", runner=f'[runner.worker]\npath_prepend = ["{present}", "{tmp_path / "gone"}"]\n'
    )
    assert config.missing_worker_path_prepend_entries == (str(tmp_path / "gone"),)


def _workspace_prompt(config: RunnerConfig) -> str:
    return config.home_workspace.resolved_prompt(config.root)


def test_a_workspace_prompt_resolves_from_its_one_knob(tmp_path: Path) -> None:
    root = tmp_path / "host"
    (root).mkdir()
    (root / "wp.md").write_text("from the file")
    assert _workspace_prompt(_config(root, workspace='prompt = "inline"\n')) == "inline"
    assert _workspace_prompt(_config(root, workspace='prompt_file = "wp.md"\n')) == "from the file"
    with pytest.raises(ConfigError, match="does not exist"):
        _workspace_prompt(_config(root, workspace='prompt_file = "absent.md"\n'))


def test_a_packaged_workspace_prompt_is_exclusive_with_the_text_knobs_and_must_exist(tmp_path: Path) -> None:
    assert _workspace_prompt(_config(tmp_path / "a", workspace='prompt_package = "winter"\n'))
    with pytest.raises(ConfigError, match="exclusive"):
        _workspace_prompt(_config(tmp_path / "b", workspace='prompt_package = "winter"\nprompt = "x"\n'))
    with pytest.raises(ConfigError, match="no packaged sample"):
        _workspace_prompt(_config(tmp_path / "c", workspace='prompt_package = "nope"\n'))


def test_a_runner_prompt_file_wins_over_the_inline_text_and_a_missing_one_raises(tmp_path: Path) -> None:
    root = tmp_path / "host"
    root.mkdir()
    (root / "rp.md").write_text("from the file")
    config = _config(root, runner='runner_prompt = "inline"\nrunner_prompt_file = "rp.md"\n')
    assert config.resolved_runner_prompt() == "from the file"
    with pytest.raises(ConfigError, match="does not exist"):
        _config(root, runner='runner_prompt_file = "absent.md"\n').resolved_runner_prompt()


def test_the_declared_subscriptions_are_what_a_runner_names_and_nothing_is_synthesized(tmp_path: Path) -> None:
    top = (
        '[[subscription]]\nslug = "anthropic"\nname = "Anthropic"\nprovider = "anthropic"\n'
        'credentials_path = "/c.json"\nsample_interval_seconds = 120\n'
        '\n[[subscription]]\nslug = "openai"\nname = "OpenAI"\nprovider = "openai"\n'
    )
    naming = _config(tmp_path / "a", top=top, runner='subscription = "anthropic"\n')
    (chosen,) = naming.resolved_subscriptions()
    assert (chosen.slug, chosen.credentials_path, chosen.sample_interval_seconds) == ("anthropic", "/c.json", 120)
    assert _round_tripped(tmp_path / "a") == replace(naming, autonomy_source="")

    declaring_but_naming_none = _config(tmp_path / "b", top=top)
    assert declaring_but_naming_none.resolved_subscriptions() == ()
    assert _config(tmp_path / "c").resolved_subscriptions() == ()


@pytest.mark.parametrize(
    ("top", "complaint"),
    [
        ('[[subscription]]\nslug = "a"\nname = "A"\n', "provider"),
        (
            '[[subscription]]\nslug = "a"\nname = "A"\nprovider = "p"\n[[subscription]]\nslug = "a"\nname = "B"\nprovider = "p"\n',
            "duplicate",
        ),
        ('[[subscription]]\nslug = ""\nname = "A"\nprovider = "p"\n', "slug must not be empty"),
        ('subscription = { slug = "a" }\n', "array of tables"),
    ],
)
def test_a_malformed_subscription_declaration_refuses_the_file(tmp_path: Path, top: str, complaint: str) -> None:
    assert complaint in _refused_host(tmp_path, top=top)


def test_the_session_secret_variable_round_trips_by_name_and_resolves_the_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import base64

    secret = base64.b64encode(b"s" * 48).decode()
    monkeypatch.setenv("MY_SESSION", secret)
    config = _config(tmp_path, top='session_secret_env = "MY_SESSION"\n')
    assert (config.session_secret_env, config.session_secret) == ("MY_SESSION", b"s" * 48)
    assert secret not in load_host_config(tmp_path).to_toml()


def test_the_default_store_is_omitted_from_the_written_file_and_a_custom_one_is_kept(tmp_path: Path) -> None:
    default = _config(tmp_path / "a")
    assert "db_url" not in load_host_config(tmp_path / "a").to_toml()
    assert default.db_url.endswith("/data/host.db")
    custom: Any = _config(tmp_path / "b", top='db_url = "postgresql://runner@db.test/runner"\n')
    assert custom.db_url == "postgresql://runner@db.test/runner"
    assert 'db_url = "postgresql://runner@db.test/runner"' in load_host_config(tmp_path / "b").to_toml()


def test_every_retired_key_graduates_to_its_placement_and_never_into_the_runner() -> None:
    legacy: dict[str, object] = {key: f"v-{key}" for key in RETIRED_KEYS}
    legacy.update(workspace_envs=["e1"], workspace_repo=[], max_agents=2, external_subscription_usage={})

    raw = graduated_raw(legacy, runner_id="rn_graduated", served=("p",))

    (runner,) = raw["runner"]
    (workspace,) = raw["workspace"]
    assert not set(RETIRED_KEYS) & (set(runner) | set(raw))
    assert {GRADUATED_WORKSPACE_KEYS[key] for key in RETIRED_KEYS if key in GRADUATED_WORKSPACE_KEYS} <= set(workspace)
    assert runner["agents"] == 2
    assert all("agents" not in binding for binding in runner["projects"])
    assert runner["subscription"] == "anthropic"


def test_every_declared_host_key_is_read_by_a_load_that_carries_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    read: set[str] = set()
    checked = ConfigView.check

    def recording(view: ConfigView, key: str) -> None:
        read.add(view.join(key))
        checked(view, key)

    monkeypatch.setattr(ConfigView, "check", recording)
    loaded = parse(
        document_carrying_every_key(HOST_REGISTRY),
        layout=HostLayout(tmp_path),
        host=None,
        port=None,
        loop=None,
        flag_registry=FLAG_REGISTRY,
        strict=True,
    )
    loaded.host_view()  # the lazily read tables — [auth] — are read when projected

    unread = [key.path for key in HOST_REGISTRY.keys if key.type != OPEN_TABLE and key.path not in read]
    assert unread == []


def test_an_undeclared_host_key_read_names_the_key_and_the_host_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    without_port = ConfigRegistry("host", tuple(key for key in HOST_REGISTRY.keys if key.path != "port"))
    monkeypatch.setattr(host_config, "HOST_REGISTRY", without_port)
    write_minimal_host(tmp_path)
    with pytest.raises(UndeclaredConfigKey, match=r"'port'.*host") as raised:
        load_host_config(tmp_path)
    assert (raised.value.path, raised.value.registry) == ("port", "host")


def test_a_host_file_carrying_an_undeclared_key_loads_when_read_leniently(tmp_path: Path) -> None:
    write_minimal_host(tmp_path, top="undeclared_probe = 1\n[flags]\nprobe = true\n")
    assert load_host_config(tmp_path, strict=False).runner_config().name == "runner-local"


def _subscription_top(base: str) -> str:
    return (
        f'[[subscription]]\nslug = "anthropic"\nname = "Anthropic"\nprovider = "anthropic"\nusage_api_base = {base}\n'
    )


def test_a_declared_usage_api_base_round_trips_without_its_trailing_slash(tmp_path: Path) -> None:
    top = _subscription_top('"https://gateway.test/anthropic/"')
    config = _config(tmp_path, top=top, runner='subscription = "anthropic"\n')

    (chosen,) = config.resolved_subscriptions()
    assert chosen.usage_api_base == "https://gateway.test/anthropic"
    assert _round_tripped(tmp_path) == replace(config, autonomy_source="")


def test_an_undeclared_usage_api_base_is_none(tmp_path: Path) -> None:
    top = '[[subscription]]\nslug = "anthropic"\nname = "Anthropic"\nprovider = "anthropic"\n'
    (chosen,) = _config(tmp_path, top=top, runner='subscription = "anthropic"\n').resolved_subscriptions()

    assert chosen.usage_api_base is None


@pytest.mark.parametrize(
    "base",
    [
        '"gateway.test"',
        '"ftp://gateway.test"',
        '"http://"',
        '"https://h/p?x=1"',
        '"https://h/p#f"',
        '"https://u:pw@h/p"',
        "7",
    ],
)
def test_a_malformed_usage_api_base_is_refused_without_echoing_the_value(tmp_path: Path, base: str) -> None:
    write_minimal_host(tmp_path, top=_subscription_top(base), runner='subscription = "anthropic"\n')
    with pytest.raises(HostConfigError) as raised:
        load_host_config(tmp_path)

    errors = str(raised.value)
    assert "usage_api_base must be an http(s) URL" in errors
    assert base.strip('"') not in errors.replace("http(s)", "")


_PLAN = '[[subscription]]\nslug = "anthropic"\nname = "Anthropic"\nprovider = "anthropic"\n'


def test_declared_floor_durations_round_trip_and_default_when_absent(tmp_path: Path) -> None:
    top = _PLAN + "unconfirmed_grace_seconds = 90\nassumed_reset_seconds = 45\n"
    config = _config(tmp_path, top=top, runner='subscription = "anthropic"\n')

    (chosen,) = config.resolved_subscriptions()
    assert (chosen.unconfirmed_grace_seconds, chosen.assumed_reset_seconds) == (90, 45)
    assert _round_tripped(tmp_path) == replace(config, autonomy_source="")
    (absent,) = _config(tmp_path, top=_PLAN, runner='subscription = "anthropic"\n').resolved_subscriptions()
    assert (absent.unconfirmed_grace_seconds, absent.assumed_reset_seconds) == (3600, 1800)


@pytest.mark.parametrize("key", ["unconfirmed_grace_seconds", "assumed_reset_seconds"])
@pytest.mark.parametrize("value", ["0", "-1", "1.5", "true", '"60"', "100000000000000"])
def test_a_floor_duration_outside_its_range_is_refused(tmp_path: Path, key: str, value: str) -> None:
    write_minimal_host(tmp_path, top=f"{_PLAN}{key} = {value}\n", runner='subscription = "anthropic"\n')
    with pytest.raises(HostConfigError) as raised:
        load_host_config(tmp_path)

    assert f"{key} must be a whole number" in str(raised.value)


def test_a_worker_shell_that_is_missing_or_not_executable_is_refused(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.write_text("#!/bin/sh\n")
    plain.chmod(0o644)
    runnable = tmp_path / "runnable"
    runnable.write_text("#!/bin/sh\n")
    runnable.chmod(0o755)
    assert "does not exist" in (worker_shell_refusal(str(tmp_path / "gone")) or "")
    assert "not executable" in (worker_shell_refusal(str(plain)) or "")
    assert worker_shell_refusal(str(runnable)) is None
    assert worker_shell_refusal("/bin/bash") is None

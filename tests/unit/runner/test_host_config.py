"""``HostConfig``: a valid ``winter-host.toml`` projects onto one ``RunnerConfig`` per ``[[runner]]``,
every host error is refused naming its entry, and a runner error halts that runner alone."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from tests.support.config_inputs import FLAG_REGISTRY, STRICT, load_host_config
from tests.support.host_files import TEST_WORKSPACE_ID
from tests.support.hub_tokens import projected_holding
from winter_fleet.foundation.config_keys import Lifetime
from winter_fleet.foundation.runner_token_names import HOST_TOKEN_VARIABLE
from winter_fleet.foundation.settings_record.vocabulary import Entry
from winter_fleet.runner import config as runner_config
from winter_fleet.runner.config import ConfigError
from winter_fleet.runner.config_keys import HOST_REGISTRY
from winter_fleet.runner.host_config import (
    BuiltRunner,
    HostConfig,
    HostConfigError,
    ResolvedToken,
    TokenSource,
    resolve_token,
    workspace_toml,
)
from winter_fleet.runner.host_layout import HostLayout
from winter_fleet.runner.hosting.model import HaltedRunner
from winter_fleet.runner.hub.sealed_tokens import StoredToken
from winter_fleet.runner.loop.mode import LoopMode
from winter_fleet.runner.settings.ports import SettingsSnapshot
from winter_fleet.runner.settings_reader import RunnerSettingsReader
from winter_fleet.runner.transactions import RunnerReadTransaction

_TOKEN = "tok-one"


def test_settings_values_cover_registry_and_parser_defaults(tmp_path: Path) -> None:
    host = HostConfig(tmp_path, "sqlite://")
    values = host.settings_values()
    expected = {
        key.path
        for key in HOST_REGISTRY.keys
        if "[]" not in key.path and not key.deprecated and key.lifetime in (Lifetime.PASS, Lifetime.SESSION)
    }
    assert set(values) == expected
    assert values["tick_seconds"] == runner_config.DEFAULT_TICK_SECONDS
    assert values["transcripts.ship"] == host.transcripts.ship
    assert values["tracing.worker_program_services"] == dict(host.tracing.worker_program_services)


_VALID = """
hub_url = "https://hub.example"
host = "0.0.0.0"
port = 9000
public_url = ["https://a.example", "https://b.example"]
trusted_proxies = ["127.0.0.1"]
session_secret_env = "MY_SECRET"

[auth]
superuser = "paul"
hub_role_default = "contributor"

[auth.users]
ann = "guest"

[transcripts]
ship = true
record_max_bytes = 1000

[worker_stdout]
retention_days = 3

[[subscription]]
slug = "anthropic"
name = "Anthropic"
provider = "anthropic"

[[subscription]]
slug = "openai"
name = "OpenAI"
provider = "openai"
sample_interval_seconds = 60

[[workspace]]
id = "ws-a"
root = "/srv/ws"
provider = "winter"
envs = ["e1", "e2"]
max_environments = 4
base_branch = "master"
prompt_package = "winter"

[[workspace.repo]]
name = "repo"
url = "https://example.com/repo.git"

[[workspace]]
id = "ws-b"
root = "/srv/ws"
envs = ["e3"]

[[runner]]
id = "rn_ONE"
name = "r-one"
subscription = "openai"
agents = 5
projects = [{ project = "blizzard", workspace = "ws-a" }, { project = "other", workspace = "ws-a" }]
gates = ["review"]
runner_prompt = "be brief"
transcripts_root = "/tmp/t"

[runner.claude_code]
enabled = true

[runner.opencode]
enabled = false

[runner.queue]
strict = true

[runner.cost]
chunk_cap_usd = 5.0

[runner.worker]
env_passthrough = ["FOO"]
"""


def _write(root: Path, text: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "winter-host.toml").write_text(text)
    return root


def _runner(body: str, extra: str = "") -> str:
    return (
        f'{extra}\n[[workspace]]\nid = "ws"\nroot = "/w"\n\n[[runner]]\nname = "r-one"\n'
        f'agents = 1\nprojects = [{{ project = "p", workspace = "ws" }}]\n{body}\n'
    )


def _refusal(tmp_path: Path, text: str) -> str:
    with pytest.raises(HostConfigError) as raised:
        load_host_config(_write(tmp_path / "host", text))
    return str(raised.value)


def _built(config: HostConfig, token: str) -> BuiltRunner:
    (built,) = projected_holding(config, token)
    assert isinstance(built, BuiltRunner), built
    return built


def test_a_valid_file_projects_each_key_to_its_runner_field(tmp_path: Path) -> None:
    root = _write(tmp_path / "host", _VALID.replace('[[workspace]]\nid = "ws-b"', '[[workspace]]\nid = "ws-b"\n'))
    config = load_host_config(root, host="127.0.0.1")
    built = _built(config, _TOKEN)
    projected = built.config
    assert built.id == "rn_ONE"
    assert (projected.name, projected.host, projected.port, projected.hub_url) == (
        "r-one",
        "127.0.0.1",
        9000,
        "https://hub.example",
    )
    assert projected.db_url == HostLayout(root.resolve()).default_db_url
    assert projected.public_urls == ("https://a.example", "https://b.example")
    assert projected.trusted_proxies == ("127.0.0.1",)
    assert projected.session_secret_env == "MY_SECRET"
    assert (projected.auth_superuser, projected.auth_hub_role_default, projected.auth_users) == (
        "paul",
        "contributor",
        (("ann", "guest"),),
    )
    assert (projected.transcripts_ship, projected.transcript_record_max_bytes) == (True, 1000)
    assert projected.worker_stdout_retention_days == 3
    assert projected.hub_token == "tok-one"
    assert projected.projects == ("blizzard", "other")
    assert (projected.home_workspace.id, projected.home_workspace.root, projected.home_workspace.envs) == (
        "ws-a",
        "/srv/ws",
        ("e1", "e2"),
    )
    assert (
        projected.home_workspace.max_environments,
        projected.home_workspace.base_branch,
        projected.home_workspace.prompt_package,
    ) == (
        4,
        "master",
        "winter",
    )
    assert [repo.name for repo in projected.home_workspace.repos] == ["repo"]
    assert (projected.gates, projected.runner_prompt, projected.transcripts_root) == (("review",), "be brief", "/tmp/t")
    assert projected.queue_strict is True
    assert projected.chunk_cap_usd == 5.0
    assert projected.worker_env_passthrough == ("FOO",)
    assert [s.slug for s in projected.subscriptions] == ["openai"]
    assert projected.subscriptions[0].sample_interval_seconds == 60
    assert not projected.harness_sections.of("opencode").enabled


def test_a_runner_naming_no_subscription_projects_none(tmp_path: Path) -> None:
    config = load_host_config(_write(tmp_path / "host", _runner('id = "x"')))
    assert _built(config, _TOKEN).config.subscriptions == ()


def test_the_store_url_defaults_and_overrides(tmp_path: Path) -> None:
    default = load_host_config(_write(tmp_path / "a", _runner("")))
    assert default.db_url == f"sqlite:///{(tmp_path / 'a' / 'data' / 'host.db').resolve()}"
    assert "db_url" not in default.to_toml()
    overridden = load_host_config(_write(tmp_path / "b", 'db_url = "postgresql://h/db"\n' + _runner('id = "x"')))
    assert overridden.db_url == "postgresql://h/db"
    assert 'db_url = "postgresql://h/db"' in overridden.to_toml()
    assert _built(overridden, _TOKEN).config.db_url == "postgresql://h/db"


@pytest.fixture
def clean_seeds(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in vars(runner_config):
        if name.startswith("ENV_") and isinstance(value := getattr(runner_config, name), str):
            monkeypatch.delenv(value, raising=False)
    monkeypatch.delenv("BZ_HARNESS_BINARY", raising=False)


@pytest.mark.usefixtures("clean_seeds")
def test_a_scaffold_round_trips_through_load(tmp_path: Path) -> None:
    scaffold = HostConfig.scaffold(tmp_path / "host", hub_url="https://hub.example", projects=("alpha", "beta"))
    text = scaffold.to_toml()
    reloaded = load_host_config(_write(tmp_path / "host", text))
    (entry,) = reloaded.runners
    assert entry.id is None
    assert (entry.name, entry.subscription) == (runner_config.DEFAULT_RUNNER_NAME, "anthropic")
    assert [(b.project, b.workspace) for b in entry.bindings] == [
        ("alpha", TEST_WORKSPACE_ID),
        ("beta", TEST_WORKSPACE_ID),
    ]
    assert entry.own is not None and entry.own.agents == 1
    assert [s.slug for s in reloaded.subscriptions] == ["anthropic"]
    assert reloaded.hub_url == "https://hub.example"
    assert reloaded.to_toml() == text
    (halted,) = reloaded.projections()
    assert isinstance(halted, HaltedRunner)
    no_id, no_token = halted.errors
    assert no_id == "has no id"
    assert no_token.startswith(f"has no hub token: set it with `winter-fleet runner token set --runner {entry.name}`")
    assert "BZ_HUB_TOKEN" not in no_token
    assert "[hub_tokens]" not in no_token
    assert "`winter hub runner enroll <id> --hub-url https://hub.example`" in no_token


@pytest.mark.usefixtures("clean_seeds")
def test_a_scaffold_seeds_its_runner_from_the_environment_and_declares_no_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BZ_WORKSPACE_ROOT", "/ws")
    monkeypatch.setenv("BZ_WORKSPACE_ENVS", "x1, x2")
    monkeypatch.setenv(runner_config.ENV_GATES, "review")
    monkeypatch.setenv(runner_config.ENV_PORT, "8500")
    scaffold = HostConfig.scaffold(tmp_path / "host")
    text = scaffold.to_toml()
    reloaded = load_host_config(_write(tmp_path / "host", text))
    assert reloaded.workspaces == ()
    assert "[[workspace]]" not in text and "/ws" not in text
    assert reloaded.port == 8500
    assert reloaded.runners[0].own is not None and reloaded.runners[0].own.gates == ("review",)
    assert [(b.project, b.workspace) for b in reloaded.runners[0].bindings] == [
        (project, TEST_WORKSPACE_ID) for project in runner_config.SCAFFOLD_PROJECTS
    ]


@pytest.mark.parametrize(
    ("text", "names"),
    [
        (
            "[[subscription]]\nslug = 'a'\nname = 'A'\nprovider = 'p'\n[[subscription]]\nslug = 'a'\nname = 'B'\nprovider = 'p'\n",
            ["duplicate [[subscription]] slug 'a'"],
        ),
        ('[[workspace]]\nid = "w"\n[[workspace]]\nid = "w"\n', ["duplicate [[workspace]] id 'w'"]),
        (
            '[[workspace]]\nid = "w1"\nroot = "/r"\nenvs = ["e1", "e2"]\n[[workspace]]\nid = "w2"\nroot = "/r"\nenvs = ["e2"]\n',
            ["[[workspace]] 'w2'", "e2"],
        ),
        (
            '[[workspace]]\nid = "w1"\nroot = "/r"\nenvs = ["e1"]\n[[workspace]]\nid = "w2"\nroot = "/r/x/.."\nenvs = ["e1"]\n',
            ["[[workspace]] 'w2'", "'w1'", "e1"],
        ),
        (
            '[[workspace]]\nid = "w1"\nprovider = "basic"\nroot = "/r"\nenvs = ["e1"]\n'
            '[[workspace]]\nid = "w2"\nprovider = "basic"\nroot = "/r/"\nenvs = ["e2"]\n',
            ["[[workspace]] 'w2'", "basic workspace", "'w1'"],
        ),
        ('[[workspace]]\nroot = "/r"\n', ["[[workspace]] #1"]),
        ('[[workspace]]\nid = "w"\nprovider = "nope"\n', ["[[workspace]] 'w'", "provider"]),
        (
            '[[runner]]\nname = "a"\nid = "x"\nprojects = []\n[[runner]]\nname = "b"\nid = "x"\nprojects = []\n',
            ["the id 'x'"],
        ),
        ('[[runner]]\nname = "a"\nprojects = []\n[[runner]]\nname = "a"\nprojects = []\n', ["the name 'a'"]),
        ('[[runner]]\nid = "x"\nprojects = []\n', ["[[runner]] #1 has no name"]),
        ('port = "abc"\n', ["port"]),
        ("public_url = 5\n", ["public_url"]),
        ('[hub_tokens]\nr-one = "tok"\n', ["'hub_tokens' has no home under a host", "winter-fleet runner token set"]),
    ],
)
def test_a_host_error_refuses_the_file_naming_its_entry(tmp_path: Path, text: str, names: list[str]) -> None:
    message = _refusal(tmp_path, text)
    for name in names:
        assert name in message


def test_more_than_one_runner_without_a_host_token_is_a_host_error_naming_it(tmp_path: Path) -> None:
    text = '[[runner]]\nname = "a"\nprojects = []\n[[runner]]\nname = "b"\nprojects = []\n'
    message = _refusal(tmp_path, text)
    assert message == f"more than one [[runner]] needs a host token ({HOST_TOKEN_VARIABLE}), and none is set"


def test_more_than_one_runner_under_a_host_token_loads_and_an_offline_verb_names_which(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(HOST_TOKEN_VARIABLE, "host-token")
    config = load_host_config(
        _write(
            tmp_path / "host",
            '[[runner]]\nname = "a"\nid = "rn_a"\nprojects = []\n[[runner]]\nname = "b"\nprojects = []\n',
        )
    )
    assert [entry.name for entry in config.runners] == ["a", "b"]
    assert config.sole_runner("b").name == "b"
    assert config.sole_runner("rn_a").name == "a"
    with pytest.raises(HostConfigError, match="name one with --runner"):
        config.sole_runner()
    with pytest.raises(HostConfigError, match="declares no runner 'c'"):
        config.sole_runner("c")


def test_a_deferred_disagreement_of_the_runners_tool_profiles_is_recorded_on_the_config(tmp_path: Path) -> None:
    second = _runner('id = "rn_2"\n[runner.worker]\npath_prepend = ["/opt/two"]').replace('"r-one"', '"r-two"')
    first = _runner('id = "rn_1"\n[runner.worker]\npath_prepend = ["/opt/one"]', 'host_token = "tok"')
    root = _write(tmp_path / "host", first + second[second.index("[[runner]]") :])

    config = HostConfig.load(root, flag_registry=FLAG_REGISTRY, strict=STRICT, defer_tool_agreement=True)

    assert config.tool_profile_conflict is not None


def test_a_malformed_file_is_a_host_error(tmp_path: Path) -> None:
    assert "cannot be read" in _refusal(tmp_path, "this is = = not toml")


def test_a_host_error_names_every_offending_entry_at_once(tmp_path: Path) -> None:
    message = _refusal(tmp_path, 'port = "x"\n[[workspace]]\nroot = "/r"\n[[runner]]\nid = "x"\n')
    assert message.count("\n") >= 2
    assert "port" in message and "[[workspace]] #1" in message and "[[runner]] #1 has no name" in message


def test_a_runner_error_halts_that_runner_and_leaves_its_sibling_intact(tmp_path: Path) -> None:
    broken = load_host_config(_write(tmp_path / "host", _runner("")))
    healthy = load_host_config(_write(tmp_path / "h2", _runner('id = "rn_2"').replace('"r-one"', '"r-two"')))
    (alone,) = projected_holding(healthy, _TOKEN)
    halted, sibling = projected_holding(replace(healthy, runners=broken.runners + healthy.runners), _TOKEN)
    assert isinstance(halted, HaltedRunner)
    assert (halted.name, halted.id) == ("r-one", None)
    assert any("has no id" in error for error in halted.errors)
    assert sibling == alone and isinstance(sibling, BuiltRunner)


def test_a_subscription_the_host_does_not_serve_halts_nothing_and_resolves_as_naming_none(tmp_path: Path) -> None:
    config = load_host_config(_write(tmp_path / "host", _runner('id = "rn_1"\nsubscription = "missing"')))
    (built,) = projected_holding(config, _TOKEN)
    assert isinstance(built, BuiltRunner)
    assert built.config.subscriptions == ()
    assert any("missing" in error for error in config.binding_problems(config.runners[0]))


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ("", "has no id"),
        ('id = "x"\nagents = 1\nprojects = [{ project = "p", workspace = "ws", agents = 1 }]', "`[[runner]] agents`"),
        ('id = "x"\nprojects = [{ project = "p", workspace = "ws" }]', "has no agents"),
        ('id = "x"\nagents = 0\nprojects = [{ project = "p", workspace = "ws" }]', "agents must be a positive integer"),
        (
            'id = "x"\nagents = 1\nprojects = [{ project = "p", workspace = "ws" }, { project = "p", workspace = "ws" }]',
            "bound more than once",
        ),
        ('id = "x"\n[runner.claude_code]\nenabled = false\n[runner.opencode]\nenabled = false', "enable at least one"),
        ('id = "x"\ntoken_env = "T"', "'token_env' has no home"),
        ('id = "x"\nmax_agents = 3', "'max_agents' has no home"),
        ('id = "x"\nworkspace_root = "/r"', "[[workspace]] root"),
        ('id = "x"\nrunner_id = "r"', "'runner_id' has no home"),
        ('id = "x"\n[runner.external_subscription_usage]\nsample_interval_seconds = 5', "[[subscription]]"),
        ('id = "x"\ngates = "review"', "gates must be a list"),
        ('id = "x"\n[runner.harness]\nautonomy = "reckless"', "autonomy"),
        ('id = "x"\n[runner.worker.env]\nANTHROPIC_MODEL = "m"', "worker.env ANTHROPIC_MODEL"),
        ('id = "x"\n[runner.worker]\nenv_file = "relative.env"', "worker.env_file must be an absolute path"),
    ],
)
def test_each_runner_error_halts_only_that_runner(tmp_path: Path, body: str, error: str) -> None:
    text = _runner(body).replace(
        'agents = 1\nprojects = [{ project = "p", workspace = "ws" }]\n',
        "" if "projects" in body else 'agents = 1\nprojects = [{ project = "p", workspace = "ws" }]\n',
    )
    (halted,) = projected_holding(load_host_config(_write(tmp_path / "host", text)), _TOKEN)
    assert isinstance(halted, HaltedRunner)
    assert any(error in message for message in halted.errors), halted.errors


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ('id = "x"\nsubscription = "nope"', "does not declare"),
        ('id = "x"\nagents = 1\nprojects = [{ project = "p", workspace = "nowhere" }]', "'nowhere'"),
    ],
)
def test_a_binding_or_subscription_the_host_does_not_serve_halts_no_runner(
    tmp_path: Path, body: str, error: str
) -> None:
    text = _runner(body).replace(
        'agents = 1\nprojects = [{ project = "p", workspace = "ws" }]\n',
        "" if "projects" in body else 'agents = 1\nprojects = [{ project = "p", workspace = "ws" }]\n',
    )
    config = load_host_config(_write(tmp_path / "host", text))
    (built,) = projected_holding(config, _TOKEN)
    assert isinstance(built, BuiltRunner)
    assert any(error in message for message in config.binding_problems(config.runners[0]))


def test_a_runner_with_no_projects_key_is_a_runner_error_and_an_empty_list_serves_none(tmp_path: Path) -> None:
    absent = _runner("").replace('agents = 1\nprojects = [{ project = "p", workspace = "ws" }]\n', "")
    (halted,) = projected_holding(load_host_config(_write(tmp_path / "a", absent)), _TOKEN)
    assert isinstance(halted, HaltedRunner) and any("has no projects" in e for e in halted.errors)
    empty = absent.replace('name = "r-one"\n', 'name = "r-one"\nid = "x"\nprojects = []\n')
    built = _built(load_host_config(_write(tmp_path / "b", empty)), _TOKEN)
    assert built.config.projects == () and built.config.bindings == ()
    assert (built.config.home_workspace.id, built.config.home_workspace.root) == ("ws", "/w")


def test_a_runner_may_bind_projects_to_several_workspaces(tmp_path: Path) -> None:
    text = (
        '[[workspace]]\nid = "a"\nenvs = ["e1"]\n[[workspace]]\nid = "b"\nenvs = ["e2"]\n[[runner]]\nname = "r-one"\nid = "x"\n'
        'agents = 1\nprojects = [{ project = "p", workspace = "a" }, { project = "q", workspace = "b" }]\n'
    )
    built = _built(load_host_config(_write(tmp_path / "host", text)), _TOKEN)
    assert [(b.project, b.workspace) for b in built.config.bindings or ()] == [("p", "a"), ("q", "b")]


@pytest.mark.parametrize(
    "key",
    [
        "token_env",
        "runner_id",
        "workspace_id",
        "workspace_root",
        "workspace_envs",
        "workspace_provider",
        "workspace_repo",
        "workspace_prompt",
        "workspace_prompt_file",
        "workspace_prompt_package",
        "max_agents",
        "external_subscription_usage",
    ],
)
def test_a_legacy_key_with_no_home_is_a_host_error_naming_where_it_goes(tmp_path: Path, key: str) -> None:
    message = _refusal(tmp_path, f"{key} = 1\n")
    assert f"'{key}' has no home under a host" in message


@pytest.mark.parametrize(
    ("key", "home"),
    [
        ("gates", "[[runner]]"),
        ("base_branch", "[[workspace]]"),
        ("harness", "[[runner]]"),
        ("queue", "[[runner]]"),
        ("worker", "[[runner]]"),
        ("claude_code", "[[runner]]"),
        ("max_environments", "[[workspace]]"),
        ("provider", "[[workspace]]"),
        ("repo", "[[workspace]]"),
    ],
)
def test_a_runner_or_workspace_key_at_the_top_level_is_a_host_error_naming_its_home(
    tmp_path: Path, key: str, home: str
) -> None:
    message = _refusal(tmp_path, f"{key} = 1\n")
    assert f"{key!r} belongs under {home}" in message


def test_other_unknown_keys_keep_their_tolerance(tmp_path: Path) -> None:
    config = load_host_config(_write(tmp_path / "host", "something_new = 1\n" + _runner('id = "x"')))
    assert config.runners[0].id == "x"


def test_a_directory_with_only_the_flat_file_is_refused_naming_graduation_and_changes_nothing(tmp_path: Path) -> None:
    root = tmp_path / "old"
    root.mkdir()
    (root / "blizzard-runner.toml").write_text('db_url = "sqlite://"\n')
    before = sorted(p.name for p in root.iterdir())
    with pytest.raises(HostConfigError, match=r"docs/upgrade\.md"):
        load_host_config(root)
    assert sorted(p.name for p in root.iterdir()) == before


def test_an_uninitialised_directory_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not an initialized host"):
        load_host_config(tmp_path)


def test_token_precedence_follows_the_specs_order(tmp_path: Path) -> None:
    variable = HOST_TOKEN_VARIABLE
    dotenv = f"{variable}=from-dotenv\n"
    assert resolve_token(variable, environ={variable: "env"}, from_file="file", dotenv_text=dotenv) == ResolvedToken(
        "env", TokenSource.ENVIRONMENT
    )
    assert resolve_token(variable, environ={}, from_file="file", dotenv_text=dotenv) == ResolvedToken(
        "file", TokenSource.HOST_FILE
    )
    assert resolve_token(variable, environ={}, dotenv_text=dotenv) == ResolvedToken("from-dotenv", TokenSource.DOTENV)
    assert resolve_token(variable, environ={}).source is TokenSource.NONE


def test_the_host_token_resolves_in_the_same_order(tmp_path: Path) -> None:
    root = _write(tmp_path / "host", 'host_token = "file-token"\n' + _runner('id = "x"'))
    (root / ".env").write_text(f"{HOST_TOKEN_VARIABLE}=dot\n")
    assert load_host_config(root).host_token == ResolvedToken("file-token", TokenSource.HOST_FILE)


@pytest.mark.parametrize(
    ("stored", "built", "token"),
    [
        (StoredToken.opened("sealed", 3), True, "sealed"),
        (StoredToken.unreadable("gen-gone", 3), True, ""),
        (StoredToken.absent(), False, ""),
    ],
    ids=["opened", "unreadable", "absent"],
)
def test_a_runner_projects_over_its_stored_token_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored: StoredToken, built: bool, token: str
) -> None:
    root = _write(tmp_path / "host", _runner('id = "x"'))
    (root / ".env").write_text("BZ_HUB_TOKEN_R_ONE=deprecated\n")
    monkeypatch.setenv("BZ_HUB_TOKEN_R_ONE", "deprecated")
    config = load_host_config(root)

    projection = config.project(config.runners[0], stored)

    assert isinstance(projection, BuiltRunner) is built
    if isinstance(projection, BuiltRunner):
        assert (projection.config.hub_token, projection.token) == (token, stored)
    else:
        assert any("`winter-fleet runner token set --runner r-one`" in error for error in projection.errors)


def test_a_credential_file_others_can_read_earns_a_warning_and_a_private_one_does_not(tmp_path: Path) -> None:
    text = 'host_token = "t"\n' + _runner('id = "x"')
    root = _write(tmp_path / "open", text)
    root.joinpath("winter-host.toml").chmod(0o644)
    assert len(load_host_config(root).warnings) == 1
    private = _write(tmp_path / "private", text)
    private.joinpath("winter-host.toml").chmod(0o600)
    assert load_host_config(private).warnings == ()
    plain = _write(tmp_path / "plain", _runner('id = "x"'))
    plain.joinpath("winter-host.toml").chmod(0o644)
    assert load_host_config(plain).warnings == ()
    unreadable = _write(tmp_path / "unreadable", text)
    unreadable.joinpath("winter-host.toml").chmod(0o620)
    assert load_host_config(unreadable).warnings == ()


def test_the_session_secret_resolves_from_the_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOST_SECRET", "x")
    message = _refusal(tmp_path, 'session_secret_env = "HOST_SECRET"\n')
    assert "session_secret_env" in message


def test_tracing_transcripts_and_worker_stdout_are_host_tables(tmp_path: Path) -> None:
    config = load_host_config(_write(tmp_path / "host", _VALID))
    assert config.transcripts.ship and config.worker_stdout.retention_days == 3
    assert config.tracing == load_host_config(_write(tmp_path / "plain", _runner('id = "x"'))).tracing
    assert config.runners[0].own is not None


def test_a_hub_token_never_appears_in_the_repr_of_a_host_or_runner_config() -> None:
    host = HostConfig(root=Path("/h"), db_url="sqlite://", host_token=ResolvedToken("tok-secret-host"))
    runner = runner_config.RunnerConfig(root=Path("/h"), db_url="sqlite://", hub_token="tok-secret-runner")

    assert "tok-secret-host" not in repr(host)
    assert "tok-secret-runner" not in repr(runner)


def _graduated(tmp_path: Path, legacy: dict[str, object], served: tuple[str, ...] = ()) -> HostConfig:
    return HostConfig.graduated(
        tmp_path, legacy, runner_id="rn_graduated", served=served, flag_registry=FLAG_REGISTRY, strict=STRICT
    )


def test_a_flat_runner_file_graduates_to_one_workspace_and_one_runner_under_the_stores_id(tmp_path: Path) -> None:
    host = _graduated(
        tmp_path,
        {
            "hub_url": "http://hub.test:8421",
            "port": 9001,
            "db_url": f"sqlite:///{tmp_path}/data/runner.db",
            "token_env": "BZ_HUB_TOKEN",
            "runner_id": "rn_graduated",
            "name": "box",
            "workspace_id": "ws-box",
            "workspace_root": str(tmp_path / "workspace"),
            "workspace_envs": ["e1", "e2"],
            "max_environments": 3,
            "max_agents": 2,
            "projects": ["default", "web"],
            "gates": [],
            "external_subscription_usage": {"sample_interval_seconds": 900},
        },
    )

    assert (host.hub_url, host.port, host.db_url) == ("http://hub.test:8421", 9001, host.layout.default_db_url)
    [workspace] = host.workspaces
    assert (workspace.id, workspace.envs, workspace.max_environments) == ("ws-box", ("e1", "e2"), 3)
    runner = host.sole_runner("box")
    assert (runner.id, runner.errors) == ("rn_graduated", ())
    assert [(b.project, b.workspace) for b in runner.bindings] == [
        ("default", "ws-box"),
        ("web", "ws-box"),
    ]
    assert runner.own is not None and runner.own.agents == 2
    [subscription] = host.subscriptions
    assert (runner.subscription, subscription.slug, subscription.sample_interval_seconds) == (
        "anthropic",
        "anthropic",
        900,
    )


def test_two_basic_workspaces_whose_roots_resolve_to_one_directory_are_refused_naming_both(tmp_path: Path) -> None:
    (tmp_path / "host" / "pool").mkdir(parents=True)
    (tmp_path / "alias").symlink_to(tmp_path / "host" / "pool")
    text = (
        '[[workspace]]\nid = "w1"\nprovider = "basic"\nroot = "pool"\nenvs = ["e1"]\n'
        f'[[workspace]]\nid = "w2"\nprovider = "basic"\nroot = "{tmp_path / "alias"}"\nenvs = ["e2"]\n'
    )

    message = _refusal(tmp_path, text)

    assert "[[workspace]] 'w2'" in message and "workspace 'w1'" in message
    assert str((tmp_path / "host" / "pool").resolve()) in message


def test_winter_workspace_with_multiple_environments_requires_a_spawn_root(tmp_path: Path) -> None:
    message = _refusal(tmp_path, '[[workspace]]\nid = "w"\nenvs = ["e1", "e2"]\n')
    assert "[[workspace]] 'w'" in message
    assert "shared spawn root" in message


def test_winter_workspaces_on_one_root_naming_disjoint_environments_load(tmp_path: Path) -> None:
    text = (
        '[[workspace]]\nid = "w1"\nroot = "/r"\nenvs = ["e1"]\n[[workspace]]\nid = "w2"\nroot = "/r/"\nenvs = ["e2"]\n'
    )
    _write(tmp_path, text)

    assert [w.id for w in load_host_config(tmp_path).workspaces] == ["w1", "w2"]


def test_a_flat_runner_file_naming_no_projects_graduates_bound_to_what_the_hub_last_served(tmp_path: Path) -> None:
    runner = _graduated(tmp_path, {"runner_id": "legacy-name"}, served=("default",)).sole_runner("legacy-name")
    assert [(b.project, b.workspace) for b in runner.bindings] == [("default", "workspace-local")]
    assert runner.own is not None and runner.own.agents == 1


def test_a_flat_runner_file_declaring_one_subscription_names_it_and_several_are_refused(tmp_path: Path) -> None:
    plan = {"slug": "team", "name": "Team", "provider": "anthropic"}
    assert _graduated(tmp_path, {"subscription": [plan]}).sole_runner(None).subscription == "team"
    with pytest.raises(ConfigError, match="graduate it by hand"):
        _graduated(tmp_path, {"subscription": [plan, {**plan, "slug": "other"}]})


def test_the_loop_is_timed_unless_the_file_says_stepped(tmp_path: Path) -> None:
    assert load_host_config(_write(tmp_path / "default", _VALID)).loop is LoopMode.TIMED
    assert load_host_config(_write(tmp_path / "stepped", 'loop = "stepped"\n' + _VALID)).loop is LoopMode.STEPPED


def test_a_loop_flag_overrides_the_file_for_one_load(tmp_path: Path) -> None:
    root = _write(tmp_path / "host", 'loop = "stepped"\n' + _VALID)

    assert load_host_config(root, loop=LoopMode.TIMED).loop is LoopMode.TIMED
    assert load_host_config(root).loop is LoopMode.STEPPED


@pytest.mark.parametrize("value", ['"paced"', "3", "true"])
def test_a_loop_that_is_neither_timed_nor_stepped_is_refused_naming_the_key(tmp_path: Path, value: str) -> None:
    root = _write(tmp_path / "host", f"loop = {value}\n" + _VALID)

    with pytest.raises(HostConfigError) as refused:
        load_host_config(root)

    assert any(error.startswith("loop: loop must be one of") for error in refused.value.errors)


def test_tick_seconds_is_read_from_the_file_and_rewritten_only_when_stated(tmp_path: Path) -> None:
    unstated = load_host_config(_write(tmp_path / "unstated", _VALID))
    stated = load_host_config(_write(tmp_path / "stated", "tick_seconds = 0.5\n" + _VALID))

    assert unstated.tick_seconds is None
    assert "\ntick_seconds =" not in unstated.to_toml()
    assert stated.tick_seconds == 0.5
    assert load_host_config(_write(tmp_path / "again", stated.to_toml())).tick_seconds == 0.5


def test_a_scaffold_states_no_tick_seconds(tmp_path: Path) -> None:
    assert "\ntick_seconds =" not in HostConfig.scaffold(tmp_path).to_toml()


@pytest.mark.parametrize("value", ["0", "-1", '"30"', "true"])
def test_a_tick_seconds_that_is_not_a_positive_number_is_refused_naming_the_key(tmp_path: Path, value: str) -> None:
    root = _write(tmp_path / "host", f"tick_seconds = {value}\n" + _VALID)

    with pytest.raises(HostConfigError) as refused:
        load_host_config(root)

    assert any(error.startswith("tick_seconds: tick_seconds must be a positive") for error in refused.value.errors)


@pytest.mark.parametrize("key", ["hub_timeout_seconds", "shutdown_drain_seconds"])
def test_a_wait_is_read_from_the_file_projected_and_rewritten(tmp_path: Path, key: str) -> None:
    unstated = load_host_config(_write(tmp_path / "unstated", _VALID))
    stated = load_host_config(_write(tmp_path / "stated", f"{key} = 7\n" + _VALID))

    assert getattr(unstated, key) == {"hub_timeout_seconds": 30.0, "shutdown_drain_seconds": 60.0}[key]
    assert f"\n{key} =" not in unstated.to_toml()
    assert getattr(stated, key) == 7.0
    assert stated.settings_values()[key] == 7.0
    assert getattr(load_host_config(_write(tmp_path / "again", stated.to_toml())), key) == 7.0
    assert stated.host_view().shutdown_drain_seconds == stated.shutdown_drain_seconds


@pytest.mark.parametrize("key", ["hub_timeout_seconds", "shutdown_drain_seconds"])
@pytest.mark.parametrize("value", ["0", "-1", '"30"', "true", "inf", "nan"])
def test_a_wait_that_is_not_a_positive_number_is_refused_naming_the_key(tmp_path: Path, key: str, value: str) -> None:
    root = _write(tmp_path / "host", f"{key} = {value}\n" + _VALID)

    with pytest.raises(HostConfigError) as refused:
        load_host_config(root)

    assert any(error.startswith(f"{key}: {key} must be a positive") for error in refused.value.errors)


def _two_runners(first_worker: str, second_worker: str, tools: str = "") -> str:
    def runner(name: str, worker: str) -> str:
        return (
            f'\n[[runner]]\nname = "{name}"\nagents = 1\nprojects = [{{ project = "p", workspace = "ws" }}]\n{worker}\n'
        )

    return (
        'host_token = "tok"\n'
        f'{tools}\n[[workspace]]\nid = "ws"\nroot = "/w"\n'
        f"{runner('r-one', first_worker)}{runner('r-two', second_worker)}"
    )


_XPS_WORKER = '[runner.worker]\nenv_passthrough = ["SSH_AUTH_SOCK"]\npath_prepend = ["/opt/shims"]\n'


def test_runners_that_agree_on_the_worker_profile_resolve_it_as_the_host_tool_profile(tmp_path: Path) -> None:
    config = load_host_config(_write(tmp_path / "host", _two_runners(_XPS_WORKER, _XPS_WORKER)))

    assert config.host_view().worker_path_prepend == ("/opt/shims",)
    assert config.host_view().worker_env_passthrough == ("SSH_AUTH_SOCK",)


def test_a_tools_table_decides_the_host_tool_profile_whatever_the_runners_say(tmp_path: Path) -> None:
    tools = '[tools]\npath_prepend = ["/opt/host"]\nenv_passthrough = ["HOST_VAR"]\n'
    other = '[runner.worker]\npath_prepend = ["/opt/other"]\n'
    config = load_host_config(_write(tmp_path / "host", _two_runners(_XPS_WORKER, other, tools)))

    assert config.tool_path_prepend == ("/opt/host",)
    assert config.tool_env_passthrough == ("HOST_VAR",)
    assert config.host_view().worker_path_prepend == ("/opt/host",)
    assert config.host_view().worker_env_passthrough == ("HOST_VAR",)


def test_disagreeing_runners_with_no_tools_table_are_refused_naming_tools(tmp_path: Path) -> None:
    other = '[runner.worker]\npath_prepend = ["/opt/other"]\n'

    assert "[tools]" in _refusal(tmp_path, _two_runners(_XPS_WORKER, other))


def test_stored_runner_profiles_do_not_change_the_file_derived_host_profile(tmp_path: Path) -> None:
    host = load_host_config(_write(tmp_path / "host", _two_runners(_XPS_WORKER, _XPS_WORKER)))

    from tests.support.runner_settings import SnapshotSettingsStore

    class SnapshotSource(SnapshotSettingsStore):
        def __init__(self, path: str) -> None:
            self.path = path

        def snapshot(self, *, transaction: RunnerReadTransaction | None = None) -> SettingsSnapshot:
            return SettingsSnapshot(
                1,
                {
                    "agents": Entry(1),
                    "projects": Entry([{"project": "p", "workspace": "ws"}]),
                    "worker.path_prepend": Entry([self.path]),
                },
            )

    resolved = [
        RunnerSettingsReader(host, entry, SnapshotSource(path)).snapshot()[1]
        for entry, path in zip(host.runners, ("/stored-one", "/stored-two"), strict=True)
    ]
    assert [runner.worker_path_prepend for runner in resolved] == [("/stored-one",), ("/stored-two",)]
    assert host.host_view().worker_path_prepend == ("/opt/shims",)
    assert host.host_view().worker_env_passthrough == ("SSH_AUTH_SOCK",)


def test_a_host_with_no_runner_and_no_tools_table_has_an_empty_tool_profile(tmp_path: Path) -> None:
    config = load_host_config(_write(tmp_path / "host", ""))

    assert config.host_view().worker_path_prepend == ()


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("", (2, 600, None, 1)),
        ("[runner.node_defaults]\nretries_max = 0\nchecks_timeout_seconds = 32\nnudges = 0", (0, 32, None, 0)),
        ("[runner.node_defaults]\ntime_limit_seconds = 45", (2, 600, 45, 1)),
        ("[runner.node_defaults]\nnudges = 3", (2, 600, None, 3)),
    ],
)
def test_node_defaults_round_trip_and_project(
    tmp_path: Path, body: str, expected: tuple[int, int, int | None, int]
) -> None:
    host = load_host_config(_write(tmp_path / "host", _runner('id = "rn_ONE"\n' + body)))
    reloaded = load_host_config(_write(tmp_path / "copy", host.to_toml()))
    values = _built(reloaded, _TOKEN).config.settings_values()
    assert (
        values["node_defaults.retries_max"],
        values["node_defaults.checks_timeout_seconds"],
        values["node_defaults.time_limit_seconds"],
        values["node_defaults.nudges"],
    ) == expected


@pytest.mark.parametrize(
    "assignment",
    [
        "retries_max = -1",
        "retries_max = true",
        "retries_max = 2147483648",
        "checks_timeout_seconds = 0",
        "checks_timeout_seconds = 2.5",
        "checks_timeout_seconds = 2147484",
        "checks_timeout_seconds = 2592000",
        "checks_timeout_seconds = 2147483648",
        "time_limit_seconds = 0",
        "time_limit_seconds = -5",
        "time_limit_seconds = 2.5",
        "time_limit_seconds = true",
        "time_limit_seconds = 2147483648",
        "nudges = -1",
        "nudges = true",
        "nudges = 1.5",
        "nudges = 2147483648",
    ],
)
def test_bad_node_default_halts_runner(tmp_path: Path, assignment: str) -> None:
    host = load_host_config(_write(tmp_path / "host", _runner('id = "rn_ONE"\n[runner.node_defaults]\n' + assignment)))
    (halted,) = projected_holding(host, _TOKEN)
    assert isinstance(halted, HaltedRunner)
    assert any(assignment.split()[0] in error for error in halted.errors)


def _workspace_with(tmp_path: Path, line: str) -> Path:
    runner = '[[runner]]\nname = "r"\nagents = 1\nprojects = [{ project = "p", workspace = "ws" }]\n'
    return _write(tmp_path, f'host_token = "tok"\n[[workspace]]\nid = "ws"\nroot = "/w"\n{line}\n{runner}')


def test_a_workspaces_timeouts_are_read_from_the_file_and_rewritten(tmp_path: Path) -> None:
    unstated = load_host_config(_workspace_with(tmp_path / "unstated", ""))
    stated = load_host_config(
        _workspace_with(tmp_path / "stated", "git_timeout_seconds = 7\nwinter_timeout_seconds = 9")
    )
    (default,), (read,) = unstated.workspaces, stated.workspaces

    assert (default.git_timeout_seconds, default.winter_timeout_seconds) == (None, 120.0)
    assert "_timeout_seconds = " not in workspace_toml(default)
    assert (read.git_timeout_seconds, read.winter_timeout_seconds) == (7.0, 9.0)
    (again,) = load_host_config(_write(tmp_path / "again", stated.to_toml())).workspaces
    assert again == read


@pytest.mark.parametrize("key", ["git_timeout_seconds", "winter_timeout_seconds"])
@pytest.mark.parametrize("value", ["0", "-1", '"30"', "true", "inf", "nan", "1e12"])
def test_a_workspace_timeout_no_child_could_wait_is_refused_naming_the_key(
    tmp_path: Path, key: str, value: str
) -> None:
    root = _workspace_with(tmp_path / "host", f"{key} = {value}")

    with pytest.raises(HostConfigError) as refused:
        load_host_config(root)

    assert any(f"{key} must be " in error for error in refused.value.errors)


def test_the_liveness_cutoffs_default_and_are_projected_and_rewritten_only_when_stated(tmp_path: Path) -> None:
    unstated = load_host_config(_write(tmp_path / "unstated", _VALID))
    stated = load_host_config(
        _write(tmp_path / "stated", _VALID + "\n[workers]\nhung_after_seconds = 120\nno_progress_after_seconds = 30\n")
    )

    values = unstated.settings_values()
    assert (values["workers.hung_after_seconds"], values["workers.no_progress_after_seconds"]) == (3600, 900)
    assert "[workers]" not in unstated.to_toml()
    projected = stated.host_view()
    assert (projected.hung_after_seconds, projected.no_progress_after_seconds) == (120, 30)
    again = load_host_config(_write(tmp_path / "again", stated.to_toml()))
    assert (again.workers.hung_after_seconds, again.workers.no_progress_after_seconds) == (120, 30)


@pytest.mark.parametrize("key", ["hung_after_seconds", "no_progress_after_seconds"])
@pytest.mark.parametrize("value", ["0", "-1", "true", '"100"', "99.5", "inf"])
def test_a_liveness_cutoff_that_is_not_a_positive_integer_is_refused_naming_the_key(
    tmp_path: Path, key: str, value: str
) -> None:
    root = _write(tmp_path / "host", _VALID + f"\n[workers]\n{key} = {value}\n")

    with pytest.raises(HostConfigError) as refused:
        load_host_config(root)

    assert any(f"workers.{key} must be a positive whole number" in error for error in refused.value.errors)


def test_a_hung_cutoff_is_admitted_only_under_the_heartbeat_retention_window(tmp_path: Path) -> None:
    admitted = load_host_config(_write(tmp_path / "under", _VALID + "\n[workers]\nhung_after_seconds = 86399\n"))
    assert admitted.workers.hung_after_seconds == 86399
    widened = load_host_config(
        _write(
            tmp_path / "widened", _VALID + "\n[workers]\nhung_after_seconds = 86400\n[retention]\nheartbeat_days = 2\n"
        )
    )
    assert (widened.workers.hung_after_seconds, widened.retention.heartbeat_days) == (86400, 2)

    with pytest.raises(HostConfigError) as refused:
        load_host_config(_write(tmp_path / "at", _VALID + "\n[workers]\nhung_after_seconds = 86400\n"))

    assert any(
        "retention.heartbeat_days" in error and "workers.hung_after_seconds" in error for error in refused.value.errors
    )


def test_the_retention_windows_default_to_their_former_constants_and_round_trip(tmp_path: Path) -> None:
    defaulted = load_host_config(_write(tmp_path / "default", _VALID))
    assert defaulted.retention.windows() == (7, 1, 1, 1, 1)

    stated = load_host_config(
        _write(
            tmp_path / "stated",
            _VALID
            + "\n[retention]\noutbound_days = 3\nheartbeat_days = 2\nexecution_observation_days = 4\n"
            + "usage_sample_days = 5\ncredential_renewal_days = 6\n",
        )
    )
    projected = stated.host_view()
    assert (
        projected.outbound_retention_days,
        projected.heartbeat_retention_days,
        projected.execution_observation_retention_days,
        projected.usage_sample_retention_days,
        projected.credential_renewal_retention_days,
    ) == (3, 2, 4, 5, 6)
    assert stated.settings_values()["retention.usage_sample_days"] == 5
    assert load_host_config(_write(tmp_path / "again", stated.to_toml())).retention.windows() == (3, 2, 4, 5, 6)


@pytest.mark.parametrize(
    "key",
    ["outbound_days", "heartbeat_days", "execution_observation_days", "usage_sample_days", "credential_renewal_days"],
)
@pytest.mark.parametrize("value", ["0", "-1", "true", '"3"', "1.5"])
def test_a_retention_window_that_is_not_a_positive_integer_is_refused_naming_the_key(
    tmp_path: Path, key: str, value: str
) -> None:
    with pytest.raises(HostConfigError) as refused:
        load_host_config(_write(tmp_path / "host", _VALID + f"\n[retention]\n{key} = {value}\n"))

    assert any(f"retention.{key} must be a positive whole number of days" in error for error in refused.value.errors)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("", (60, 900, 5)),
        ("[runner.overload]\nbackoff_base_seconds = 7\nbackoff_cap_seconds = 7\nattempts = 1", (7, 7, 1)),
    ],
)
def test_the_overload_backoff_round_trips_and_projects(
    tmp_path: Path, body: str, expected: tuple[int, int, int]
) -> None:
    host = load_host_config(_write(tmp_path / "host", _runner('id = "rn_ONE"\n' + body)))
    text = host.to_toml()
    assert ("[runner.overload]" in text) is bool(body)
    values = _built(load_host_config(_write(tmp_path / "copy", text)), _TOKEN).config.settings_values()
    keys = ("overload.backoff_base_seconds", "overload.backoff_cap_seconds", "overload.attempts")
    assert tuple(values[key] for key in keys) == expected


@pytest.mark.parametrize("key", ["backoff_base_seconds", "backoff_cap_seconds", "attempts"])
@pytest.mark.parametrize("value", ["0", "-1", "true", '"9"', "9.5", "2147483648"])
def test_an_overload_setting_outside_the_positive_integers_halts_the_runner(
    tmp_path: Path, key: str, value: str
) -> None:
    body = f'id = "rn_ONE"\n[runner.overload]\n{key} = {value}'
    (halted,) = projected_holding(load_host_config(_write(tmp_path / "host", _runner(body))), _TOKEN)
    assert isinstance(halted, HaltedRunner)
    assert any(f"overload.{key} must be an integer from 1 to" in error for error in halted.errors)


@pytest.mark.parametrize("body", ["backoff_cap_seconds = 59", "backoff_base_seconds = 901"])
def test_an_overload_cap_below_the_base_halts_the_runner_naming_both_keys(tmp_path: Path, body: str) -> None:
    text = _runner('id = "rn_ONE"\n[runner.overload]\n' + body)
    (halted,) = projected_holding(load_host_config(_write(tmp_path / "host", text)), _TOKEN)
    assert isinstance(halted, HaltedRunner)
    assert any(
        "overload.backoff_cap_seconds" in error and "overload.backoff_base_seconds" in error for error in halted.errors
    )


def test_a_host_holding_only_the_legacy_host_file_names_that_file(tmp_path: Path) -> None:
    root = tmp_path / "host"
    root.mkdir()
    legacy = root / "blizzard-host.toml"
    legacy.write_text(_runner('id = "rn_1"'))

    config = HostConfig.load(root, flag_registry=FLAG_REGISTRY, strict=STRICT)

    assert config.config_path == legacy.resolve()
    assert not (root / "winter-host.toml").exists()
    assert config.sole_runner().name == "r-one"

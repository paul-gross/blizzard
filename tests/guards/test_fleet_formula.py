"""Drive the standalone formula proof with recording Homebrew, curl and installer doubles."""

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NotRequired, TypedDict

import pytest

from scripts import fleet_archive, fleet_formula
from scripts.fleet_archive import ROLES, bundle
from scripts.fleet_formula import FormulaError
from tests.support.repo_files import repo_root

_LINUX = "x86_64-unknown-linux-musl"
_MACOS = "aarch64-apple-darwin"
_HUB, _RUNNER = ROLES
_CI = {"CI": "true", "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}

_BREW = """\
import hashlib, io, json, os, shutil, sys, tarfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

root = Path(__file__).parent.parent
verb, args = sys.argv[1], sys.argv[2:]
name = args[-1] if args else ""
role = name.rsplit("/", 1)[-1]
tap = root / "taps" / role
binary = root / "prefix" / "bin" / role
record = {"tool": __file__, "argv": sys.argv[1:], "env": {k: v for k, v in os.environ.items() if k.startswith(("HOMEBREW_", "XDG_"))}}
if verb in ("install", "upgrade"):
    record["formula"] = (tap / "Formula" / (role + ".rb")).read_text()
with (root / "log").open("a") as log:
    log.write(json.dumps(record) + "\\n")
if os.getenv("FAIL") == verb + ":" + role:
    sys.exit(1)
if verb == "tap-new":
    tap.mkdir(parents=True)
elif verb == "--repository":
    print(tap)
elif verb == "--prefix":
    print(root / "prefix")
elif verb in ("install", "upgrade"):
    fields = dict(line.split(None, 1) for line in record["formula"].splitlines() if len(line.split()) == 2)
    data = Path(unquote(urlsplit(fields["url"].strip('"')).path)).read_bytes()
    assert hashlib.sha256(data).hexdigest() == fields["sha256"].strip('"')
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as tar:
        member = next(m for m in tar.getmembers() if m.name.endswith("/" + role))
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_bytes(tar.extractfile(member).read())
    binary.chmod(0o755)
elif verb == "uninstall":
    if os.getenv("KEEP") != role:
        binary.unlink()
    if os.getenv("DANGLE") == role:
        binary.symlink_to(root / "nowhere")
    if os.getenv("EVICT") == role:
        shutil.rmtree(Path(os.environ["XDG_CACHE_HOME"]) / "winter")
elif verb == "untap" and os.getenv("OVERWRITE"):
    shutil.copytree(os.environ["OVERWRITE"], os.environ["STAGED"], dirs_exist_ok=True)
"""

_CURL = """\
import json, os, sys
from pathlib import Path

root = Path(__file__).parent.parent
with (root / "log").open("a") as log:
    log.write(json.dumps({"argv": ["curl", *sys.argv[1:]]}) + "\\n")
if os.getenv("FAIL") == "curl":
    sys.exit(22)
Path(sys.argv[sys.argv.index("-o") + 1]).write_bytes((root / "installer").read_bytes())
"""


class _Call(TypedDict):
    tool: NotRequired[str]
    argv: list[str]
    env: NotRequired[dict[str, str]]
    formula: NotRequired[str]


def _native() -> str:
    arch = platform.machine().replace("arm64", "aarch64")
    return arch + ("-apple-darwin" if sys.platform == "darwin" else "-unknown-linux-musl")


def _stub(role: str) -> bytes:
    return (
        "#!/bin/sh\n"
        f'[ "$FAIL" = "$1:{role}" ] && exit 1\n'
        f'[ "$1" = --version ] && echo "{role} ${{REPORTS:-1.2.3}}"\n'
        f'[ "$1" = --help ] && echo "${{USAGE:-Usage}}: {role} [OPTIONS]"\n'
        "exit 0\n"
    ).encode()


@pytest.fixture
def doubles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "doubles"
    tools = root / "bin"
    tools.mkdir(parents=True)
    for name, script in (("brew", _BREW), ("curl", _CURL)):
        (tools / name).write_text(f"#!{sys.executable}\n{script}")
        (tools / name).chmod(0o755)
    installer = f'echo \'{{"argv": ["installer"]}}\' >> "{root}/log"\n[ "$NONINTERACTIVE" = 1 ]\n'.encode()
    (root / "installer").write_bytes(installer)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    (root / "linuxbrew").mkdir()
    shutil.copy(tools / "brew", root / "linuxbrew/brew")
    monkeypatch.setattr(fleet_formula, "LINUX_BREW", root / "linuxbrew/brew")
    for name in ("FAIL", "KEEP", "DANGLE", "EVICT", "REPORTS", "USAGE", "OVERWRITE", "STAGED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(fleet_formula, "INSTALLER_SHA256", hashlib.sha256(installer).hexdigest())
    for name, value in _CI.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("HOMEBREW_NO_INSTALL_FROM_API", "1")
    return root


@pytest.fixture
def pack(tmp_path: Path) -> Callable[[str], Path]:
    def packed(target: str) -> Path:
        work, out = tmp_path / f"work-{target}", tmp_path / f"out-{target}"
        (work / "bin").mkdir(parents=True)
        out.mkdir()
        for role in ROLES:
            (work / "bin" / role).write_bytes(_stub(role))
            (work / "bin" / role).chmod(0o755)
        (work / "THIRD-PARTY-NOTICES.md").write_bytes(b"third-party text\n")
        (tmp_path / "LICENSE").write_bytes(b"license text\n")
        fleet_archive.pack(target, work, out, tmp_path / "LICENSE")
        return out

    return packed


def _calls(doubles: Path) -> list[_Call]:
    log = doubles / "log"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _prove(out: Path, target: str = _LINUX) -> None:
    fleet_formula.prove("acme/fleet", "1.2.3", target, out)


@pytest.mark.parametrize(
    "name,value",
    [("CI", None), ("CI", "false"), ("GITHUB_ACTIONS", None), ("RUNNER_ENVIRONMENT", "self-hosted")],
)
def test_the_command_refuses_outside_ephemeral_ci_before_touching_homebrew(
    doubles: Path, pack: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch, name: str, value: str | None
) -> None:
    out = pack(_native())
    if value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, value)
    result = _command("acme/fleet", "1.2.3", _native(), out)
    assert result.returncode == 1
    assert result.stderr.startswith(f"formula {_native()} {_HUB}/{_RUNNER}: refused: ")
    assert _calls(doubles) == []


def _command(repository: str, version: str, target: str, out: Path) -> subprocess.CompletedProcess[str]:
    script = str(repo_root() / "scripts/fleet_release.py")
    return subprocess.run(
        [sys.executable, script, "formula", repository, version, target, str(out)],
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize(
    "repository,version,target,reason",
    [
        ("acme/fleet", "1.2.3", "sparc-unknown-linux-musl", "target: expected native target"),
        ("acme/fleet", "v1.2.3", None, "invalid Fleet version"),
        ("acme", "1.2.3", None, "invalid repository"),
        ('acme/fleet"', "1.2.3", None, "invalid repository"),
    ],
)
def test_the_command_rejects_bad_arguments_before_touching_homebrew(
    doubles: Path, pack: Callable[[str], Path], repository: str, version: str, target: str | None, reason: str
) -> None:
    out = pack(_native())
    target = target or _native()
    result = _command(repository, version, target, out)
    assert result.returncode == 1 and result.stderr.startswith(f"formula {target} ")
    assert reason in result.stderr
    assert _calls(doubles) == []


def test_a_damaged_bundle_never_reaches_homebrew(doubles: Path, pack: Callable[[str], Path]) -> None:
    out = pack(_LINUX)
    (out / f"{_HUB}-{_LINUX}.tar.xz.sha256").write_text("0" * 64 + f"  {_HUB}-{_LINUX}.tar.xz\n")
    with pytest.raises(fleet_archive.ArchiveError, match="stale checksum"):
        _prove(out)
    assert _calls(doubles) == []


def test_each_role_gets_its_own_complete_lifecycle_from_staged_archives(
    doubles: Path, pack: Callable[[str], Path]
) -> None:
    out = pack(_LINUX)
    staged = {path.name: path.read_bytes() for path in out.iterdir()}
    _prove(out)

    assert {path.name: path.read_bytes() for path in out.iterdir()} == staged
    assert set(staged) == bundle(_LINUX)
    calls = _calls(doubles)
    assert [call["argv"][0] for call in calls[:2]] == ["curl", "installer"]
    brews = calls[2:]
    assert {call.get("tool") for call in brews} == {str(doubles / "linuxbrew/brew")}
    expected: list[list[str]] = []
    for role in ROLES:
        tap = f"fleet-formula-proof/{role}"
        expected += [
            ["tap-new", "--no-git", tap],
            ["--repository", tap],
            ["--prefix"],
            ["install", f"{tap}/{role}"],
            ["upgrade", f"{tap}/{role}"],
            ["uninstall", "--force", f"{tap}/{role}"],
            ["untap", tap],
        ]
    assert [call["argv"] for call in brews] == expected
    for call in brews:
        env = call.get("env", {})
        assert env["HOMEBREW_NO_AUTO_UPDATE"] == env["HOMEBREW_NO_ANALYTICS"] == "1"
        assert "HOMEBREW_NO_INSTALL_FROM_API" not in env
        assert Path(env["HOMEBREW_CACHE"]).parent == Path(env["XDG_CACHE_HOME"]).parent
        assert not Path(env["XDG_CACHE_HOME"]).exists()
    upgrades = [call.get("formula", "") for call in brews if call["argv"][0] == "upgrade"]
    for role, formula in zip(ROLES, upgrades, strict=True):
        archive = out / f"{role}-{_LINUX}.tar.xz"
        digest = staged[archive.name + ".sha256"].decode().split()[0]
        assert formula == fleet_formula.render(role, "1.2.3", archive.as_uri(), digest)
    installs = [call.get("formula", "") for call in brews if call["argv"][0] == "install"]
    assert all('version "0.0.1"' in formula and "https://" not in formula for formula in installs)


def test_a_file_added_to_the_release_directory_during_the_proof_fails_it(
    doubles: Path, pack: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out, added = pack(_LINUX), tmp_path / "added"
    added.mkdir()
    (added / "winter-hub.rb").write_text("stray formula")
    monkeypatch.setenv("OVERWRITE", str(added))
    monkeypatch.setenv("STAGED", str(out))
    with pytest.raises(fleet_archive.ArchiveError, match="expected exactly"):
        _prove(out)


def test_a_consistently_repacked_archive_fails_the_proof(
    doubles: Path, pack: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The replacement passes the bundle check on its own, so only the starting checksum tells them apart."""
    out, repacked = pack(_LINUX), tmp_path / "repacked"
    repacked.mkdir()
    name = fleet_archive.archive_name(_HUB, _LINUX)
    data = fleet_archive.encode(fleet_archive.layout(_HUB, _LINUX, b"other", b"license", b"notices"))
    (repacked / name).write_bytes(data)
    (repacked / f"{name}.sha256").write_bytes(fleet_archive.checksum_line(name, data))
    monkeypatch.setenv("OVERWRITE", str(repacked))
    monkeypatch.setenv("STAGED", str(out))
    with pytest.raises(FormulaError, match=r"^digest: ") as failure:
        _prove(out)
    assert failure.value.subject == name


def test_macos_uses_the_preinstalled_brew(doubles: Path, pack: Callable[[str], Path]) -> None:
    _prove(pack(_MACOS), _MACOS)
    assert {call.get("tool") for call in _calls(doubles)} == {str(doubles / "bin/brew")}


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize(
    "variable,value,step",
    [
        ("FAIL", "tap-new:{role}", "tap"),
        ("FAIL", "install:{role}", "fixture"),
        ("FAIL", "upgrade:{role}", "upgrade"),
        ("FAIL", "--help:{role}", "help"),
        ("FAIL", "uninstall:{role}", "uninstall"),
        ("FAIL", "untap:{role}", "untap"),
        ("KEEP", "{role}", "uninstall"),
        ("DANGLE", "{role}", "uninstall"),
        ("EVICT", "{role}", "marker"),
    ],
)
def test_a_failed_lifecycle_step_names_the_step_and_role(
    doubles: Path,
    pack: Callable[[str], Path],
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    variable: str,
    value: str,
    step: str,
) -> None:
    monkeypatch.setenv(variable, value.format(role=role))
    with pytest.raises(FormulaError, match=f"^{step}: ") as failure:
        _prove(pack(_LINUX))
    assert failure.value.subject == role


@pytest.mark.parametrize("variable,step", [("REPORTS", "upgrade"), ("USAGE", "help")])
def test_wrong_output_from_the_installed_client_fails_the_proof(
    doubles: Path, pack: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch, variable: str, step: str
) -> None:
    monkeypatch.setenv(variable, "9.9.9")
    with pytest.raises(FormulaError, match=f"^{step}: ") as failure:
        _prove(pack(_LINUX))
    assert failure.value.subject == _HUB


def test_an_installer_off_its_pin_never_runs(
    doubles: Path, pack: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fleet_formula, "INSTALLER_SHA256", "0" * 64)
    with pytest.raises(FormulaError, match=r"^setup: .*pinned digest"):
        _prove(pack(_LINUX))
    [curl] = _calls(doubles)
    argv = curl["argv"]
    assert argv[argv.index("--connect-timeout") + 1] == "10"
    assert argv[argv.index("--max-time") + 1] == "120"
    assert argv[-1] == fleet_formula.INSTALLER_URL


def test_a_failed_installer_download_stops_setup(
    doubles: Path, pack: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAIL", "curl")
    with pytest.raises(FormulaError, match=r"^setup: "):
        _prove(pack(_LINUX))
    assert len(_calls(doubles)) == 1


@pytest.mark.parametrize(
    "found,replacement,reason",
    [
        ("releases/download/v1.2.3", "releases/download/v1.2.4", "url"),
        ('sha256 "a', 'sha256 "b', "digest"),
        ("  def install", '  url "https://example.test/extra"\n  def install', "url"),
        ("  def install", '  mirror "https://example.test/a.tar.xz"\n  def install', "url"),
        ("  def install", f'  sha256 "{"a" * 64}"\n  def install', "digest"),
    ],
)
def test_an_altered_url_or_digest_is_never_rewritten(found: str, replacement: str, reason: str) -> None:
    url = "https://github.com/acme/fleet/releases/download/v1.2.3/a.tar.xz"
    text = fleet_formula.render(_HUB, "1.2.3", url, "a" * 64)
    assert found in text
    with pytest.raises(FormulaError, match=f"^{reason}: "):
        fleet_formula.rewrite(_HUB, text.replace(found, replacement), url, "file:///out/a.tar.xz", "a" * 64)

"""Exercise the packaging command with a tagged source fixture and native tool doubles."""

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support.repo_files import repo_root

_PROMPT = "src/winter_fleet/runner/harness/prompts/samples/winter/workspace-prompt.md"
_WORKSPACE_PROMPT = "src/winter_fleet/runner/harness/prompts/samples/winter-workspace/workspace-prompt.md"
_CARGO = """\
import json, os, sys, tomllib
from pathlib import Path

command, *args = sys.argv[1:]
version = tomllib.loads(Path("Cargo.toml").read_text())["workspace"]["package"]["version"]
roles = ["winter-hub", "winter-runner"]
lock = Path("Cargo.lock")
if command == "fetch":
    assert "--locked" in args and version == "0.1.0"
    Path("fetched").touch()
elif command == "update":
    assert "--offline" in args and Path("fetched").exists()
    lock.write_text(lock.read_text().replace("0.1.0", version))
elif command == "metadata":
    assert {"--locked", "--offline"} <= set(args)
    print(json.dumps({"packages": [{"name": name, "version": version} for name in roles]}))
elif command == "build":
    assert {"--release", "--frozen", *roles} <= set(args)
    assert Path("projects/runner-cli/build.rs").read_text() == "tagged generator"
    assert Path("openapi/api.json").read_text() == "tagged schema"
    assert Path("PROMPT_FILE").read_text() == "tagged prompt"
    assert Path("PROMPT_WORKSPACE_FILE").read_text() == "tagged workspace prompt"
    target = args[args.index("--target") + 1]
    if target.endswith("-musl"):
        key = target.replace("-", "_")
        assert os.environ["CC_" + key] == os.environ["CARGO_TARGET_" + key.upper() + "_LINKER"] == "musl-gcc"
    else:
        assert os.environ["MACOSX_DEPLOYMENT_TARGET"] == "15.0"
    out = Path(os.environ["CARGO_TARGET_DIR"]) / target / "release"
    out.mkdir(parents=True)
    for role in roles:
        if role == os.getenv("STALE_ROLE"):
            version = "0.1.0"
        (out / role).write_text("#!/bin/sh\\necho " + role + " " + version + "\\n")
        (out / role).chmod(0o755)
    (out / "unrelated").touch()
else:
    sys.exit(2)
""".replace("PROMPT_FILE", _PROMPT).replace("PROMPT_WORKSPACE_FILE", _WORKSPACE_PROMPT)

_ABOUT = """\
import os, sys
from pathlib import Path
if sys.argv[1] == "--version":
    print(os.getenv("ABOUT_VERSION", "cargo-about 0.9.3"))
else:
    assert {"generate", "--workspace", "--frozen", "--fail"} <= set(sys.argv)
    assert Path(sys.argv[sys.argv.index("--config")+1]).is_file()
    assert Path(sys.argv[-1]).is_file()
    if os.getenv("UNRESOLVED"):
        sys.exit("unresolved license")
    print("third-party text")
"""


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "checkout"
    tools = tmp_path / "tools"
    tools.mkdir()
    for name, script in (("cargo", _CARGO), ("cargo-about", _ABOUT), ("codesign", "pass")):
        tool = tools / name
        tool.write_text(f"#!{sys.executable}\n{script}")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    shutil.copytree(repo_root() / "packaging/fleet", root / "packaging/fleet")
    for name, text in {
        "Cargo.toml": '[workspace.package]\nversion = "0.1.0"\n',
        "Cargo.lock": '[[package]]\nname = "winter-hub"\nversion = "0.1.0"\n',
        "rust-toolchain.toml": "[toolchain]",
        "projects/runner-cli/build.rs": "tagged generator",
        "openapi/api.json": "tagged schema",
        _PROMPT: "tagged prompt",
        _WORKSPACE_PROMPT: "tagged workspace prompt",
    }.items():
        path = root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text)
    return root


def _build(root: Path, version: str, work: Path) -> subprocess.CompletedProcess[str]:
    arch = platform.machine().replace("arm64", "aarch64")
    target = arch + ("-apple-darwin" if sys.platform == "darwin" else "-unknown-linux-musl")
    return subprocess.run(
        [sys.executable, str(repo_root() / "scripts/fleet_release.py"), "build", version, target, str(work)],
        cwd=root,
        capture_output=True,
        text=True,
    )


def _snapshot(root: Path) -> dict[Path, bytes]:
    return {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def test_candidate_then_stable_use_the_same_untouched_source(checkout: Path) -> None:
    original = _snapshot(checkout)
    for version in ("0.6.0-rc.2", "0.6.0"):
        work = checkout.parent / version
        result = _build(checkout, version, work)
        assert result.returncode == 0, result.stderr
        assert _snapshot(work) == {
            Path("bin/winter-hub"): f"#!/bin/sh\necho winter-hub {version}\n".encode(),
            Path("bin/winter-runner"): f"#!/bin/sh\necho winter-runner {version}\n".encode(),
            Path("THIRD-PARTY-NOTICES.md"): b"third-party text\n",
        }
        assert _snapshot(checkout) == original


@pytest.mark.parametrize("version", ["v1.2.3", "01.0.0", "1.2", "1.2.3rc1", "1.2.3-rc.0", "1.2.3-rc.01", "1.2.3\n"])
def test_invalid_version_never_starts_a_build(checkout: Path, version: str) -> None:
    work = checkout.parent / "work"
    result = _build(checkout, version, work)
    assert result.returncode == 1 and "invalid Fleet version" in result.stderr
    assert not work.exists()


def test_rejects_work_in_checkout(checkout: Path) -> None:
    result = _build(checkout, "1.2.3", checkout / "work")
    assert result.returncode == 1 and "outside the checkout" in result.stderr


@pytest.mark.parametrize("failure", ["cargo", "unresolved license", "expected cargo-about", "expected version"])
def test_tool_failures_leave_no_artifacts(checkout: Path, monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    if failure == "cargo":
        (checkout.parent / "tools/cargo").write_text("#!/bin/sh\nexit 42\n")
    elif failure == "expected cargo-about":
        monkeypatch.setenv("ABOUT_VERSION", "cargo-about 0.9.2")
    elif failure == "expected version":
        monkeypatch.setenv("STALE_ROLE", "winter-runner")
    else:
        monkeypatch.setenv("UNRESOLVED", "1")
    work = checkout.parent / "work"
    result = _build(checkout, "1.2.3", work)
    assert result.returncode == 1 and failure in result.stderr
    assert not list(work.iterdir())


@pytest.mark.parametrize("stage", ["preflight", "install"])
def test_clean_install_stages_validate_pins_before_their_arguments(tmp_path: Path, stage: str) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    pins = tmp_path / "launcher.toml"
    out = tmp_path / "out"

    def run(repository: str, version: str, target: str, directory: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(repo_root() / "scripts/fleet_release.py"), stage, repository, version, target,
             str(directory), str(pins)],
            cwd=checkout,
            capture_output=True,
            text=True,
        )  # fmt: skip

    arch = platform.machine().replace("arm64", "aarch64")
    native = arch + ("-apple-darwin" if sys.platform == "darwin" else "-unknown-linux-musl")
    missing = run("someone/else", "v1", native, checkout)
    assert missing.returncode == 1 and missing.stderr.startswith(f"{stage} {native} launcher.toml: unreadable pins")
    shutil.copyfile(repo_root() / "fleet-cli-release.toml", pins)
    for arguments, reason in (
        (("someone/else", "1.2.3", native, out), "expected repository"),
        (("paul-gross/blizzard", "v1.2.3", native, out), "invalid Fleet version"),
        (("paul-gross/blizzard", "1.2.3", "riscv64-unknown-linux-musl", out), "expected native target"),
        (("paul-gross/blizzard", "1.2.3", native, checkout), "outside the checkout"),
    ):
        refused = run(*arguments)
        assert refused.returncode == 1 and reason in refused.stderr, refused.stderr
    assert (
        subprocess.run(
            [sys.executable, str(repo_root() / "scripts/fleet_release.py"), stage], cwd=checkout, capture_output=True
        ).returncode
        == 2
    )

"""Prove a standalone Homebrew formula per Fleet role against the staged archives, on ephemeral CI only."""

import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

if __package__:
    from scripts import fleet_archive
else:
    import fleet_archive

FIXTURE_VERSION = "0.0.1"
INSTALLER_COMMIT = "d8ffea0653ca1f246393a66aeea69383e61ebdeb"
INSTALLER_URL = f"https://raw.githubusercontent.com/Homebrew/install/{INSTALLER_COMMIT}/install.sh"
INSTALLER_SHA256 = "1a3e980f037257256f665a6dd3a67091d6f760e62459ea73c1bbd2e454c6530b"
LINUX_BREW = Path("/home/linuxbrew/.linuxbrew/bin/brew")
BASH = "/bin/bash"
TAP_OWNER = "fleet-formula-proof"
_EPHEMERAL_CI = {"CI": "true", "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}


class FormulaError(Exception):
    """A formula proof failure naming the step and its subject: one role, both roles, or a staged archive."""

    def __init__(self, subject: str, step: str, reason: str) -> None:
        super().__init__(f"{step}: {reason}")
        self.subject = subject


def render(role: str, version: str, url: str, digest: str) -> str:
    name = "".join(part.title() for part in role.split("-"))
    return (
        f"class {name} < Formula\n"
        f'  version "{version}"\n'
        f'  url "{url}"\n'
        f'  sha256 "{digest}"\n'
        "\n"
        "  def install\n"
        f'    bin.install "{role}"\n'
        "  end\n"
        "end\n"
    )


def validate(role: str, text: str, url: str, digest: str) -> None:
    """Refuse a formula whose one download is not `url` with `digest`."""
    for stanza, reason, want in (("url", "url", url), ("sha256", "digest", digest)):
        lines = [line.strip() for line in text.splitlines() if line.split()[:1] == [stanza]]
        if lines != [f'{stanza} "{want}"']:
            raise FormulaError(role, reason, f"expected exactly one {stanza} {want!r}, found {lines}")


def rewrite(role: str, text: str, url: str, local: str, digest: str) -> str:
    """Point a validated formula at the staged archive, changing nothing but its URL."""
    validate(role, text, url, digest)
    rewritten = text.replace(f'"{url}"', f'"{local}"')
    validate(role, rewritten, local, digest)
    if "https://" in rewritten:
        raise FormulaError(role, "url", "a remote URL remains after the rewrite")
    return rewritten


def _require_ephemeral_ci() -> None:
    wrong = [f"{name}={value}" for name, value in _EPHEMERAL_CI.items() if os.environ.get(name) != value]
    if wrong:
        raise FormulaError(
            fleet_archive.BOTH_ROLES, "refused", f"runs only on an ephemeral CI runner; requires {', '.join(wrong)}"
        )


def _run(subject: str, step: str, argv: list[str], env: dict[str, str], cwd: Path, *, capture: bool = False) -> bytes:
    """Run one step's command, returning its stdout when `capture` and leaving it on the log otherwise."""
    try:
        done = subprocess.run(argv, env=env, cwd=cwd, stdout=subprocess.PIPE if capture else None, check=True)
    except (OSError, subprocess.CalledProcessError) as error:
        raise FormulaError(subject, step, str(error)) from error
    return done.stdout or b""


def _find(tool: str) -> str:
    found = shutil.which(tool)
    if found is None:
        raise FormulaError(fleet_archive.BOTH_ROLES, "setup", f"{tool} is not on PATH")
    return os.path.abspath(found)


def _homebrew(target: str, env: dict[str, str], scratch: Path) -> str:
    """The absolute path of `brew`, installed first from the pinned installer on Linux."""
    if not target.endswith("-musl"):
        return _find("brew")
    installer = scratch / "install.sh"
    bounds = ["--connect-timeout", "10", "--max-time", "120"]
    _run(
        fleet_archive.BOTH_ROLES,
        "setup",
        [_find("curl"), "-fsSL", *bounds, "-o", str(installer), INSTALLER_URL],
        env,
        scratch,
    )
    if not installer.is_file() or hashlib.sha256(installer.read_bytes()).hexdigest() != INSTALLER_SHA256:
        raise FormulaError(fleet_archive.BOTH_ROLES, "setup", "the Homebrew installer does not match its pinned digest")
    unattended = {name: value for name, value in env.items() if name != "INTERACTIVE"}
    unattended["NONINTERACTIVE"] = "1"
    _run(fleet_archive.BOTH_ROLES, "setup", [BASH, str(installer)], unattended, scratch)
    return str(LINUX_BREW)


def _fixture(role: str, target: str, scratch: Path) -> str:
    """Pack an older stand-in for `role` in the real archive layout and return its formula."""
    stub = f'#!/bin/sh\necho "{role} {FIXTURE_VERSION}"\n'.encode()
    data = fleet_archive.encode(fleet_archive.layout(role, target, stub, b"fixture license\n", b"fixture notices\n"))
    archive = scratch / fleet_archive.archive_name(role, target)
    archive.write_bytes(data)
    return render(role, FIXTURE_VERSION, archive.as_uri(), hashlib.sha256(data).hexdigest())


def _exercise(role: str, version: str, brew: str, older: str, newer: str, env: dict[str, str], scratch: Path) -> None:
    """One role's isolated tap, install, upgrade, invocation and uninstall."""
    tap = f"{TAP_OWNER}/{role}"
    name = f"{tap}/{role}"

    def brewed(step: str, *arguments: str, capture: bool = False) -> bytes:
        return _run(role, step, [brew, *arguments], env, scratch, capture=capture)

    def installed(step: str, argument: str) -> bytes:
        return _run(role, step, [str(executable), argument], env, scratch, capture=True)

    def expect_version(step: str, expected: str) -> None:
        reported = installed(step, "--version")
        if reported != f"{role} {expected}\n".encode():
            raise FormulaError(role, step, f"expected version {expected}, got {reported!r}")

    brewed("tap", "tap-new", "--no-git", tap)
    repository = Path(os.fsdecode(brewed("tap", "--repository", tap, capture=True)).strip())
    executable = Path(os.fsdecode(brewed("tap", "--prefix", capture=True)).strip()) / "bin" / role
    placed = repository / "Formula" / f"{role}.rb"

    def place(step: str, text: str) -> None:
        try:
            placed.parent.mkdir(parents=True, exist_ok=True)
            placed.write_text(text)
        except OSError as error:
            raise FormulaError(role, step, str(error)) from error

    place("fixture", older)
    brewed("fixture", "install", name)
    expect_version("fixture", FIXTURE_VERSION)
    place("upgrade", newer)
    brewed("upgrade", "upgrade", name)
    expect_version("upgrade", version)
    usage = installed("help", "--help")
    if not any(line.startswith(f"Usage: {role} ".encode()) for line in usage.splitlines()):
        raise FormulaError(role, "help", f"no usage line for {role}")
    marker = Path(env["XDG_CACHE_HOME"]) / "winter" / "versions" / f"{role}-marker"
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(version)
    except OSError as error:
        raise FormulaError(role, "marker", str(error)) from error
    brewed("uninstall", "uninstall", "--force", name)
    if os.path.lexists(executable):
        raise FormulaError(role, "uninstall", f"{executable} remains")
    if not marker.is_file():
        raise FormulaError(role, "marker", "uninstall removed the launcher cache marker")
    brewed("untap", "untap", tap)


def prove(repository: str, version: str, target: str, out: Path) -> None:
    """Exercise each role's formula against the checked bundle in `out`, leaving `out` as it was.

    Nothing touches Homebrew before the bundle and the environment are accepted.
    """
    fleet_archive.check(target, out)
    _require_ephemeral_ci()
    names = [fleet_archive.archive_name(role, target) for role in fleet_archive.ROLES]
    sidecars = {name: (out / (name + ".sha256")).read_bytes() for name in names}
    with tempfile.TemporaryDirectory() as temporary:
        scratch = Path(temporary).resolve()
        formulas: dict[str, tuple[str, str]] = {}
        for role, name in zip(fleet_archive.ROLES, names, strict=True):
            digest = sidecars[name].decode().partition("  ")[0]
            url = f"https://github.com/{repository}/releases/download/v{version}/{name}"
            staged = rewrite(role, render(role, version, url, digest), url, (out / name).as_uri(), digest)
            formulas[role] = (_fixture(role, target, scratch), staged)
        env = dict(
            os.environ,
            HOMEBREW_NO_AUTO_UPDATE="1",
            HOMEBREW_NO_ANALYTICS="1",
            HOMEBREW_CACHE=str(scratch / "homebrew-cache"),
            XDG_CACHE_HOME=str(scratch / "xdg-cache"),
        )
        # Setting it makes brew clone homebrew/core.
        env.pop("HOMEBREW_NO_INSTALL_FROM_API", None)
        brew = _homebrew(target, env, scratch)
        for role, (older, newer) in formulas.items():
            _exercise(role, version, brew, older, newer, env, scratch)
    fleet_archive.check(target, out)
    for name, line in sidecars.items():
        if (out / (name + ".sha256")).read_bytes() != line:
            raise FormulaError(name, "digest", "the staged checksum changed during the proof")

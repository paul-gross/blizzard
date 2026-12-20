"""``winter-fleet runner opencode compatibility``: admitted-version compatibility diagnostics, for either OpenCode major
version."""

from __future__ import annotations

import os
import shutil
import tempfile
from functools import partial
from pathlib import Path

import click

from winter_fleet.foundation.clock import IMonotonicClock
from winter_fleet.runner.cli.local_command import LocalCommand, launcher, loopback, service
from winter_fleet.runner.harness.admission import version_admitted
from winter_fleet.runner.harness.compatibility import CompatibilityContractError
from winter_fleet.runner.harness.opencode.compatibility.attach import LoopbackAttachProxyFactory
from winter_fleet.runner.harness.opencode.compatibility.compaction import SubprocessOpenCodeCompactor
from winter_fleet.runner.harness.opencode.compatibility.diagnostic import run_opencode_compatibility
from winter_fleet.runner.harness.opencode.compatibility.evidence import OpenCodeEvidence, OpenCodeEvidenceError
from winter_fleet.runner.harness.opencode.compatibility.loopback import ILoopbackTransport
from winter_fleet.runner.harness.opencode.compatibility.probe import (
    ADMITTED_OPENCODE_RANGE,
    ADMITTED_OPENCODE_RANGE_DISPLAY,
    DEFAULT_COMMAND_TIMEOUT_SECONDS,
    OpenCodeCompatibilityProbe,
    OpenCodeProbeError,
)
from winter_fleet.runner.harness.opencode.compatibility.process import SubprocessOpenCodeProcess, stop_started_process
from winter_fleet.runner.harness.opencode.compatibility.scratch_git import SubprocessOpenCodeScratchGit
from winter_fleet.runner.harness.opencode.paths import resolve_opencode_auth_path
from winter_fleet.runner.harness.opencode.version import normalize_opencode_version
from winter_fleet.runner.harness.opencode_v2.client import ModelReference
from winter_fleet.runner.harness.opencode_v2.compatibility.corpus import (
    CorpusError,
    ProofEvidence,
    Sanitizer,
    validate_evidence_directory,
)
from winter_fleet.runner.harness.opencode_v2.compatibility.proof import OpenCodeTwoProof
from winter_fleet.runner.harness.opencode_v2.compatibility.rows import classify_row
from winter_fleet.runner.harness.opencode_v2.compatibility.store_migration import StoreMigrationProbe
from winter_fleet.runner.harness.opencode_v2.compatibility.subprocess_host import SubprocessProofHost
from winter_fleet.runner.harness.opencode_v2.driver import DriverCore, ServiceIdentityError, ServiceNotRegisteredError
from winter_fleet.runner.harness.opencode_v2.registration import (
    RegistrationError,
    ServiceRegistration,
    read_registration,
    registration_path,
)
from winter_fleet.runner.harness.opencode_v2.transport import IServiceTransport
from winter_fleet.runner.harness.opencode_v2.version import (
    ADMITTED_OPENCODE_V2_RANGE,
    ADMITTED_OPENCODE_V2_RANGE_TEXT,
    normalize_opencode_v2_version,
)
from winter_fleet.runner.process.child_env import AllowlistedEnv, ChildEnv
from winter_fleet.runner.process.child_processes import IChildProcesses


@click.command(
    "compatibility",
    cls=LocalCommand,
    areas=[launcher(), service(), loopback()],
    collaborators={
        "children": IChildProcesses,
        "service_transport": IServiceTransport,
        "loopback_transport": ILoopbackTransport,
        "monotonic_clock": IMonotonicClock,
    },
)
@click.option(
    "--binary",
    "binary",
    required=True,
    type=click.Path(exists=True, dir_okay=False, resolve_path=True, path_type=Path),
    help="Explicit OpenCode executable to probe.",
)
@click.option("--model", "model", required=True, help="Explicit provider/model reference.")
@click.option("--variant", "variant", required=True, help="Explicit OpenCode model variant.")
@click.option(
    "--evidence-dir",
    "evidence_directory",
    required=True,
    type=click.Path(file_okay=False, path_type=Path),
    help="Directory for sanitized proof evidence.",
)
@click.option(
    "--live-provider",
    "--allow-live-provider",
    "live_provider",
    is_flag=True,
    required=True,
    help="Required explicit opt-in to provider-reaching probes.",
)
@click.option(
    "--opencode1-binary",
    "opencode1_binary",
    type=click.Path(exists=True, dir_okay=False, resolve_path=True, path_type=Path),
    help="OpenCode 2 only: an OpenCode 1 executable that seeds the disposable store the migration row opens.",
)
@click.option(
    "--opencode1-model",
    "opencode1_model",
    help="OpenCode 2 only: the provider/model OpenCode 1 seeds that store with.",
)
def opencode_compatibility(
    binary: Path,
    model: str,
    variant: str,
    evidence_directory: Path,
    live_provider: bool,
    opencode1_binary: Path | None,
    opencode1_model: str | None,
    children: IChildProcesses,
    service_transport: IServiceTransport,
    loopback_transport: ILoopbackTransport,
    monotonic_clock: IMonotonicClock,
) -> None:
    """Prove an admitted OpenCode version in a disposable git repository and retain sanitized evidence.

    The binary's major version selects the proof: OpenCode 1 runs in an isolated scratch home, OpenCode 2 on the
    operator's own managed service."""
    provider, _, model_id = model.partition("/")
    if not provider or not model_id:
        raise click.BadParameter("expected provider/model", param_hint="--model")
    tool_env = AllowlistedEnv.of(_OPENCODE_DIRECTORY_VARIABLES).tool()
    raw = _isolated_version(children, binary)
    v1_version, v2_version = normalize_opencode_version(raw), normalize_opencode_v2_version(raw)
    if v2_version is not None and version_admitted(v2_version, ADMITTED_OPENCODE_V2_RANGE):
        _opencode_two_compatibility(
            children,
            service_transport,
            monotonic_clock,
            tool_env,
            binary,
            ModelReference(provider, model_id, variant),
            evidence_directory,
            opencode1_binary,
            opencode1_model,
        )
        return
    if v1_version is None or not version_admitted(v1_version, ADMITTED_OPENCODE_RANGE):
        observed = v1_version or v2_version or raw.strip() or "no version"
        click.echo(f"OpenCode version: {observed}")
        click.echo(
            f"compatibility: blocking — outside every admitted range "
            f"(OpenCode 1 {ADMITTED_OPENCODE_RANGE_DISPLAY}, OpenCode 2 {ADMITTED_OPENCODE_V2_RANGE_TEXT}); "
            "nothing was probed"
        )
        raise click.exceptions.Exit(1)
    try:
        process = SubprocessOpenCodeProcess(children)
        transport = loopback_transport
        probe = OpenCodeCompatibilityProbe(
            binary=str(binary),
            model=model,
            variant=variant,
            # No operator passthrough: the scratch repository needs nothing beyond the base allowlist.
            scratch_git=SubprocessOpenCodeScratchGit(children, AllowlistedEnv.of(()).tool()),
            process=process,
            compactor=SubprocessOpenCodeCompactor(
                process,
                stop_started_process,
                transport,
                timeout_seconds=DEFAULT_COMMAND_TIMEOUT_SECONDS,
            ),
            transport=transport,
            attach_proxy_factory=LoopbackAttachProxyFactory(transport),
            # This short-lived command is its own composition root and runs as the operator.
            auth_source=resolve_opencode_auth_path(os.environ),
            allow_live_provider=live_provider,
        )
        report = run_opencode_compatibility(
            probe,
            OpenCodeEvidence(evidence_directory, secrets=probe.secret_values),
        )
    except (CompatibilityContractError, OpenCodeEvidenceError, OpenCodeProbeError) as exc:
        raise click.ClickException(str(exc)) from exc

    click.echo(f"OpenCode version: {report.observed_version}")
    for result in report.results:
        click.echo(f"{result.probe.value}: {result.classification.value} ({result.state.value}) — {result.summary}")
    click.echo(f"compatibility: {report.classification.value}")
    if not report.admissible:
        raise click.exceptions.Exit(1)


#: The directories OpenCode resolves its config, store, and service registration from; the operator's, passed through.
_OPENCODE_DIRECTORY_VARIABLES = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME")


def _opencode_two_compatibility(
    children: IChildProcesses,
    service: IServiceTransport,
    monotonic_clock: IMonotonicClock,
    tool_env: ChildEnv,
    binary: Path,
    model: ModelReference,
    evidence_directory: Path,
    opencode1_binary: Path | None,
    opencode1_model: str | None,
) -> None:
    passwords: set[str] = set()
    source = partial(_registration, registration_path(os.environ), passwords)
    host = SubprocessProofHost(children, tool_env)
    scratch_root = Path(tempfile.mkdtemp(prefix="winter-fleet-opencode2-proof-"))
    try:
        scratch = scratch_root / "repo"
        scratch.mkdir()
        (scratch / "README.md").write_text("blizzard compatibility proof\n")
        host.run(["git", "init", "-q", "."], cwd=scratch, timeout=30)
        proof = OpenCodeTwoProof(
            binary=str(binary),
            model=model,
            scratch=scratch,
            host=host,
            core_factory=lambda: DriverCore(source, service, monotonic_clock=monotonic_clock),
            migration=StoreMigrationProbe(
                binary=str(binary),
                opencode1=str(opencode1_binary) if opencode1_binary else None,
                opencode1_model=opencode1_model,
                root=scratch_root / "store-migration",
                host=host,
            ),
        )
        validate_evidence_directory(evidence_directory)
        report = proof.run()
        source()
        home = os.environ.get("HOME", "")
        evidence = ProofEvidence(
            evidence_directory,
            Sanitizer(
                secrets=tuple(sorted(passwords)),
                replacements=(
                    (str(scratch_root), "<scratch>"),
                    (str(evidence_directory), "<evidence>"),
                    *(((home, "<home>"),) if home else ()),
                ),
            ),
        )
        evidence.write(report, proof.captures, model=f"{model.provider_id}/{model.id}#{model.variant}")
    except (CorpusError, RegistrationError, ServiceNotRegisteredError, ServiceIdentityError) as exc:
        raise click.ClickException(str(exc)) from exc
    finally:
        shutil.rmtree(scratch_root, ignore_errors=True)
    click.echo(f"OpenCode version: {report.observed_version}")
    for observation in report.observations:
        click.echo(
            f"{observation.row.value}: {classify_row(observation).value} ({observation.state.value}) — "
            f"{observation.summary}"
        )
    click.echo(f"compatibility: {report.classification().value}")
    if not report.admissible():
        raise click.exceptions.Exit(1)


def _isolated_version(children: IChildProcesses, binary: Path) -> str:
    """The binary's raw ``--version`` output, read before either proof is chosen: in a scratch directory with a
    disposable home and empty XDG roots, so no binary touches the operator's OpenCode state until its proof runs."""
    with tempfile.TemporaryDirectory(prefix="winter-fleet-opencode-version-") as isolated:
        root = Path(isolated)
        roots = {name: root / name.lower() for name in ("HOME", *_OPENCODE_DIRECTORY_VARIABLES)}
        for directory in roots.values():
            directory.mkdir(mode=0o700)
        env = AllowlistedEnv.of(()).tool().adding({name: str(path) for name, path in roots.items()})
        return children.run([str(binary), "--version"], cwd=roots["HOME"], env=env, timeout=30).stdout


def _registration(path: Path | None, passwords: set[str]) -> ServiceRegistration | None:
    """The registration now, its password remembered so every service lifetime the run saw is redacted."""
    registration = read_registration(path) if path is not None else None
    if registration is not None:
        passwords.add(registration.password)
    return registration


__all__ = ["opencode_compatibility"]

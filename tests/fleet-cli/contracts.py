"""Lock the transitive contract of each adapter, including refusal schemas and parameter signatures."""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, cast

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def contract(role: str) -> dict[str, str]:
    graph = json.loads((ROOT / f"openapi/{role}.openapi.json").read_text())
    manifest = json.loads((ROOT / f"projects/{role}-cli/bindings.json").read_text())
    bindings = manifest["adapters"]
    seen: dict[str, str] = {}

    def visit(node: Any) -> None:
        if type(node) is dict:
            for key, v in cast(dict[str, Any], node).items():
                if key == "$ref" and v not in seen:
                    target = graph
                    for part in v.removeprefix("#/").split("/"):
                        target = target[part]
                    seen[v] = digest(target)
                    visit(target)
                else:
                    visit(v)
        elif type(node) is list:
            for item in cast(list[Any], node):
                visit(item)

    for label, (method, path, operation, query_order) in bindings.items():
        route = graph["paths"][path]
        op = route[method.lower()]
        assert op["operationId"] == operation
        bound = [method, path, query_order, route.get("parameters"), op]
        seen[label] = digest(bound)
        visit(bound)
    # Lock the entire source API, and verify the CLI subset against it.
    for key, operation_id in manifest["operations"].items():
        method, path = key.split()
        assert graph["paths"][path][method.lower()]["operationId"] == operation_id
    for path, route in graph["paths"].items():
        for method, op in route.items():
            if isinstance(op, dict) and "responses" in op:
                signature: list[Any] = [route.get("parameters"), op]
                seen[f"{method.upper()} {path}"] = digest(signature)
                visit(signature)
    return seen


def domain_boundary() -> None:
    # Cargo includes optional, build, dev and target-specific dependencies here.
    metadata = json.loads(
        subprocess.check_output(["cargo", "metadata", "--locked", "--offline", "--no-deps", "--format-version", "1"])
    )
    domain = next(p for p in metadata["packages"] if p["name"] == "fleet-cli-domain")
    assert not domain["dependencies"], "Fleet domain must stay independent of adapters and frameworks"
    assert all("custom-build" not in target["kind"] for target in domain["targets"]), "No domain code generation"


def independent(role: str) -> None:
    # Cargo builds from a fresh source tree with only one role document. Restrict PATH to build tools.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        tools = root / "bin"
        tools.mkdir()
        for name in [
            "cargo",
            "rustc",
            "rustup",
            "cc",
            "c++",
            "gcc",
            "g++",
            "clang",
            "clang++",
            "cmake",
            "as",
            "ar",
            "ranlib",
            "ld",
            "ld.lld",
            "make",
            "perl",
            "sh",
            "bash",
            "uname",
            "env",
            "sed",
            "grep",
            "awk",
            "cat",
            "mkdir",
            "rm",
            "cp",
            "ln",
            "touch",
            "pkg-config",
            "git",
            "strip",
            "objcopy",
            "xcrun",
            "xcode-select",
            "libtool",
            "dsymutil",
            "sw_vers",
        ]:
            if tool := shutil.which(name):
                (tools / name).symlink_to(tool)
        (root / "openapi").mkdir()
        spec = root / f"openapi/{role}.openapi.json"
        shutil.copy(ROOT / spec.relative_to(root), spec)
        for file in ["Cargo.lock", "Cargo.toml", "rust-toolchain.toml"]:
            shutil.copy(ROOT / file, root / file)
        for package in ["fleet-cli-domain", "fleet-cli-core", f"{role}-cli"]:
            shutil.copytree(ROOT / "projects" / package, root / "projects" / package)
        if role == "runner":
            # The prompt is shared data, embedded into the executable at build time.
            sample = Path("src/winter_fleet/runner/harness/prompts/samples/winter/workspace-prompt.md")
            (root / sample).parent.mkdir(parents=True)
            shutil.copy(ROOT / sample, root / sample)
        other = "hub" if role == "runner" else "runner"
        # Preserve the workspace lock verbatim. Cargo reads sibling manifests but never builds the sibling.
        sibling = root / f"projects/{other}-cli"
        (sibling / "src").mkdir(parents=True)
        shutil.copy(ROOT / f"projects/{other}-cli/Cargo.toml", sibling)
        (sibling / "src/main.rs").write_text('compile_error!("sibling compiled");')
        target = ROOT / "target/isolated"

        def build() -> bytes:
            output = subprocess.check_output(
                [
                    "cargo",
                    "build",
                    "--offline",
                    "--locked",
                    "-p",
                    "winter-" + role,
                    "--target-dir",
                    target,
                    "--message-format=json-render-diagnostics",
                ],
                cwd=root,
                env=dict(os.environ, PATH=str(tools)),
            )
            dirs = [
                record["out_dir"]
                for record in map(json.loads, output.splitlines())
                if record["reason"] == "build-script-executed" and f"winter-{role}-" in record["out_dir"]
            ]
            assert len(dirs) == 1
            return (Path(dirs[0]) / f"{role}.rs").read_bytes() + (Path(dirs[0]) / "responses.json").read_bytes()

        first = build()
        spec.write_bytes(spec.read_bytes() + b"\n")
        assert first == build(), "non-deterministic bindings"
        assert subprocess.check_output(
            [target / "debug" / f"winter-{role}", "--version"], env={"PATH": str(tools)}
        ).startswith(f"winter-{role} ".encode())


def signatures() -> dict[str, Any]:
    return {
        "hub": contract("hub"),
        "runner": contract("runner"),
        "fixtures": digest(json.loads((HERE / "wire.json").read_text())),
    }


if __name__ == "__main__":
    domain_boundary()
    assert signatures() == json.loads((HERE / "contracts.json").read_text()), (
        "bound operation, parameter, reachable schema or fixture drift"
    )
    for role in ("hub", "runner"):
        independent(role)

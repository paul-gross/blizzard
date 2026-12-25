"""Run every command example through its built client against a closed port: none may be a usage error (exit 2)."""

import json
import os
import shlex
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def closed_port() -> str:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{s.getsockname()[1]}"


def main(roles: list[str]) -> None:
    dead = closed_port()
    failures = []
    seen = 0
    for role in roles:
        binary = ROOT / f"target/debug/winter-{role}"
        catalog = json.loads((ROOT / f"projects/{role}-cli/commands.json").read_text())["commands"]
        for path, command in catalog.items():
            files = {p["key"] for p in command["params"] if p.get("kind") == "file" or p["key"] == "body-file"}
            for example in command.get("examples", []):
                words = shlex.split(example)[2:]
                with tempfile.TemporaryDirectory() as tmp:
                    # A file an example names exists, so only the command line itself is judged.
                    for word in words:
                        if "." in word and "/" not in word and not word.startswith("-") and files:
                            Path(tmp, word).write_text("{}\n")
                    env = {
                        "HOME": tmp,
                        "PATH": os.environ["PATH"],
                        "WH_URL": dead,
                        "WR_URL": dead,
                        "WR_DIR": tmp,
                    }
                    result = subprocess.run(
                        [binary, *words], cwd=tmp, env=env, capture_output=True, text=True, input="", timeout=20
                    )
                seen += 1
                if result.returncode == 2:
                    failures.append(f"{role} {path}: '{example}': {result.stderr.strip().splitlines()[0]}")
    print("\n".join(failures) or f"{seen} examples parse against their clients")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main(sys.argv[1:] or ["hub", "runner"])

"""Run every command example through its built client against peers that answer nothing.

A hub URL is a closed port; a runner directory holds a host socket that accepts and hangs up, so a command validates
its values before it fails to read an answer. Only exit 0 or 1 passes: a usage error (2) or a crash fails.
"""

import json
import os
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def hang_up(path: Path) -> socket.socket:
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(path))
    server.listen()

    def serve() -> None:
        while True:
            try:
                connection, _ = server.accept()
            except OSError:
                return
            connection.close()

    threading.Thread(target=serve, daemon=True).start()
    return server


def check(roles: list[str], dead: str) -> tuple[list[str], int]:
    failures: list[str] = []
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
                            Path(tmp, word).write_text("" if word.endswith(".toml") else "{}\n")
                    server = hang_up(Path(tmp, "host.sock"))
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
                    server.close()
                seen += 1
                if result.returncode not in (0, 1):
                    failures.append(
                        f"{role} {path}: '{example}': exit {result.returncode}: {(result.stderr.strip().splitlines() or [''])[0]}"
                    )
    return failures, seen


def main(roles: list[str]) -> None:
    # Bound without listening, so a connect is refused and nothing else can take the port.
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        failures, seen = check(roles, f"http://127.0.0.1:{held.getsockname()[1]}")
    print("\n".join(failures) or f"{seen} examples parse against their clients")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main(sys.argv[1:] or ["hub", "runner"])

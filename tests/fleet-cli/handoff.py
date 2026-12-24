"""Check the real host package in isolation, then observe launcher exec with a disposable child."""

import os
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "target/fleet/launcher/debug/winter"


def check(role: str, leaf: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        config = home / "winter"
        config.mkdir()
        env = {
            "HOME": tmp,
            "XDG_CACHE_HOME": tmp,
            "XDG_CONFIG_HOME": tmp,
            "PATH": "/usr/bin:/bin",
            "WINTER_OFFLINE": "1",
            "WINTER_INVOKED_AS": "team tools",
            "TEST_VALUE": "held",
        }
        subprocess.run([ROOT / "scripts/fleet-cli-package", role], env=dict(os.environ, XDG_CACHE_HOME=tmp), check=True)
        (manifest,) = home.rglob("component.toml")
        binary = manifest.parent / f"winter-{role}"
        version = subprocess.check_output([binary, "--version"], env=env, text=True).split()[1]
        pin = f'[versions]\n{role}="{version}"\n'
        default = config / "config.toml"
        default.write_text(pin)

        def launch(*args: str) -> subprocess.CompletedProcess[bytes]:
            return subprocess.run(
                [LAUNCHER, role, *args], cwd=home, env=env, capture_output=True, input=b"stdin", timeout=5
            )

        assert launch("--version").stdout == f"winter-{role} {version}\n".encode()
        default.write_text(f'[versions]\n{role}="9.8.7"\n')
        assert launch("--help").returncode != 0
        assert not list(home.rglob("9.8.7")), "the miss cached a version"
        (home / ".winterrc").write_text(pin)
        for args in [[], ["--help"], [leaf, "--help"], [leaf, "--bogus"], [role, leaf]]:
            code = 2 if "--bogus" in args or role in args else 0
            for override in (None, "", "team tools"):
                if override is None:
                    env.pop("WINTER_INVOKED_AS", None)
                else:
                    env["WINTER_INVOKED_AS"] = override
                direct = subprocess.run([binary, *args], env=env, cwd=home, capture_output=True, timeout=5)
                launched = launch(*args)
                assert direct.returncode == launched.returncode == code
                assert (
                    subprocess.check_output([binary, "--version"], env=env)
                    == launch("--version").stdout
                    == f"winter-{role} {version}\n".encode()
                )
                for result, prefix in [(direct, override or f"winter-{role}"), (launched, f"winter {role}")]:
                    shown = result.stderr if code else result.stdout
                    assert any(line.startswith(f"Usage: {prefix} ".encode()) for line in shown.splitlines()), result
                    assert not (result.stdout if code else result.stderr)
        if role == "runner":
            missing = launch("start", "--dir", tmp)
            assert missing.returncode == 1 and b"no runner daemon" in missing.stderr
        original = manifest.read_text()
        manifest.write_text(original.replace("handoff = 1", "handoff = 99"))
        assert launch("--help").returncode != 0
        manifest.write_text(original)
        binary.chmod(0o644)
        assert launch("--help").returncode != 0
        binary.unlink()
        assert launch("--help").returncode != 0
        shutil.copy(ROOT / "target/debug/examples/handoff-probe", binary)
        assert launch("probe", "--dir", os.fsdecode(b"a \xff")).stdout == b"clean\n"
        binary.write_text("""#!/bin/sh
[ "$PWD" = "$HOME" ] && [ "$TEST_VALUE" = held ] || exit 42
printf '%s' "$WINTER_INVOKED_AS" >&2
[ "$1" != signal ] || kill -TERM $$
printf '%s\\0' "$@"
cat
exit 37
""")
        binary.chmod(0o755)
        result = launch("a b", "", os.fsdecode(b"\xff"), "--", "*")
        assert (result.stdout, result.stderr, result.returncode) == (
            b"a b\0\0\xff\0--\0*\0stdin",
            f"winter {role}".encode(),
            37,
        ), result
        assert launch("signal").returncode == -signal.SIGTERM


if __name__ == "__main__":
    check("hub", "status")
    check("runner", "start")

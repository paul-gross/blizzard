"""Version selection across real editable and wheel installations."""

from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path


def test_editable_install_reports_source_train() -> None:
    output = subprocess.check_output(
        [sys.executable, "-c", "import winter_fleet; print(winter_fleet.__version__)"], text=True
    ).strip()
    assert output == "0.7.0.dev0"


def test_source_wheel_reports_its_distribution_version(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[3]
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(tmp_path), str(root)],
        check=True,
        capture_output=True,
        text=True,
    )
    wheel = next(tmp_path.glob("*.whl"))
    venv = tmp_path / "venv"
    subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
    python = venv / "bin" / "python"
    subprocess.run(
        ["uv", "pip", "install", "--python", str(python), "--no-deps", str(wheel)],
        check=True,
        capture_output=True,
        text=True,
    )
    code = "import winter_fleet; from importlib.metadata import version; print(winter_fleet.__version__); print(version('winter-fleet'))"
    result = subprocess.check_output([str(python), "-I", "-c", code], text=True).splitlines()
    with (root / "pyproject.toml").open("rb") as file:
        expected = tomllib.load(file)["project"]["version"]
    assert result == [expected, expected]

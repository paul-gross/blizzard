#!/usr/bin/env bash
# Install the current source as a stamped wheel without changing the release-cut stamp in the checkout.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
destination="$1"
: "${BLIZZARD_VERSION:?BLIZZARD_VERSION must name the current daemon version}"

mkdir -p "$destination/source"
cp "$root/pyproject.toml" "$root/README.md" "$root/LICENSE" "$destination/source/"
cp -R "$root/src" "$destination/source/src"
python3 - "$destination/source/pyproject.toml" "$BLIZZARD_VERSION" <<'PY'
import re
import sys
from pathlib import Path

project = Path(sys.argv[1])
text, count = re.subn(r'(?m)^version = "[^"]*"', f'version = "{sys.argv[2]}"', project.read_text(), count=1)
assert count == 1
project.write_text(text)
PY

uv build --wheel --out-dir "$destination/dist" "$destination/source" >&2
uv venv "$destination/venv" >&2
# Service tests exercise both default and Parquet exports.
(cd "$root" && uv export --locked --no-dev --extra egress --no-emit-project --no-hashes --output-file "$destination/requirements.txt" > /dev/null)
uv pip install --python "$destination/venv/bin/python" -r "$destination/requirements.txt" >&2
uv pip install --python "$destination/venv/bin/python" --no-deps "$destination"/dist/winter_fleet-*.whl >&2
# Playwright's Python helpers import shared pytest-based test support in this venv.
# Constrain pytest and its dependencies to the same lock as the checkout.
(cd "$root" && uv export --locked --only-group dev --no-hashes --output-file "$destination/dev-constraints.txt" > /dev/null)
uv pip install --python "$destination/venv/bin/python" -c "$destination/dev-constraints.txt" pytest >&2

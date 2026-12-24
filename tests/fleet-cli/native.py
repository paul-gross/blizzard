"""How a comparison reads a native client's stderr beside the Python client's.

The native clients print the shared Winter error form. A usage refusal, exit 2, leads with ``error:`` and carries the
native usage and help lines, so a comparison pins its exit code, stdout and requests but not its text. Any other
failure differs from the Python client's only in the lower-case ``error:`` that leads it.
"""

import re
from typing import overload


@overload
def comparable(stderr: str, code: int, native: bool) -> str: ...
@overload
def comparable(stderr: bytes, code: int, native: bool) -> bytes: ...
def comparable(stderr: str | bytes, code: int, native: bool) -> str | bytes:
    """``stderr`` as a comparison reads it: nothing for a usage refusal, else the Python client's ``Error:`` prefix."""
    text = stderr.decode() if isinstance(stderr, bytes) else stderr
    if code == 2:
        assert not native or text.startswith("error: "), text
        text = ""
    elif native:
        assert not re.search(r"(?m)^Error: ", text), text
        text = re.sub(r"(?m)^error: ", "Error: ", text)
    return text.encode() if isinstance(stderr, bytes) else text

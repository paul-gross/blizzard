"""How a comparison reads a native client's stderr beside the Python client's.

The native clients print the shared Winter error form. A usage refusal, exit 2, leads with ``error:`` and carries the
native usage and help lines, so a comparison pins its exit code, stdout and requests but not its text. Any other
failure differs from the Python client's only in the lower-case ``error:`` that leads it and in putting its next step
on a ``tip:`` line, so a comparison reads every such joint alike.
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
    else:
        if native:
            assert not re.search(r"(?m)^Error: ", text), text
            text = re.sub(r"(?m)^error: ", "Error: ", text)
            # The Python client names a runner's remedy inside the message; the native one prints it last.
            if text.endswith("\ntip: restart it on this build\n"):
                text = text.removesuffix("\ntip: restart it on this build\n") + "\n"
                text = re.sub(
                    r"(unreadable answer from the runner at \S+) \(", r"\1 — restart it on this build (", text, count=1
                )
            # A native tip prints after any list the message carries; the Python client joins it to the first line.
            lines = text.removesuffix("\n").split("\n")
            tips: list[str] = []
            while len(lines) > 2 and lines[-1].startswith("tip: "):
                tips.insert(0, lines.pop())
            if tips:
                lines[0] += "".join("\n" + t for t in tips)
                text = "\n".join(lines) + "\n"
        # A native refusal's next step sits on its own tip line; the Python one joins it to the message.
        text = re.sub(r"\ntip: |; | — |, so ", " / ", text)
        text = re.sub(r" \((drop --content [^)]*)\)", r" / \1", text)
    return text.encode() if isinstance(stderr, bytes) else text

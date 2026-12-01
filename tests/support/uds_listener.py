"""A minimal listener on a Unix domain socket, standing in for a daemon a liveness probe reaches."""

from __future__ import annotations

import socket
import threading
from pathlib import Path

#: A healthy daemon's answer to its health probe.
OK_REPLY = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}"


class Listener:
    """A running test listener: ``close`` releases a held connection, closes the socket, and joins the thread."""

    def __init__(self, server: socket.socket, release: threading.Event, thread: threading.Thread) -> None:
        self._server = server
        self._release = release
        self._thread = thread

    def close(self) -> None:
        self._release.set()
        self._server.close()
        self._thread.join(timeout=5)
        assert not self._thread.is_alive()


def serve_on(sock_path: Path, reply: bytes | None) -> Listener:
    """A minimal UDS listener the liveness probe can reach. ``reply is None`` accepts the
    connection and never answers until released — the wedged-daemon case."""
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(sock_path))
    server.listen(1)
    release = threading.Event()

    def _answer() -> None:
        conn, _ = server.accept()
        with conn:
            conn.recv(4096)
            if reply is not None:
                conn.sendall(reply)
            else:
                release.wait()

    thread = threading.Thread(target=_answer, daemon=True)
    thread.start()
    return Listener(server, release, thread)

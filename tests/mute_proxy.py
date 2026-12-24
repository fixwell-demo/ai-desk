"""A way to the database that can fall silent: what a server does that stops answering."""

import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress

from sqlalchemy import make_url


class MuteProxy:
    """Passes bytes both ways until a connection is muted: then nothing comes back on it.

    Every connection made while `mute` is set starts muted. With `mute_on`, one is muted once
    the client has sent those bytes, so its start and whatever came before went through.
    """

    def __init__(self, host: str, port: int) -> None:
        self.target = (host, port)
        self.mute = False
        self.mute_on: bytes | None = None
        self._sockets: list[socket.socket] = []
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port: int = self._listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        with suppress(OSError):
            while True:
                client, _ = self._listener.accept()
                server = socket.create_connection(self.target)
                self._sockets += [client, server]
                muted = threading.Event()
                for source, sink, upward in ((client, server, True), (server, client, False)):
                    threading.Thread(
                        target=self._pipe, args=(source, sink, muted, upward), daemon=True
                    ).start()

    def _pipe(
        self, source: socket.socket, sink: socket.socket, muted: threading.Event, upward: bool
    ) -> None:
        with suppress(OSError):
            while data := source.recv(65536):
                if upward and self.mute_on is not None and self.mute_on in data:
                    muted.set()
                if self.mute:
                    muted.set()
                if upward or not muted.is_set():
                    sink.sendall(data)
        for end in (source, sink):
            with suppress(OSError):
                end.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        for end in [self._listener, *self._sockets]:
            with suppress(OSError):
                end.shutdown(socket.SHUT_RDWR)
            end.close()


@contextmanager
def mute_proxy(database_url: str) -> Iterator[tuple[MuteProxy, str]]:
    """The proxy, and `database_url` going through it."""
    url = make_url(database_url)
    proxy = MuteProxy(url.host or "127.0.0.1", url.port or 5432)
    try:
        through = url.set(host="127.0.0.1", port=proxy.port)
        yield proxy, through.render_as_string(hide_password=False)
    finally:
        proxy.close()

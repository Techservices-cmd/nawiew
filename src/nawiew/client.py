"""Blocking client for nawiewd, used by the command line tool."""

import json
import socket
from collections.abc import Iterator

from . import protocol


class DaemonError(Exception):
    pass


NOT_RUNNING = ("Usługa nawiew nie działa. Uruchom ją poleceniem: "
               "sudo systemctl start nawiew")


class Client:
    def __init__(self, socket_path: str = protocol.DEFAULT_SOCKET, timeout: float = 5.0):
        self.socket_path = socket_path
        self.timeout = timeout

    def _connect(self) -> socket.socket:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
        sock.settimeout(self.timeout)
        try:
            sock.connect(self.socket_path)
        except (FileNotFoundError, ConnectionRefusedError) as exc:
            sock.close()
            raise DaemonError(NOT_RUNNING) from exc
        except PermissionError as exc:
            sock.close()
            raise DaemonError(f"Brak dostępu do {self.socket_path}") from exc
        except OSError as exc:
            sock.close()
            raise DaemonError(f"Nie mogę połączyć się z usługą: {exc}") from exc
        return sock

    @staticmethod
    def _lines(sock: socket.socket) -> Iterator[dict]:
        buf = b""
        while True:
            try:
                chunk = sock.recv(65536)
            except TimeoutError as exc:
                raise DaemonError("Usługa nie odpowiada") from exc
            if not chunk:
                raise DaemonError("Usługa zamknęła połączenie")
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                if line.strip():
                    yield json.loads(line)

    def request(self, req: dict) -> dict:
        """Send one request and return the reply ({"ok": ..., ...})."""
        with self._connect() as sock:
            sock.sendall(protocol.encode(req))
            for msg in self._lines(sock):
                if "event" not in msg:
                    return msg
        raise DaemonError("Brak odpowiedzi")  # pragma: no cover

    def call(self, req: dict) -> dict:
        """Like request(), but raises DaemonError when the service refuses."""
        reply = self.request(req)
        if not reply.get("ok"):
            raise DaemonError(reply.get("error", "Nieznany błąd"))
        return reply["status"]

    def subscribe(self) -> Iterator[dict]:
        """Yield the status every time the service sends one."""
        with self._connect() as sock:
            sock.settimeout(max(self.timeout, 10.0))
            sock.sendall(protocol.encode({"cmd": "subscribe"}))
            for msg in self._lines(sock):
                if msg.get("event") == "status":
                    yield msg["status"]
                elif "ok" in msg:
                    if not msg["ok"]:
                        raise DaemonError(msg.get("error", "Nieznany błąd"))
                    yield msg["status"]

"""Non-blocking connection to nawiewd for the GTK interface."""

import json
import logging
from collections.abc import Callable

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib, GObject  # noqa: E402

from .. import protocol  # noqa: E402

log = logging.getLogger(__name__)

Reply = Callable[[dict], None]


class DaemonConnection(GObject.Object):
    """Keeps one subscribed connection open and reconnects when it drops.

    Signals:
      status(dict)               every status update from the service
      state-changed(bool, str)   connected flag and, when disconnected, the reason
    """

    __gsignals__ = {
        "status": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "state-changed": (GObject.SignalFlags.RUN_FIRST, None, (bool, str)),
    }

    def __init__(self, socket_path: str = protocol.DEFAULT_SOCKET):
        super().__init__()
        self.socket_path = socket_path
        self.connected = False
        self._conn: Gio.SocketConnection | None = None
        self._input: Gio.DataInputStream | None = None
        self._cancel: Gio.Cancellable | None = None
        self._pending: dict[int, Reply] = {}
        self._next_id = 1
        self._retry_delay = 1
        self._retry_source = 0

    # ----- connection management -----------------------------------------

    def start(self) -> None:
        self._connect()

    def reconnect_now(self) -> None:
        if self._retry_source:
            GLib.source_remove(self._retry_source)
            self._retry_source = 0
        self._retry_delay = 1
        if not self.connected:
            self._connect()

    def _connect(self) -> None:
        self._cancel = Gio.Cancellable()
        client = Gio.SocketClient()
        address = Gio.UnixSocketAddress.new(self.socket_path)
        client.connect_async(address, self._cancel, self._on_connected)

    def _on_connected(self, client: Gio.SocketClient, result: Gio.AsyncResult) -> None:
        try:
            self._conn = client.connect_finish(result)
        except GLib.Error as exc:
            self._lost(self._describe(exc))
            return
        self._input = Gio.DataInputStream.new(self._conn.get_input_stream())
        self._input.set_newline_type(Gio.DataStreamNewlineType.LF)
        self.connected = True
        self._retry_delay = 1
        self.emit("state-changed", True, "")
        self._read_next()
        self._send({"cmd": "subscribe"})

    def _describe(self, exc: GLib.Error) -> str:
        if exc.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_FOUND) or \
                exc.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CONNECTION_REFUSED):
            return "Usługa nawiew nie działa."
        if exc.matches(Gio.io_error_quark(), Gio.IOErrorEnum.PERMISSION_DENIED):
            return "Brak dostępu do usługi nawiew."
        return f"Nie można połączyć się z usługą: {exc.message}"

    def _lost(self, reason: str) -> None:
        was_connected = self.connected
        self.connected = False
        if self._conn is not None:
            self._conn.close(None)
        self._conn = None
        self._input = None
        for callback in self._pending.values():
            callback({"ok": False, "error": reason})
        self._pending.clear()
        self.emit("state-changed", False, reason)
        if was_connected:
            self._retry_delay = 1
        if not self._retry_source:
            self._retry_source = GLib.timeout_add_seconds(self._retry_delay, self._retry)
            self._retry_delay = min(self._retry_delay * 2, 10)

    def _retry(self) -> bool:
        self._retry_source = 0
        self._connect()
        return GLib.SOURCE_REMOVE

    # ----- reading --------------------------------------------------------

    def _read_next(self) -> None:
        if self._input is not None:
            self._input.read_line_async(GLib.PRIORITY_DEFAULT, self._cancel, self._on_line)

    def _on_line(self, stream: Gio.DataInputStream, result: Gio.AsyncResult) -> None:
        try:
            line, _length = stream.read_line_finish_utf8(result)
        except GLib.Error as exc:
            if not exc.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                self._lost("Połączenie z usługą zostało przerwane.")
            return
        if line is None:
            self._lost("Usługa nawiew zakończyła działanie.")
            return
        if line.strip():
            try:
                self._dispatch(json.loads(line))
            except ValueError:
                log.warning("Ignoring malformed line from service")
        self._read_next()

    def _dispatch(self, msg: dict) -> None:
        if msg.get("event") == "status":
            self.emit("status", msg["status"])
            return
        callback = self._pending.pop(msg.get("id"), None) if "id" in msg else None
        if msg.get("ok") and "status" in msg:
            self.emit("status", msg["status"])
        if callback is not None:
            callback(msg)

    # ----- writing --------------------------------------------------------

    def _send(self, req: dict, callback: Reply | None = None) -> None:
        if not self.connected or self._conn is None:
            if callback is not None:
                callback({"ok": False, "error": "Brak połączenia z usługą nawiew."})
            return
        if callback is not None:
            req = {**req, "id": self._next_id}
            self._pending[self._next_id] = callback
            self._next_id += 1
        try:
            self._conn.get_output_stream().write_all(protocol.encode(req), None)
        except GLib.Error:
            self._lost("Połączenie z usługą zostało przerwane.")

    def request(self, req: dict, callback: Reply | None = None) -> None:
        self._send(req, callback)

    def close(self) -> None:
        if self._retry_source:
            GLib.source_remove(self._retry_source)
            self._retry_source = 0
        if self._cancel is not None:
            self._cancel.cancel()
        if self._conn is not None:
            self._conn.close(None)
        self.connected = False

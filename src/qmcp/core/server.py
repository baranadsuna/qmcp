# -*- coding: utf-8 -*-
"""QMCP's MCP server inside QGIS.

AI apps start the small stdio bridge (bridge/qmcp_bridge.py). The bridge
reads ``~/.qmcp/runtime.json`` (port and a one-session token written here),
connects to 127.0.0.1 and sends newline-delimited JSON-RPC (MCP) messages.
The server runs in Qt's event loop, so every tool runs on QGIS's main thread.
Only the local computer can connect; without the session token a connection
is closed at once.
"""

import configparser
import hmac
import json
import os
import secrets
import time

from qgis.core import Qgis
from qgis.PyQt.QtCore import QObject, QTimer, pyqtSignal
from qgis.PyQt.QtNetwork import QHostAddress, QTcpServer

from . import jobs, log, protect, registry, settings

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOME_DIR = os.path.join(os.path.expanduser("~"), ".qmcp")
RUNTIME_FILE = os.path.join(HOME_DIR, "runtime.json")
SUPPORTED_PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_LINE = 64 * 1024 * 1024


def plugin_version():
    cp = configparser.ConfigParser(interpolation=None)
    try:
        cp.read(os.path.join(PLUGIN_DIR, "metadata.txt"), encoding="utf-8")
        return cp.get("general", "version")
    except Exception:
        return "0"


INSTRUCTIONS = (
    "QMCP connects you to the QGIS desktop session open on this computer; "
    "every change appears on the user's map at once. Start with qgis_info or "
    "list_layers to learn the layer names, and refer to layers by those names. "
    "Use buffer for buffers (meters by default). For any other GIS operation use "
    "find_algorithms, then algorithm_help, then run_algorithm (the whole QGIS "
    "Processing Toolbox). Results are added to the map as new layers. Use "
    "map_image to look at the result. Distances in run_algorithm are in the "
    "layer's CRS units: check layer_details first. Use calculate_field to add or "
    "fill a column, field_stats for summaries, style_by_field to color a layer by a "
    "column and set_labels for labels. If the user says undo or a result is wrong, "
    "call undo (one step per call). Use export_map for a finished PDF/PNG map. "
    "To draw, use create_layer or add_features with WKT; use update_features and "
    "delete_features to change what is there. Files outside the project folder, and "
    "changes to files, need the user's permission in QGIS. Keys and web addresses are hidden "
    "on purpose. Open Excel or CSV tables with add_layer and connect them with join_table. For work that may take "
    "minutes use run_algorithm with background=true, then check_job. "
    "Layers marked private can be used in tools but their values cannot be read; "
    "do not try to get around that."
)


class _Connection:
    def __init__(self, sock):
        self.sock = sock
        self.buffer = b""
        self.authed = False
        self.client = ""
        self.client_name = ""
        self.queue = []
        self.busy = False
        self.running = None     # (request id, jobs.Call) of the tool call at work
        self.cancelled = set()  # requests the app cancelled before they started


class QMCPServer(QObject):
    activity = pyqtSignal(dict)      # one finished tool call
    status_changed = pyqtSignal()    # started, stopped, a client came or went

    def __init__(self, parent=None):
        super().__init__(parent)
        self._server = None
        self._conns = {}
        self.token = None
        self.port = None
        self.error = None
        self.version = plugin_version()
        # With two QGIS windows the newest one is used. When it closes it takes
        # runtime.json with it; this puts ours back so AI apps find us again.
        self._watch = QTimer(self)
        self._watch.setInterval(3000)
        self._watch.timeout.connect(self._keep_runtime)

    # ---------------------------------------------------------------- state
    def is_running(self):
        return self._server is not None and self._server.isListening()

    def live_clients(self):
        """Keys of the apps connected right now (one per bridge)."""
        return sorted({c.client for c in self._conns.values() if c.authed and c.client})

    # ------------------------------------------------------------ lifecycle
    def start(self):
        if self.is_running():
            return True
        self.error = None
        server = QTcpServer(self)
        local = QHostAddress(QHostAddress.SpecialAddress.LocalHost)
        if not server.listen(local, settings.port()):
            if not server.listen(local, 0):
                self.error = server.errorString()
                self.status_changed.emit()
                return False
        server.newConnection.connect(self._on_new_connection)
        self._server = server
        self.port = server.serverPort()
        self.token = secrets.token_urlsafe(32)
        self._write_runtime()
        self._watch.start()
        self.status_changed.emit()
        return True

    def _keep_runtime(self):
        if self.is_running() and not os.path.exists(RUNTIME_FILE):
            try:
                self._write_runtime()
            except OSError:
                pass  # tried again at the next tick

    def stop(self):
        self._watch.stop()
        for conn in list(self._conns.values()):
            try:
                conn.sock.disconnectFromHost()
            except RuntimeError:
                pass
        self._conns.clear()
        if self._server is not None:
            self._server.close()
            self._server.deleteLater()
            self._server = None
        self._remove_runtime()
        self.token = None
        self.status_changed.emit()

    def _write_runtime(self):
        os.makedirs(HOME_DIR, exist_ok=True)
        data = {
            "port": self.port,
            "token": self.token,
            "pid": os.getpid(),
            "qmcp": self.version,
            "qgis": Qgis.QGIS_VERSION,
            "started": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        tmp = RUNTIME_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, RUNTIME_FILE)

    def _remove_runtime(self):
        try:
            with open(RUNTIME_FILE, encoding="utf-8") as fh:
                data = json.load(fh)
            if data.get("pid") == os.getpid():
                os.remove(RUNTIME_FILE)
        except (OSError, ValueError):
            pass

    # ----------------------------------------------------------- networking
    def _on_new_connection(self):
        while self._server is not None and self._server.hasPendingConnections():
            sock = self._server.nextPendingConnection()
            conn = _Connection(sock)
            self._conns[id(sock)] = conn
            sock.readyRead.connect(lambda c=conn: self._on_ready_read(c))
            sock.disconnected.connect(lambda c=conn: self._on_disconnected(c))

    def _on_disconnected(self, conn):
        was_live = conn.authed
        self._conns.pop(id(conn.sock), None)
        conn.queue.clear()  # nobody waits for these any more
        conn.sock.deleteLater()
        if was_live:
            self.status_changed.emit()

    def _on_ready_read(self, conn):
        conn.buffer += bytes(conn.sock.readAll())
        if len(conn.buffer) > MAX_LINE:
            conn.sock.disconnectFromHost()
            return
        while b"\n" in conn.buffer:
            line, conn.buffer = conn.buffer.split(b"\n", 1)
            if line.strip() and not self._is_cancel(conn, line):
                conn.queue.append(line)
        if conn.queue and not conn.busy:
            # Not from inside this slot: Qt reports no new data (such as a cancel
            # message) while a readyRead slot is still at work.
            QTimer.singleShot(0, lambda: self._drain(conn))

    def _is_cancel(self, conn, line):
        """Act on a cancel message at once: the tool it stops keeps the queue waiting."""
        if not conn.authed or b"notifications/cancelled" not in line:
            return False
        try:
            msg = json.loads(line.decode("utf-8"))
            if msg.get("method") != "notifications/cancelled":
                return False
            rid = (msg.get("params") or {}).get("requestId")
        except (ValueError, AttributeError):
            return False
        if conn.running is not None and conn.running[0] == rid:
            conn.running[1].cancel()
        elif isinstance(rid, (int, str)):
            if len(conn.cancelled) > 200:
                conn.cancelled.clear()
            conn.cancelled.add(rid)
        return True

    def _drain(self, conn):
        # A confirmation dialog runs a nested event loop; never handle two
        # messages of one connection at the same time.
        if conn.busy:
            return
        conn.busy = True
        try:
            while conn.queue:
                line = conn.queue.pop(0)
                self._handle_line(conn, line)
        finally:
            conn.busy = False

    def _send(self, conn, obj):
        try:
            data = (json.dumps(obj, ensure_ascii=False, default=str) + "\n").encode("utf-8")
            conn.sock.write(data)
            conn.sock.flush()
        except RuntimeError:
            pass  # socket already gone

    def _refuse(self, conn):
        conn.queue.clear()
        self._send(conn, {"ok": False, "error": "QMCP refused the connection (wrong session token)."})
        conn.sock.disconnectFromHost()

    def _handle_line(self, conn, line):
        try:
            msg = json.loads(line.decode("utf-8"))
        except ValueError:
            if not conn.authed:  # not an AI app (for example a web page trying local ports)
                self._refuse(conn)
                return
            self._send(conn, {"jsonrpc": "2.0", "id": None,
                              "error": {"code": -32700, "message": "Parse error"}})
            return
        if not conn.authed:
            token = msg.get("token") if isinstance(msg, dict) else None
            if isinstance(token, str) and self.token and hmac.compare_digest(token, self.token):
                conn.authed = True
                conn.client = str(msg.get("client") or "unknown")[:40]
                info = msg.get("client_info") or {}
                conn.client_name = str(info.get("name") or "")[:60]
                self._send(conn, {"ok": True, "server": "qmcp", "version": self.version})
                self.status_changed.emit()
            else:
                self._refuse(conn)
            return
        if isinstance(msg, list):
            replies = [r for r in (self.dispatch(m, conn) for m in msg) if r is not None]
            if replies:
                self._send(conn, replies)
            return
        reply = self.dispatch(msg, conn)
        if reply is not None:
            self._send(conn, reply)

    # ------------------------------------------------------------------ MCP
    def dispatch(self, msg, conn=None):
        if not isinstance(msg, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
        method = msg.get("method")
        mid = msg.get("id")
        params = msg.get("params") or {}
        if mid is None:  # notification
            return None

        def ok(result):
            return {"jsonrpc": "2.0", "id": mid, "result": result}

        if method == "initialize":
            asked = params.get("protocolVersion")
            version = asked if asked in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[1]
            if conn is not None and not conn.client_name:
                conn.client_name = str((params.get("clientInfo") or {}).get("name") or "")
            return ok({
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": True}},
                "serverInfo": {"name": "qmcp", "title": "QMCP for QGIS", "version": self.version},
                "instructions": INSTRUCTIONS,
            })
        if method == "ping":
            return ok({})
        if method == "tools/list":
            return ok({"tools": registry.mcp_tool_list()})
        if method == "tools/call":
            name = params.get("name") or ""
            args = params.get("arguments") or {}
            started = time.perf_counter()
            result = self._call(name, args, mid, (params.get("_meta") or {}).get("progressToken"), conn)
            ms = int((time.perf_counter() - started) * 1000)
            first = ""
            for block in result.get("content", []):
                if block.get("type") == "text":
                    first = block["text"].strip().splitlines()[0] if block["text"].strip() else ""
                    break
            log.add(conn.client if conn else "", name, args, not result.get("isError"), first, ms,
                    not registry.BY_NAME.get(name, {}).get("read_only"))
            self.activity.emit({
                "time": time.strftime("%H:%M:%S"),
                "client": conn.client if conn else "",
                "tool": name,
                "summary": _short_args(args),
                "ok": not result.get("isError"),
                "ms": ms,
                "message": first[:300],
            })
            return ok(result)
        if method in ("resources/list", "prompts/list"):
            key = method.split("/")[0]
            return ok({key: []})
        return {"jsonrpc": "2.0", "id": mid,
                "error": {"code": -32601, "message": "Method not found: %s" % method}}


    def _call(self, name, args, mid, token, conn):
        if conn is not None and mid in conn.cancelled:
            conn.cancelled.discard(mid)
            return {"content": [{"type": "text", "text": "Cancelled."}], "isError": True}

        def send(percent):
            self._send(conn, {"jsonrpc": "2.0", "method": "notifications/progress",
                              "params": {"progressToken": token, "progress": percent, "total": 100}})
        call = jobs.Call(send if conn is not None and token is not None else None)
        if conn is not None:
            conn.running = (mid, call)
        jobs.begin(call)
        try:
            return registry.call_tool(name, args)
        finally:
            jobs.end(call)
            if conn is not None:
                conn.running = None


def _short_args(args):
    parts = []
    for k, v in (args or {}).items():
        if k == "code":
            v = "%d lines of code" % (str(v).count("\n") + 1)
        elif isinstance(v, (dict, list)):
            v = json.dumps(v, ensure_ascii=False)
        v = protect.clean(v)
        if len(v) > 48:
            v = v[:45] + "..."
        parts.append("%s=%s" % (k, v))
    return protect.clean(", ".join(parts))

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""QMCP bridge: an MCP stdio server that forwards to QGIS.

AI apps (Claude, Antigravity, Cursor, VS Code, Codex ...) start this script.
It speaks MCP over stdin/stdout and passes each request to the QMCP server
running inside QGIS on 127.0.0.1 (port and session token from
~/.qmcp/runtime.json, written by QGIS when QMCP starts).

Standard library only. When QGIS is closed the bridge still answers, offers a
single ``qmcp_status`` tool that says so, and tells the app to reload the
tool list as soon as QGIS is back.
"""

import json
import os
import select
import socket
import sys
import threading
import time

BRIDGE_VERSION = "3"
RUNTIME_FILE = os.path.join(os.path.expanduser("~"), ".qmcp", "runtime.json")
SUPPORTED = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
OFFLINE_TEXT = ("QGIS is not reachable. Open QGIS, then open QMCP (toolbar button) "
                "and check that its server says 'Running'. Then try again.")

LOST_TEXT = ("The connection to QGIS was lost while this tool was running, so it is not known if it "
             "finished. It was not run again. Check the project (list_layers) before you retry.")

_out_lock = threading.Lock()


def send(msg):
    data = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
    with _out_lock:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


def log(text):
    try:
        sys.stderr.write("[qmcp-bridge] %s\n" % text)
        sys.stderr.flush()
    except (OSError, ValueError, AttributeError):
        return  # the app closed or never opened this channel


class Link:
    """One TCP connection to QGIS, opened when needed and reopened after a drop."""

    def __init__(self, client):
        self.client = client
        self.client_info = {}
        self.sock = None
        self.reader = None
        self.lock = threading.Lock()        # one request at a time
        self.write_lock = threading.Lock()  # a cancel message may go out while a request waits
        self.active = None
        self.cancelled = set()

    def _close(self):
        for obj in (self.reader, self.sock):
            try:
                if obj is not None:
                    obj.close()
            except OSError:
                pass
        self.sock = None
        self.reader = None

    def _connect(self):
        with open(RUNTIME_FILE, encoding="utf-8") as fh:
            rt = json.load(fh)
        sock = socket.create_connection(("127.0.0.1", int(rt["port"])), timeout=4)
        reader = sock.makefile("rb")
        hello = {"token": rt.get("token"), "client": self.client,
                 "client_info": self.client_info, "bridge": BRIDGE_VERSION}
        sock.sendall((json.dumps(hello) + "\n").encode("utf-8"))
        answer = json.loads(reader.readline().decode("utf-8") or "{}")
        if not answer.get("ok"):
            sock.close()
            raise ConnectionError(answer.get("error") or "QGIS refused the connection")
        sock.settimeout(None)
        self.sock, self.reader = sock, reader

    def _drop_if_closed(self):
        """Forget a connection QGIS closed since the last answer (e.g. QGIS was restarted)."""
        if self.sock is None:
            return
        try:
            if select.select([self.sock], [], [], 0)[0] and not self.sock.recv(1, socket.MSG_PEEK):
                self._close()
        except (OSError, ValueError):
            self._close()

    def available(self):
        with self.lock:
            self._drop_if_closed()
            if self.sock is not None:
                return True
            try:
                self._connect()
                return True
            except (OSError, ValueError, KeyError, ConnectionError):
                self._close()
                return False

    def request(self, msg):
        """Send one JSON-RPC request and wait for its reply (None if QGIS is gone).

        A tool call that may have reached QGIS is never sent twice."""
        with self.lock:
            self.active = msg.get("id")
            try:
                if self.active in self.cancelled:
                    return None
                return self._request(msg)
            finally:
                self.active = None

    def cancel(self, request_id):
        """The app gave up on a request: skip it, or tell QGIS to stop it."""
        self.cancelled.add(request_id)
        sock = self.sock
        if self.active != request_id or sock is None:
            return
        note = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": request_id}}
        try:
            with self.write_lock:
                sock.sendall((json.dumps(note) + "\n").encode("utf-8"))
        except OSError:
            pass

    def _request(self, msg):
        self._drop_if_closed()
        for attempt in (1, 2):
            sent = False
            try:
                if self.sock is None:
                    self._connect()
                sent = True
                with self.write_lock:
                    self.sock.sendall((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
                while True:
                    line = self.reader.readline()
                    if not line:
                        raise ConnectionError("QGIS closed the connection")
                    reply = json.loads(line.decode("utf-8"))
                    if isinstance(reply, dict) and reply.get("id") == msg.get("id"):
                        return reply
                    if isinstance(reply, dict) and reply.get("method") == "notifications/progress":
                        send(reply)
            except (OSError, ValueError, KeyError, ConnectionError) as err:
                self._close()
                if sent and msg.get("method") == "tools/call":
                    log("connection lost during a tool call: %s" % err)
                    return {"jsonrpc": "2.0", "id": msg.get("id"), "result": {
                        "content": [{"type": "text", "text": LOST_TEXT}], "isError": True}}
                if attempt == 2:
                    log("QGIS not reachable: %s" % err)
                    return None
        return None


def status_tool():
    return {
        "name": "qmcp_status",
        "title": "QMCP status",
        "description": "QGIS is not connected right now. Call this to see what the user should do.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    }


def main():
    client = "unknown"
    if "--client" in sys.argv:
        i = sys.argv.index("--client")
        if i + 1 < len(sys.argv):
            client = sys.argv[i + 1]
    link = Link(client)
    state = {"offline_list_served": False, "initialized": False}

    def watcher():
        # When the app saw the offline tool list, tell it to reload once QGIS is up.
        while True:
            time.sleep(3)
            if state["offline_list_served"] and link.available():
                state["offline_list_served"] = False
                send({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})

    threading.Thread(target=watcher, daemon=True).start()

    def handle(msg):
        mid = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}
        if method == "initialize":
            link.client_info = params.get("clientInfo") or {}
            asked = params.get("protocolVersion")
            send({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": asked if asked in SUPPORTED else SUPPORTED[1],
                "capabilities": {"tools": {"listChanged": True}},
                "serverInfo": {"name": "qmcp", "title": "QMCP for QGIS", "version": BRIDGE_VERSION},
                "instructions": ("QMCP connects you to the QGIS desktop session open on this "
                                 "computer. Start with qgis_info or list_layers."),
            }})
            return
        if method == "ping":
            send({"jsonrpc": "2.0", "id": mid, "result": {}})
            return
        if method == "tools/call" and params.get("name") == "qmcp_status":
            text = "QGIS is connected. Ask again for the tool list." if link.available() else OFFLINE_TEXT
            send({"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": text}], "isError": False}})
            return
        reply = link.request(msg)
        if mid in link.cancelled:  # the app does not want an answer any more
            link.cancelled.discard(mid)
            return
        if reply is not None:
            send(reply)
            return
        if method == "tools/list":
            state["offline_list_served"] = True
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": [status_tool()]}})
        elif method == "tools/call":
            send({"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": OFFLINE_TEXT}], "isError": True}})
        elif method in ("resources/list", "prompts/list"):
            key = method.split("/")[0]
            send({"jsonrpc": "2.0", "id": mid, "result": {key: []}})
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32000, "message": OFFLINE_TEXT}})

    pending = []
    for raw in sys.stdin.buffer:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw.decode("utf-8"))
        except ValueError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            continue
        if isinstance(msg, dict) and msg.get("method") == "notifications/cancelled":
            request_id = (msg.get("params") or {}).get("requestId")
            if isinstance(request_id, (int, str)):
                link.cancel(request_id)
            continue
        if not isinstance(msg, dict) or msg.get("id") is None:
            continue  # other notifications (initialized ...) need no answer
        if msg.get("method") in ("initialize", "ping"):
            handle(msg)
        else:
            worker = threading.Thread(target=handle, args=(msg,), daemon=True)
            worker.start()
            pending.append(worker)
            pending[:] = [w for w in pending if w.is_alive()]

    # The app closed our stdin: finish the answers still on their way.
    for worker in pending:
        worker.join(timeout=30)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass

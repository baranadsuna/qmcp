# -*- coding: utf-8 -*-
"""Config writers on temp copies + bridge behaviour while QGIS is closed.

Run with any Python 3:  python tests/config_and_offline_test.py
Never touches the real app config files (works on copies in a temp folder).
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))

# clients.py only needs the standard library
import importlib.util  # noqa: E402
spec = importlib.util.spec_from_file_location(
    "clients", os.path.join(os.path.dirname(HERE), "src", "qmcp", "core", "clients.py"))
clients = importlib.util.module_from_spec(spec)
spec.loader.exec_module(clients)

ok = True


def check(name, cond, info=""):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name + ("  " + info if info else ""))


tmp = tempfile.mkdtemp(prefix="qmcp_test_")
entry = clients.server_entry("cursor")

# JSON with other servers: keep them
p = os.path.join(tmp, "mcp.json")
with open(p, "w", encoding="utf-8") as fh:
    json.dump({"mcpServers": {"other": {"command": "x"}}, "keep": 1}, fh)
clients._write_json_entry(p, "mcpServers", entry)
d = json.load(open(p, encoding="utf-8"))
check("json add keeps others", d["keep"] == 1 and "other" in d["mcpServers"] and d["mcpServers"]["qmcp"] == entry)
check("json backup made", any(n.startswith("mcp.json.qmcp-") for n in os.listdir(tmp)))
clients._remove_json_entry(p, "mcpServers")
d = json.load(open(p, encoding="utf-8"))
check("json remove", "qmcp" not in d["mcpServers"] and "other" in d["mcpServers"])

# VS Code file with comments
p = os.path.join(tmp, "vscode.json")
with open(p, "w", encoding="utf-8") as fh:
    fh.write('{\n  // my servers\n  "servers": {"a": {"type": "stdio", "command": "y"},},\n}\n')
clients._write_json_entry(p, "servers", clients.server_entry("vscode", vscode=True))
d = json.load(open(p, encoding="utf-8"))
check("vscode jsonc", d["servers"]["qmcp"]["type"] == "stdio" and "a" in d["servers"])

# broken JSON is never overwritten
p = os.path.join(tmp, "broken.json")
with open(p, "w", encoding="utf-8") as fh:
    fh.write("{ not json")
try:
    clients._write_json_entry(p, "mcpServers", entry)
    check("broken json refused", False)
except ValueError:
    check("broken json refused", open(p, encoding="utf-8").read() == "{ not json")

# TOML on a copy of the real Codex config, if there is one
real = os.path.join(os.path.expanduser("~"), ".codex", "config.toml")
p = os.path.join(tmp, "config.toml")
if os.path.exists(real):
    shutil.copy(real, p)
else:
    with open(p, "w", encoding="utf-8") as fh:
        fh.write('model = "x"\n\n[mcp_servers.other]\ncommand = "y"\n')
before = open(p, encoding="utf-8").read()
clients._write_toml_entry(p, clients.server_entry("codex"))
after = open(p, encoding="utf-8").read()
check("toml added", "[mcp_servers.qmcp]" in after and after.count("[mcp_servers.qmcp]") == 1)
clients._write_toml_entry(p, clients.server_entry("codex"))
check("toml idempotent", open(p, encoding="utf-8").read().count("[mcp_servers.qmcp]") == 1)
try:
    import tomllib
    parsed = tomllib.loads(open(p, encoding="utf-8").read())
    check("toml parses", parsed["mcp_servers"]["qmcp"]["args"][0] == clients.BRIDGE_TARGET)
except ImportError:
    pass
clients._remove_toml_entry(p)
check("toml remove restores", open(p, encoding="utf-8").read().strip() == before.strip())

# bridge with QGIS closed (runtime file hidden by pointing HOME elsewhere)
env = dict(os.environ, USERPROFILE=tmp, HOME=tmp)
proc = subprocess.run(
    [sys.executable, clients.BRIDGE_SOURCE, "--client", "test"],
    input=(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                       "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "t"}}}) + "\n"
           + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}) + "\n"
           + json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                         "params": {"name": "buffer", "arguments": {}}}) + "\n").encode(),
    capture_output=True, env=env, timeout=30)
replies = {}
for line in proc.stdout.decode().splitlines():
    r = json.loads(line)
    replies[r.get("id")] = r
check("offline initialize", replies.get(1, {}).get("result", {}).get("serverInfo", {}).get("name") == "qmcp")
check("offline tool list", [t["name"] for t in replies.get(2, {}).get("result", {}).get("tools", [])] == ["qmcp_status"])
check("offline call explains", replies.get(3, {}).get("result", {}).get("isError")
      and "Open QGIS" in replies[3]["result"]["content"][0]["text"])

shutil.rmtree(tmp, ignore_errors=True)
print("ALL PASS" if ok else "SOME FAILED")

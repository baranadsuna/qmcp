# -*- coding: utf-8 -*-
"""End-to-end test: a real bridge process talks MCP to the server in QGIS.

Run:  python-qgis-ltr.bat tests/e2e_bridge_test.py
Creates an in-memory 'buildings' layer (two squares in EPSG:4326, Izmir),
then drives the server exactly like an AI app would.
"""
import json
import os
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")
sys.path.insert(0, SRC)

from qgis.core import QgsApplication, QgsFeature, QgsGeometry, QgsProject, QgsVectorLayer  # noqa: E402

app = QgsApplication([], False)
app.initQgis()
sys.path.append(os.path.join(QgsApplication.prefixPath(), "python", "plugins"))
from processing.core.Processing import Processing  # noqa: E402
Processing.initialize()

from qmcp.core import clients, settings  # noqa: E402
from qmcp.core.server import QMCPServer  # noqa: E402

_old_ask = settings.ask_before_changes()
settings.set_ask_before_changes(False)

layer = QgsVectorLayer("Polygon?crs=EPSG:4326&field=name:string&field=floors:integer", "buildings", "memory")
feats = []
for i, (x, y) in enumerate([(27.1428, 38.4237), (27.1440, 38.4245)]):
    f = QgsFeature(layer.fields())
    d = 0.0001
    f.setGeometry(QgsGeometry.fromWkt("POLYGON((%f %f,%f %f,%f %f,%f %f,%f %f))" % (
        x, y, x + d, y, x + d, y + d, x, y + d, x, y)))
    f.setAttributes(["b%d" % i, 2 + i])
    feats.append(f)
layer.dataProvider().addFeatures(feats)
QgsProject.instance().addMapLayer(layer)

server = QMCPServer()
assert server.start(), server.error
calls = []
server.activity.connect(calls.append)
clients.install_bridge()
print("server on port", server.port)

results = {}
done = threading.Event()


def client_thread():
    proc = subprocess.Popen([clients.bridge_python(), clients.BRIDGE_TARGET, "--client", "test"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    n = [0]

    def rpc(method, params=None):
        n[0] += 1
        msg = {"jsonrpc": "2.0", "id": n[0], "method": method, "params": params or {}}
        proc.stdin.write((json.dumps(msg) + "\n").encode())
        proc.stdin.flush()
        while True:
            line = proc.stdout.readline()
            reply = json.loads(line)
            if reply.get("id") == n[0]:
                return reply

    def call(name, args=None):
        r = rpc("tools/call", {"name": name, "arguments": args or {}})["result"]
        return r

    try:
        results["init"] = rpc("initialize", {"protocolVersion": "2025-06-18",
                                             "clientInfo": {"name": "e2e"}, "capabilities": {}})
        proc.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        proc.stdin.flush()
        results["list"] = rpc("tools/list")
        results["layers"] = call("list_layers")
        results["buffer"] = call("buffer", {"layer": "Buildings", "distance": 5})
        results["find"] = call("find_algorithms", {"query": "centroid"})
        results["help"] = call("algorithm_help", {"algorithm": "native:centroids"})
        results["run"] = call("run_algorithm", {"algorithm": "native:centroids",
                                                "parameters": {"INPUT": "buildings"},
                                                "output_name": "building centres"})
        results["select"] = call("select_features", {"layer": "buildings", "expression": "\"floors\" >= 3"})
        results["feats"] = call("get_features", {"layer": "buildings", "include_geometry": True})
        results["attrs"] = call("get_features", {"layer": "buildings", "filter": "\"floors\" = 2"})
        results["bad"] = call("buffer", {"layer": "nope", "distance": 5})
        results["py_off"] = call("run_pyqgis", {"code": "print(1)"})
        results["rename"] = call("rename_layer", {"layer": "building centres", "new_name": "centres"})
        results["remove"] = call("remove_layer", {"layer": "centres"})
    except Exception as err:  # noqa: BLE001
        results["error"] = repr(err)
    finally:
        proc.stdin.close()
        proc.wait(5)
        results["stderr"] = proc.stderr.read().decode(errors="replace")
        done.set()


threading.Thread(target=client_thread, daemon=True).start()
t0 = time.time()
while not done.is_set() and time.time() - t0 < 120:
    app.processEvents()
    time.sleep(0.005)

# wrong token must be refused
import socket  # noqa: E402
s = socket.create_connection(("127.0.0.1", server.port))
s.sendall(b'{"token":"wrong"}\n')
for _ in range(200):
    app.processEvents()
    time.sleep(0.005)
refused = s.recv(4096).decode()
s.close()

server.stop()
settings.set_ask_before_changes(_old_ask)


def text(r):
    return r["content"][0]["text"] if r and r.get("content") else r


ok = True


def check(name, cond, info=""):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name + ("  " + info if info else ""))


if "error" in results:
    print("CLIENT ERROR", results["error"], results.get("stderr"))
check("initialize", results["init"]["result"]["serverInfo"]["name"] == "qmcp")
names = [t["name"] for t in results["list"]["result"]["tools"]]
check("tools/list", "buffer" in names and "run_pyqgis" not in names, "%d tools" % len(names))
check("list_layers", "buildings" in text(results["layers"]))
b = json.loads(text(results["buffer"]))
check("buffer 5 m", not results["buffer"]["isError"] and b["output_layers"][0]["features"] == 2,
      "%s | %s" % (b.get("crs"), b.get("note")))
buf = QgsProject.instance().mapLayersByName("buildings buffer 5 m")
if buf:
    area = sum(f.geometry().area() for f in buf[0].getFeatures())
    # each square ~8.72 x 11.10 m: A + P*5 + pi*25 = 96.8 + 198.2 + 78.5 = 373.5 m2; two = 747
    check("buffer area matches geometry", abs(area - 747.0) < 8, "%.1f m2 (expected ~747)" % area)
else:
    check("buffer layer in project", False)
check("find_algorithms", "native:centroids" in text(results["find"]))
check("algorithm_help", "INPUT" in text(results["help"]))
check("run_algorithm", not results["run"]["isError"] and "building centres" in text(results["run"]), text(results["run"])[:120])
check("select_features", '"selected": 1' in text(results["select"]))
check("get_features wkt", "POLYGON" in text(results["feats"]).upper())
check("get_features filter, no geometry", '"floors": 2' in text(results["attrs"]) and "POLYGON" not in text(results["attrs"]).upper(), text(results["attrs"])[:60].replace("\n", " "))
check("bad layer -> error", results["bad"]["isError"] and "No layer" in text(results["bad"]))
check("python off by default", results["py_off"]["isError"])
check("rename", "centres" in text(results["rename"]))
check("remove", not results["remove"]["isError"] and not QgsProject.instance().mapLayersByName("centres"))
check("activity signals", len(calls) >= 10, "%d calls logged" % len(calls))
check("wrong token refused", '"ok": false' in refused)
check("runtime file removed", not os.path.exists(os.path.expanduser("~/.qmcp/runtime.json")))
print("ALL PASS" if ok else "SOME FAILED")
sys.stdout.flush()
os._exit(0 if ok else 1)

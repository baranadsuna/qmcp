# -*- coding: utf-8 -*-
"""0.5.0: table joins, raster styles, layer order, background jobs, progress, cancel, Connect.

Run:  python-qgis-ltr.bat tests/extras_test.py
Uses its own home folder for the bridge, so an open QGIS is not touched.
"""
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))

from osgeo import gdal, ogr, osr  # noqa: E402
from qgis.core import (QgsApplication, QgsCoordinateReferenceSystem, QgsProject, QgsRasterLayer)  # noqa: E402
from qgis.PyQt.QtGui import QPainter  # noqa: E402

gdal.UseExceptions()
app = QgsApplication([], True)
app.initQgis()
sys.path.append(os.path.join(QgsApplication.prefixPath(), "python", "plugins"))
from processing.core.Processing import Processing  # noqa: E402
Processing.initialize()

from qmcp.core import clients, jobs, privacy, server as server_mod, registry, tools  # noqa: E402

project = QgsProject.instance()
project.setCrs(QgsCoordinateReferenceSystem("EPSG:5253"))
tmp = os.path.realpath(tempfile.mkdtemp(prefix="qmcp_extras_"))
tools._confirm = lambda title, text, details=None: True
ok = True


def check(name, cond, info=""):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name + ("  " + str(info)[:300] if info != "" else ""))


def call(name, args=None):
    r = registry.call_tool(name, args or {})
    text = r["content"][0].get("text", "")
    try:
        return r["isError"], json.loads(text)
    except ValueError:
        return r["isError"], text


def pump(until, seconds):
    end = time.time() + seconds
    while time.time() < end and not until():
        app.processEvents()
        time.sleep(0.005)
    return until()


# ---- join
call("create_layer", {"name": "areas", "geometry": "point",
                      "fields": [{"name": "code", "type": "text"}, {"name": "no", "type": "integer"},
                                 {"name": "name", "type": "text"}],
                      "features": [{"geometry_wkt": "POINT(%d 4215000)" % (500000 + i),
                                    "attributes": {"code": "%02d" % i, "no": i, "name": "area %d" % i}}
                                   for i in range(1, 5)]})
areas = project.mapLayersByName("areas")[0]
with open(os.path.join(tmp, "people.csv"), "w", encoding="utf-8") as fh:
    fh.write("code,name,people,share\n01,A,100,1.5\n02,B,200,2.5\n03,C,300,3.5\n03,C2,999,9.5\n09,X,1,1\n")
err, d = call("add_layer", {"source": os.path.join(tmp, "people.csv")})
people = project.mapLayersByName("people")[0]
check("CSV numbers are numbers, codes keep their zero", [f.typeName() for f in people.fields()] ==
      ["String", "String", "Integer", "Real"] and next(people.getFeatures())["code"] == "01")
err, d = call("join_table", {"layer": "areas", "table": "people", "layer_field": "code", "table_field": "code"})
check("join: matches counted, clash gets a prefix", not err and d["features_matched"] == 3
      and d["features_without_match"] == 1 and d["unmatched_examples"] == ["04"]
      and d["new_columns"] == ["people_name", "people_people", "people_share"] and "03" in d["warning"], d)
rows = {f["code"]: tools._value(f["people_people"]) for f in areas.getFeatures()}
check("join: values are right", rows["01"] == 100 and rows["02"] == 200 and rows["04"] is None, rows)
err, d = call("field_stats", {"layer": "areas", "field": "people_people", "filter": "\"code\" < '03'"})
check("join: columns can be used by other tools", not err and d["sum"] == 300, d)
err, d = call("join_table", {"layer": "areas", "table": "people", "layer_field": "code", "table_field": "code"})
check("join: not twice", err and "already" in str(d))
privacy.set_private(people, True)
err, d = call("get_features", {"layer": "areas"})
check("join: a table made private hides the joined layer too", err and "private" in str(d))
privacy.set_private(people, False)
call("undo")
check("join: undo", areas.fields().indexFromName("people_people") < 0)
err, d = call("join_table", {"layer": "areas", "table": "people", "layer_field": "no", "table_field": "code"})
check("join: 1 and 01 do not match, and it says why", err and "leading zeros" in str(d), d)

xlsx = os.path.join(tmp, "book.xlsx")
ds = ogr.GetDriverByName("XLSX").CreateDataSource(xlsx)
for sheet, base in (("First", 10), ("Second", 20)):
    lyr = ds.CreateLayer(sheet)
    lyr.CreateField(ogr.FieldDefn("no", ogr.OFTReal))
    lyr.CreateField(ogr.FieldDefn("v", ogr.OFTInteger))
    for i in range(1, 4):
        f = ogr.Feature(lyr.GetLayerDefn())
        f.SetField(0, float(i))
        f.SetField(1, base * i)
        lyr.CreateFeature(f)
lyr = f = ds = None
err, d = call("add_layer", {"source": xlsx})
check("Excel: sheets are listed", not err and d.get("sheets_or_layers_in_file") == ["First", "Second"], d)
err, d = call("add_layer", {"source": xlsx + "|layername=Second", "name": "second"})
err, d = call("join_table", {"layer": "areas", "table": "second", "layer_field": "no", "table_field": "no",
                             "columns": ["v"]})
vals = {f["no"]: tools._value(f["v"]) for f in areas.getFeatures()} if not err else d
check("Excel: second sheet joins on 1 = 1.0", not err and d["features_matched"] == 3 and vals[2] == 40, vals)
call("undo")
secret = project.mapLayersByName("second")[0]
privacy.set_private(secret, True)
err, d = call("join_table", {"layer": "areas", "table": "second", "layer_field": "no", "table_field": "no"})
check("a private table is not joined", err and "private" in str(d))

# ---- raster
tif = os.path.join(tmp, "dem.tif")
drv = gdal.GetDriverByName("GTiff").Create(tif, 100, 100, 1, gdal.GDT_Float32)
drv.SetGeoTransform((500000, 10, 0, 4216000, 0, -10))
srs = osr.SpatialReference()
srs.ImportFromEPSG(5253)
drv.SetProjection(srs.ExportToWkt())
import numpy  # noqa: E402
grid = numpy.tile(numpy.arange(100, dtype="float32"), (100, 1))
grid[0, 0] = 100000  # one odd cell
drv.GetRasterBand(1).WriteArray(grid)
drv = None
dem = QgsRasterLayer(tif, "dem")
project.addMapLayer(dem)
old_type = dem.renderer().type()
err, d = call("style_raster", {"layer": "dem", "color_ramp": "Spectral", "multiply": True})
check("raster colors: an odd cell does not spoil the range", not err and 0 <= d["min"] < 5 and 90 < d["max"] < 105, d)


def color(col):
    block = dem.renderer().block(1, dem.extent(), 100, 100)
    return "#%06x" % (block.color(50, col) & 0xFFFFFF)


check("raster colors: low and high look different", dem.renderer().type() == "singlebandpseudocolor"
      and color(3) != color(96), (color(3), color(96)))
check("raster: multiply", dem.blendMode() == QPainter.CompositionMode.CompositionMode_Multiply)
err, d = call("style_raster", {"layer": "dem", "classes": 4, "min": 0, "max": 100})
seen = {color(c) for c in range(1, 100)}
check("raster colors: 4 classes give 4 colors", not err and len(seen) == 4, seen)
err, d = call("style_raster", {"layer": "dem", "mode": "gray"})
check("raster gray", not err and color(3) < color(96), (color(3), color(96)))
err, d = call("style_raster", {"layer": "dem", "mode": "hillshade"})
check("raster hillshade", not err and dem.renderer().type() == "hillshade", d)
for bad, why in (({"band": 4}, "band"), ({"min": 5, "max": 1}, "smaller"), ({"color_ramp": "nope"}, "Unknown"),
                 ({"layer": "areas"}, "not a raster")):
    err, d = call("style_raster", dict({"layer": "dem"}, **bad))
    check("raster refused: " + why, err and why in str(d), d)
for _ in range(4):
    call("undo")
check("raster: undo", dem.renderer().type() == old_type
      and dem.blendMode() == QPainter.CompositionMode.CompositionMode_SourceOver, dem.renderer().type())

# ---- layer order
for n in "abcd":
    call("create_layer", {"name": "layer " + n, "geometry": "point"})
root = project.layerTreeRoot()


def tree(node=root):
    return [c.name() if hasattr(c, "layerId") else (c.name(), tree(c)) for c in node.children()]


start = tree()
call("set_visibility", {"layer": "layer b", "visible": False})
steps = [({"layers": ["layer b", "layer d"], "group": "Plan"}, lambda t: t[0] == ("Plan", ["layer b", "layer d"])),
         ({"layers": ["layer c"], "position": "below", "reference": "layer b"},
          lambda t: t[0] == ("Plan", ["layer b", "layer c", "layer d"])),
         ({"layers": ["layer d", "layer b"], "position": "above", "reference": "layer c"},
          lambda t: t[0] == ("Plan", ["layer d", "layer b", "layer c"])),
         ({"layers": ["layer d", "layer c"], "position": "bottom"},
          lambda t: t[0] == ("Plan", ["layer b", "layer d", "layer c"])),
         ({"layers": ["layer c", "layer d"]}, lambda t: t[0] == ("Plan", ["layer c", "layer d", "layer b"])),
         ({"layers": ["layer b"], "group": "", "position": "bottom"}, lambda t: t[-1] == "layer b")]
states = [start]
for args, good in steps:
    err, d = call("arrange_layers", args)
    check("arrange %s" % json.dumps(args), not err and good(tree()), d if err else tree())
    states.append(tree())
lyr_b = project.mapLayersByName("layer b")[0]
check("arrange keeps every layer once and its tick", len(root.findLayers()) == len(project.mapLayers())
      and not root.findLayer(lyr_b.id()).itemVisibilityChecked())
err, d = call("list_layers")
check("list_layers tells the group", [x.get("group") for x in d["layers"] if x["name"] == "layer c"] == ["Plan"])
for want in reversed(states[:-1]):
    call("undo")
    check("arrange: undo", tree() == want, "" if tree() == want else (tree(), want))
err, d = call("arrange_layers", {"layers": ["layer a", "nope"], "group": "X"})
check("arrange: unknown layer changes nothing", err and tree() == start)

# ---- background jobs
SLOW = {"algorithm": "native:randompointsinextent", "parameters": {
    "EXTENT": "500000,600000,4200000,4300000 [EPSG:5253]", "POINTS_NUMBER": 20000000, "MIN_DISTANCE": 0,
    "TARGET_CRS": "EPSG:5253", "MAX_ATTEMPTS": 1}}
QUICK = {"algorithm": "native:buffer", "parameters": {"INPUT": "areas", "DISTANCE": 5}, "background": True,
         "output_name": "job result"}
err, d = call("run_algorithm", QUICK)
check("job starts and returns at once", not err and d["state"] == "running", d)
err, d = call("check_job", {"job_id": d["job_id"], "wait_seconds": 20})
made = project.mapLayersByName("job result")
check("job result is a layer on the map", d["state"] == "finished" and len(made) == 1 and made[0].featureCount() == 4
      and d["result"]["output_layers"][0]["name"] == "job result", d)
call("undo")
check("job can be undone", not project.mapLayersByName("job result"))
err, d = call("run_algorithm", dict(SLOW, background=True))
slow = d["job_id"]
t0 = time.time()
err, d = call("check_job", {"job_id": slow, "wait_seconds": 1})
check("job still running after 1 s, QGIS is not blocked", d["state"] == "running" and time.time() - t0 < 3, d)
err, d = call("cancel_job", {"job_id": slow})
check("job cancelled", d["state"] == "cancelled" and "result" not in d, d)
privacy.set_private(areas, True)
err, d = call("run_algorithm", QUICK)
err, d = call("check_job", {"job_id": d["job_id"], "wait_seconds": 20})
check("job on a private layer gives a private layer", d["result"]["output_layers"][0].get("private")
      and "features" not in d["result"]["output_layers"][0], d)
privacy.set_private(areas, False)
err, d = call("check_job", {"job_id": "job99"})
check("unknown job is explained", err and "No job" in str(d))

# ---- progress and cancel through the real bridge
home = os.path.join(tmp, "home")
server_mod.HOME_DIR = os.path.join(home, ".qmcp")
server_mod.RUNTIME_FILE = os.path.join(server_mod.HOME_DIR, "runtime.json")
server = server_mod.QMCPServer()
assert server.start(), server.error
proc = subprocess.Popen([clients.bridge_python(), clients.BRIDGE_SOURCE, "--client", "test"], stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE, env=dict(os.environ, USERPROFILE=home, HOME=home))
lines = queue.Queue()
threading.Thread(target=lambda: [lines.put(json.loads(x)) for x in proc.stdout], daemon=True).start()
got = []


def send(**msg):
    proc.stdin.write((json.dumps(dict({"jsonrpc": "2.0"}, **msg)) + "\n").encode())
    proc.stdin.flush()


def wait_for(test, seconds):
    """Called on the client thread: collect messages until one passes ``test``."""
    end = time.time() + seconds
    while time.time() < end:
        try:
            got.append(lines.get(timeout=0.1))
        except queue.Empty:
            continue
        if test(got[-1]):
            return True
    return False


def is_progress(m):
    return m.get("method") == "notifications/progress"


found = {}
n_layers = len(project.mapLayers())


def client():  # an AI app is another program: QGIS's own loop is busy waiting for the tool
    send(id=1, method="initialize", params={"protocolVersion": "2025-06-18", "clientInfo": {"name": "t"}})
    send(id="long", method="tools/call",
         params={"name": "run_algorithm", "arguments": SLOW, "_meta": {"progressToken": "p1"}})
    found["progress"] = wait_for(is_progress, 20)
    send(id=3, method="tools/call", params={"name": "create_layer", "arguments": {"name": "no", "geometry": "point"}})
    send(id=4, method="tools/call", params={"name": "qgis_info", "arguments": {}})
    found["more"] = wait_for(is_progress, 10) and wait_for(is_progress, 10)
    send(method="notifications/cancelled", params={"requestId": 3})
    send(method="notifications/cancelled", params={"requestId": "long"})
    t = time.time()
    found["next"] = wait_for(lambda m: m.get("id") == 4, 10)
    found["seconds"] = time.time() - t
    wait_for(lambda m: False, 0.5)
    found["done"] = True


threading.Thread(target=client, daemon=True).start()
pump(lambda: "done" in found, 60)
steps = [m["params"]["progress"] for m in got if is_progress(m)]
check("progress reaches the AI app and only grows", found.get("progress") and found.get("more")
      and steps == sorted(set(steps)), steps)
check("after a cancel the next call is answered soon", found.get("next") and found["seconds"] < 5 and steps[-1] < 90,
      found.get("seconds"))
check("cancelled calls get no answer and add no layer", not any(m.get("id") in ("long", 3) for m in got)
      and len(project.mapLayers()) == n_layers, [m.get("id") for m in got if not is_progress(m)])
proc.stdin.close()
proc.wait(10)

# ---- a project that closes stops its jobs
err, d = call("run_algorithm", dict(SLOW, background=True))
job = jobs.get(d["job_id"])
project.clear()
pump(lambda: QgsApplication.taskManager().count() == 0, 15)
check("closing the project cancels its job", job.state == "cancelled" and not project.mapLayers())
server.stop()
jobs.unload()

# ---- Connect: Claude from the Microsoft Store
if os.name == "nt":
    roaming, local = os.path.join(tmp, "Roaming"), os.path.join(tmp, "Local")
    os.environ["APPDATA"], os.environ["LOCALAPPDATA"] = roaming, local
    clients.BRIDGE_TARGET = clients.BRIDGE_SOURCE
    clients.install_bridge = lambda: True
    normal = os.path.join(roaming, "Claude", "claude_desktop_config.json")
    store = os.path.join(local, "Packages", "Claude_abc", "LocalCache", "Roaming", "Claude", "claude_desktop_config.json")
    claude = next(c for c in clients.all_clients() if c.key == "claude_desktop")
    check("Connect without a store file writes the normal file", claude.connect() == [normal]
          and claude.status() == "connected")
    os.makedirs(os.path.dirname(store))
    with open(store, "w") as fh:
        fh.write('{"mcpServers": {"other": {"command": "x"}}}')
    check("a store file without QMCP asks for Repair", claude.status() == "outdated")
    claude.connect()
    with open(store) as fh:
        d = json.load(fh)["mcpServers"]
    check("Repair writes the store file and keeps the rest", set(d) == {"other", "qmcp"} and claude.status() == "connected")
    claude.disconnect()
    check("Disconnect clears both", claude.status() == "off")

print("ALL PASS" if ok else "SOME FAILED")
sys.stdout.flush()
os._exit(0 if ok else 1)

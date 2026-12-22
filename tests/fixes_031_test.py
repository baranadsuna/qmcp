# -*- coding: utf-8 -*-
"""0.3.1 fixes: private-layer leaks, silent data changes, buffer size, column types, bridge.

Run:  python-qgis-ltr.bat tests/fixes_031_test.py
"""
import json
import os
import socket
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))

from qgis.core import (QgsApplication, QgsCoordinateReferenceSystem, QgsDistanceArea, QgsFeature,  # noqa: E402
                       QgsGeometry, QgsPointXY, QgsProject, QgsVectorFileWriter, QgsVectorLayer)

app = QgsApplication([], False)
app.initQgis()
sys.path.append(os.path.join(QgsApplication.prefixPath(), "python", "plugins"))
from processing.core.Processing import Processing  # noqa: E402
Processing.initialize()

from qmcp.bridge import qmcp_bridge  # noqa: E402
from qmcp.core import privacy, server as server_mod, registry, tools  # noqa: E402

project = QgsProject.instance()
tmp = tempfile.mkdtemp(prefix="qmcp_fixes_")
asked, answer = [], [False]
tools._confirm = lambda title, text, details=None: (asked.append(details or ""), answer[0])[1]
ok = True


def check(name, cond, info=""):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name + ("  " + str(info) if info != "" else ""))


def call(name, args=None):
    asked.clear()
    r = registry.call_tool(name, args or {})
    text = r["content"][0].get("text", "")
    try:
        return r["isError"], json.loads(text)
    except ValueError:
        return r["isError"], text


def points(name, crs, xy, field, values):
    lyr = QgsVectorLayer("Point?crs=%s&field=%s" % (crs, field), name, "memory")
    feats = []
    for (x, y), v in zip(xy, values):
        f = QgsFeature(lyr.fields())
        f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(x, y)))
        f.setAttributes([v])
        feats.append(f)
    lyr.dataProvider().addFeatures(feats)
    lyr.updateExtents()
    project.addMapLayer(lyr)
    return lyr


TM = [(500000, 4215000), (500010, 4215000)]

# ---- permission: tools that change data directly
data = points("data", "EPSG:5253", TM, "n:integer", [1, 2])
gpkg = os.path.join(tmp, "t.gpkg")
opts = QgsVectorFileWriter.SaveVectorOptions()
opts.driverName = "GPKG"
QgsVectorFileWriter.writeAsVectorFormatV3(data, gpkg, project.transformContext(), opts)
project.addMapLayer(QgsVectorLayer(gpkg, "filelayer", "ogr"))


def stored():
    return QgsVectorLayer(gpkg, "again", "ogr").featureCount()


trunc = {"algorithm": "native:truncatetable", "parameters": {"INPUT": "filelayer"}}
err, d = call("run_algorithm", trunc)
check("truncate asks; declined keeps the data", err and len(asked) == 1 and "filelayer" in asked[0] and stored() == 2, asked)
answer[0] = True
err, d = call("run_algorithm", trunc)
check("truncate runs when allowed", not err and stored() == 0, d if err else "")
answer[0] = False
ids = {a.id() for a in QgsApplication.processingRegistry().algorithms()}
check("truncate and SQL ids exist in this QGIS", {"native:truncatetable", "gdal:executesql"} <= ids)

# ---- permission: remote addresses
for src in ("https://a.b/x", "PG:host=db.example.com dbname=x", r"\\server\share\a.gpkg", "//server/share/a.gpkg",
            "dbname='x' host=db port=5432", "file://server/a.gpkg", r"/vsizip/\\server\share\a.zip"):
    check("remote: " + src, tools._remote_values(src))
for src in (r"C:\data\a.gpkg", "/home/a/b.gpkg", "file:///C:/data/a.gpkg", "/vsizip/C:/a.zip/b.shp",
            '"n" > 5', "TEMPORARY_OUTPUT", "EPSG:5253"):
    check("local: " + src, not tools._remote_values(src))
err, d = call("add_layer", {"source": "PG:host=db.example.invalid dbname=x"})
check("database layer asks first", err and len(asked) == 1)

# ---- buffer: 5 m must be 5 m on the ground
da = QgsDistanceArea()
da.setEllipsoid("EPSG:7030")


def radius(d):
    lyr = project.mapLayer(d["output_layers"][0]["id"])
    da.setSourceCrs(lyr.crs(), project.transformContext())
    b = next(lyr.getFeatures()).geometry().boundingBox()
    y = b.center().y()
    return da.measureLine(QgsPointXY(b.xMinimum(), y), QgsPointXY(b.xMaximum(), y)) / 2


merc = points("merc", "EPSG:3857", [(3088000, 4590000)], "n:integer", [1])
deg = points("deg", "EPSG:4326", [(27.74, 38.09)], "n:integer", [1])
for epsg in ("EPSG:3857", "EPSG:5253"):
    project.setCrs(QgsCoordinateReferenceSystem(epsg))
    for name in ("merc", "deg", "data"):
        err, d = call("buffer", {"layer": name, "distance": 5})
        r = radius(d) if not err else 0
        check("5 m buffer of %s, project %s" % (name, epsg), abs(r - 5) < 0.05, "%.3f m, %s" % (r, d.get("crs")))
        if name == "data":
            check("  a correct CRS is kept", d["crs"] == "EPSG:5253" and "note" not in d)
err, d = call("layer_details", {"layer": "merc"})
check("layer_details warns about Web Mercator", "distance_warning" in d)
err, d = call("layer_details", {"layer": "data"})
check("layer_details does not warn about EPSG:5253", "distance_warning" not in d)

# ---- calculated columns


def column(expr, name, **kw):
    e, out = call("calculate_field", dict({"layer": "data", "field": name, "expression": expr}, **kw))
    return e, out, [None if e else tools._value(f[name]) for f in data.getFeatures()]


e, d, v = column('if("n"=1, 1, 2.5)', "mixed")
check("whole number first, decimal later", v == [1.0, 2.5] and d["field_type"] == "decimal", v)
e, d, v = column("to_int('5000000000')", "big")
check("whole numbers above 2 147 483 647", v == [5000000000] * 2, v if not e else d)
e, d, v = column("0.00042", "small")
check("small decimals are kept", v == [0.00042] * 2, v)
e, d, v = column("if(\"n\"=1, 7, 'x')", "text")
check("numbers and text give a text column", v == ["7", "x"], v)
e, d, v = column('"n" * 2', "whole")
check("whole numbers stay whole", d.get("field_type") == "integer" and v == [2, 4], v)
e, d, v = column("1.5", "n", filter='"n" = 1')
check("rounding in a whole-number column is reported", "rounded" in d, d)
call("undo")

# ---- without private layers cross-layer expressions work
err, d = call("field_stats", {"layer": "data", "expression": "aggregate('merc','count',\"n\")"})
check("aggregate works while nothing is private", not err, d)

# ---- private layers
secret = points("secret", "EPSG:5253", TM, "owner:string", ["Ayse-TEST", "Mehmet-TEST"])
privacy.set_private(secret, True)
AGG = "aggregate('secret','concatenate',\"owner\")"
HIDDEN = "aggregate('sec' || 'ret','concatenate',\"owner\")"
tries = [("field_stats", {"layer": "data", "expression": AGG}),
         ("field_stats", {"layer": "data", "expression": HIDDEN}),
         ("field_stats", {"layer": "data", "expression": "eval('1')"}),
         ("field_stats", {"layer": "data", "field": "n", "filter": AGG + " = 'x'"}),
         ("get_features", {"layer": "data", "filter": AGG + " like 'A%'"}),
         ("select_features", {"layer": "data", "expression": AGG + " like 'A%'"}),
         ("calculate_field", {"layer": "data", "field": "leak", "expression": AGG}),
         ("style_by_field", {"layer": "data", "field": AGG}),
         ("set_labels", {"layer": "data", "field": AGG}),
         ("run_algorithm", {"algorithm": "native:fieldcalculator", "parameters": {
             "INPUT": "data", "FIELD_NAME": "leak", "FIELD_TYPE": 2, "FORMULA": AGG}}),
         ("run_algorithm", {"algorithm": "native:refactorfields", "parameters": {
             "INPUT": "data", "FIELDS_MAPPING": [{"name": "a", "type": 10, "expression": AGG}]}}),
         ("run_algorithm", {"algorithm": "qgis:executesql", "parameters": {"INPUT_QUERY": "select * from secret"}}),
         ("run_algorithm", {"algorithm": "native:selectbylocation", "parameters": {
             "INPUT": "data", "PREDICATE": [0], "INTERSECT": "secret"}}),
         ("zoom_to", {"layer": "secret", "selected_only": True}),
         ("style_by_field", {"layer": "secret", "field": "\"owner\" like 'A%'"})]
class _NoMap:  # zoom_to must refuse before it touches the map
    def mapCanvas(self):  # noqa: N802
        return None


plain_iface = tools._iface
for name, args in tries:
    tools._iface = _NoMap if name == "zoom_to" else plain_iface
    err, d = call(name, args)
    check("private: %s refused %s" % (name, args.get("algorithm", "")), err and ("private" in str(d) or "cannot be used" in str(d))
          and "Ayse" not in str(d), str(d)[:60])
tools._iface = plain_iface
check("private: nothing was written", data.fields().indexFromName("leak") < 0)

same = [call("select_features", {"layer": "secret", "expression": "\"owner\" like '%s%%'" % x}) for x in ("Ayse", "Zzz")]
check("private: selection answers the same either way", same[0] == same[1] and not same[0][0], same[0][1])
err, d = call("list_layers")
row = [x for x in d["layers"] if x["name"] == "secret"][0]
check("private: no counts in the list", "features" not in row and "selected" not in row)
same = [call("buffer", {"layer": "secret", "distance": 2, "output_name": "b", "selected_only": True})
        for _ in (secret.selectAll(), secret.removeSelection())]
for _, d in same:
    d["output_layers"][0].pop("id")
check("private: buffer of a selection answers the same", same[0] == same[1], same[0])
same = [call("calculate_field", {"layer": "secret", "field": "f", "field_type": "text", "expression": "'x'",
                                 "filter": "\"owner\" like '%s%%'" % x}) for x in ("Zzz", "Ayse")]
for _, d in same:
    d.pop("new_field")
check("private: calculate answers the same", same[0] == same[1] and not same[0][0], same[0])
err, d = call("run_algorithm", {"algorithm": "native:joinattributesbylocation", "parameters": {
    "INPUT": "data", "JOIN": "secret", "PREDICATE": [0]}})
check("private: a join still works and is private", not err and d["output_layers"][0].get("private"), d)
err, d = call("field_stats", {"layer": "data", "expression": "\"n\" * 2"})
check("private: normal expressions still work", not err)

# ---- bridge: a tool call is not sent twice; a restarted QGIS is found again
runtime = os.path.join(tmp, "runtime.json")
qmcp_bridge.RUNTIME_FILE = runtime
got = []


def fake_qgis(listener, answers):
    """Accept connections; for each, answer hello and then ``answers`` requests before closing."""
    for n in answers:
        try:
            s, _ = listener.accept()
        except OSError:  # the test is over
            return
        r = s.makefile("rb")
        r.readline()
        s.sendall(b'{"ok": true}\n')
        for i in range(n + 1):
            line = r.readline()
            if not line:
                break
            got.append(json.loads(line))
            if i < n:
                s.sendall((json.dumps({"id": got[-1]["id"], "result": {}}) + "\n").encode())
        r.close()
        s.close()


def bridge_run(answers, messages):
    got.clear()
    listener = socket.create_server(("127.0.0.1", 0))
    with open(runtime, "w") as fh:
        json.dump({"port": listener.getsockname()[1], "token": "t"}, fh)
    threading.Thread(target=fake_qgis, args=(listener, answers), daemon=True).start()
    link = qmcp_bridge.Link("test")
    out = [link.request(m) for m in messages]
    link._close()
    listener.close()
    return out, link


out, _ = bridge_run([0, 1], [{"id": 1, "method": "tools/call"}])
check("lost tool call is sent once and reported", len(got) == 1 and out[0]["result"]["isError"]
      and "not known" in out[0]["result"]["content"][0]["text"], len(got))
out, _ = bridge_run([0, 1], [{"id": 1, "method": "tools/list"}])
check("a read-only list request is retried", len(got) == 2 and out[0] == {"id": 1, "result": {}})

a, b = socket.socketpair()
link = qmcp_bridge.Link("test")
link.sock, link.reader = a, a.makefile("rb")
link._drop_if_closed()
check("open connection is kept", link.sock is a)
b.close()
link._drop_if_closed()
check("connection closed by QGIS is dropped before the next call", link.sock is None)

# ---- two QGIS windows (in a private folder, so an open QGIS is not touched)
server_mod.HOME_DIR = tmp
server_mod.RUNTIME_FILE = runtime
os.remove(runtime)
one = server_mod.QMCPServer()
one.start()
os.remove(runtime)  # what the second window does when it closes
one._keep_runtime()
with open(runtime, encoding="utf-8") as fh:
    check("first window takes over again", json.load(fh)["port"] == one.port)
one.stop()
one._keep_runtime()
check("a stopped server leaves no runtime file", not os.path.exists(runtime))

print("ALL PASS" if ok else "SOME FAILED")
sys.stdout.flush()
project.clear()
os._exit(0 if ok else 1)

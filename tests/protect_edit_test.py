# -*- coding: utf-8 -*-
"""0.4.0: keys and files stay on this computer; drawing and editing; the report.

Run:  python-qgis-ltr.bat tests/protect_edit_test.py
All keys here are made up and put together at run time.
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))
FAKE = "FAKE" + "VALUE" + "12345"
os.environ["QMCP_TEST_VAR"] = FAKE

from qgis.core import (QgsApplication, QgsCoordinateReferenceSystem, QgsProject, QgsRasterLayer,  # noqa: E402
                       QgsVectorFileWriter, QgsVectorLayer)

app = QgsApplication([], True)
app.initQgis()
sys.path.append(os.path.join(QgsApplication.prefixPath(), "python", "plugins"))
from processing.core.Processing import Processing  # noqa: E402
Processing.initialize()

from qmcp.core import history, log, privacy, protect, settings, registry, tools  # noqa: E402
from qmcp.core.server import QMCPServer  # noqa: E402

project = QgsProject.instance()
project.setCrs(QgsCoordinateReferenceSystem("EPSG:5253"))
old_ask = settings.ask_before_changes()
settings.set_ask_before_changes(True)
tmp = os.path.realpath(tempfile.mkdtemp(prefix="qmcp_edit_"))
asked, answer = [], [False]
tools._confirm = lambda title, text, details=None: (asked.append((title, details or "")), answer[0])[1]
ok = True


def check(name, cond, info=""):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name + ("  " + str(info)[:300] if info != "" else ""))


def call(name, args=None):
    asked.clear()
    r = registry.call_tool(name, args or {})
    text = r["content"][0].get("text", "")
    try:
        return r["isError"], json.loads(text)
    except ValueError:
        return r["isError"], text


SQUARE = "POLYGON((500000 4215000,500020 4215000,500020 4215010,500000 4215010,500000 4215000))"

# ---- drawing
err, d = call("create_layer", {"name": "parks", "geometry": "polygon",
                               "fields": [{"name": "name", "type": "text"}, {"name": "floors", "type": "integer"}],
                               "features": [{"geometry_wkt": SQUARE, "attributes": {"name": "A", "floors": 2}}]})
parks = project.mapLayersByName("parks")[0]
check("create_layer draws a polygon", not err and parks.featureCount() == 1 and parks.crs().authid() == "EPSG:5253"
      and abs(d["features"][0]["area_m2"] - 200) < 1, d)
check("temporary layers never ask", not asked)
err, d = call("add_features", {"layer": "parks", "crs": "EPSG:4326", "features": [
    {"geometry_wkt": "POLYGON((27 38.06,27.0001 38.06,27.0001 38.0601,27 38.0601,27 38.06))"},
    {"geometry_wkt": "POLYGON((27 38.06,27.0001 38.06,27.0001 38.0601,27 38.0601,27 38.06))",
     "attributes": {"name": "C"}}]})
check("add_features converts longitude/latitude", not err and parks.featureCount() == 3
      and abs(next(f for f in parks.getFeatures() if f.id() == d["features"][0]["fid"]).geometry()
              .boundingBox().xMinimum() - 500000) < 1, d)
ids = [r["fid"] for r in d["features"]]
err, d = call("update_features", {"layer": "parks", "updates": [{"fid": ids[1], "geometry_wkt": SQUARE}]})
check("update_features replaces a geometry", not err and abs(d["features"][0]["area_m2"] - 200) < 1, d)
err, d = call("add_features", {"layer": "parks", "crs": "EPSG:4326", "features": [{"geometry_wkt": SQUARE}]})
check("meters given as degrees are refused", err and "not degrees" in str(d) and parks.featureCount() == 3, d)
for bad, why in (({"geometry_wkt": "POLYGON((27 38,28 38,28 39,27 38))"}, "degrees"),
                 ({"geometry_wkt": "POINT(500000 4215000)"}, "Polygon"),
                 ({"geometry_wkt": "POLYGON((0 0,900 900,900 0,0 900,0 0))"}, "not valid"),
                 ({"geometry_wkt": "nonsense"}, "WKT"),
                 ({"geometry_wkt": SQUARE, "attributes": {"height": 1}}, "No field"),
                 ({"geometry_wkt": SQUARE, "attributes": {"floors": 2.5}}, "whole numbers"),
                 ({"geometry_wkt": SQUARE, "attributes": {"floors": "two"}}, "does not fit"),
                 ("text", "object")):
    err, d = call("add_features", {"layer": "parks", "features": [{"geometry_wkt": SQUARE}, bad]})
    check("refused, nothing added: " + why, err and why in str(d) and parks.featureCount() == 3, d)

# ---- changing, deleting, undo
fid = ids[1]
err, d = call("update_features", {"layer": "parks", "updates": [
    {"fid": fid, "attributes": {"name": "Moved", "floors": 5}, "move_m": [10, -5]}]})
f = parks.getFeature(fid)
check("update_features changes values and moves by meters", not err and f["name"] == "Moved" and f["floors"] == 5
      and abs(f.geometry().boundingBox().xMinimum() - 500010) < 1e-6
      and abs(f.geometry().boundingBox().yMinimum() - 4214995) < 1e-6, d)
err, d = call("update_features", {"layer": "parks", "updates": [
    {"fid": fid, "attributes": {"name": "X"}}, {"fid": 9999, "attributes": {"name": "Y"}}]})
check("one unknown fid: nothing changes", err and parks.getFeature(fid)["name"] == "Moved", d)
err, d = call("delete_features", {"layer": "parks"})
check("delete without a target is refused", err and parks.featureCount() == 3)
err, d = call("delete_features", {"layer": "parks", "filter": "\"name\" = 'Moved'"})
check("delete by filter", not err and d["deleted"] == 1 and parks.featureCount() == 2, d)
call("undo")
back = [f for f in parks.getFeatures() if f["name"] == "Moved"]
check("undo brings the feature back", len(back) == 1 and back[0]["floors"] == 5)
call("undo")
back = [f for f in parks.getFeatures() if f["name"] == "C"]
check("the step before it can be undone too", len(back) == 1
      and abs(back[0].geometry().boundingBox().xMinimum() - 500000) < 1e-6,
      [f.attributes() for f in parks.getFeatures()])
call("undo")
call("undo")
check("undo of add_features", parks.featureCount() == 1)
call("undo")
check("undo of create_layer", not project.mapLayersByName("parks"))

# ---- moving in degrees and in Web Mercator is still meters
for epsg, wkt in (("EPSG:4326", "LINESTRING(27.74 38.09,27.741 38.09)"),
                  ("EPSG:3857", "LINESTRING(3088000 4590000,3088100 4590000)")):
    err, d = call("create_layer", {"name": "l" + epsg[5:], "geometry": "line", "crs": epsg,
                                   "features": [{"geometry_wkt": wkt}]})
    lyr = project.mapLayersByName("l" + epsg[5:])[0]
    one = next(lyr.getFeatures())
    call("update_features", {"layer": lyr.name(), "updates": [{"fid": one.id(), "move_m": [0, 100]}]})
    from qgis.core import QgsDistanceArea, QgsPointXY
    da = QgsDistanceArea()
    da.setSourceCrs(lyr.crs(), project.transformContext())
    da.setEllipsoid("EPSG:7030")
    a, b = one.geometry().asPolyline()[0], next(lyr.getFeatures()).geometry().asPolyline()[0]
    dist = da.measureLine(QgsPointXY(a), QgsPointXY(b))
    check("move 100 m in " + epsg, abs(dist - 100) < 0.2, "%.3f m" % dist)

# ---- a layer in a file: asks, writes, undoes
proj_dir = os.path.join(tmp, "project")
other_dir = os.path.join(tmp, "other")
os.makedirs(proj_dir)
os.makedirs(other_dir)
call("create_layer", {"name": "src", "geometry": "polygon", "fields": [{"name": "name"}],
                      "features": [{"geometry_wkt": SQUARE, "attributes": {"name": n}} for n in "abc"]})
opts = QgsVectorFileWriter.SaveVectorOptions()
opts.driverName = "GPKG"
inside, outside = os.path.join(proj_dir, "in.gpkg"), os.path.join(other_dir, "out.gpkg")
for p in (inside, outside):
    QgsVectorFileWriter.writeAsVectorFormatV3(project.mapLayersByName("src")[0], p, project.transformContext(), opts)
gp = QgsVectorLayer(inside, "gp", "ogr")
project.addMapLayer(gp)


def names():
    return sorted(f["name"] for f in QgsVectorLayer(inside, "x", "ogr").getFeatures())


err, d = call("delete_features", {"layer": "gp", "filter": "\"name\" = 'b'"})
check("file layer: asks; declined keeps the feature", err and len(asked) == 1 and names() == ["a", "b", "c"], asked)
answer[0] = True
err, d = call("add_features", {"layer": "gp", "features": [{"geometry_wkt": SQUARE, "attributes": {"name": "d"}}]})
check("file layer: feature is written", not err and names() == ["a", "b", "c", "d"], d)
err, d = call("update_features", {"layer": "gp", "updates": [{"fid": 1, "attributes": {"name": "z"}}]})
check("file layer: value is written", not err and names() == ["b", "c", "d", "z"], d)
err, d = call("delete_features", {"layer": "gp", "fids": [1, 2]})
check("file layer: features are deleted", not err and names() == ["c", "d"], d)
for want in (["b", "c", "d", "z"], ["a", "b", "c", "d"], ["a", "b", "c"]):
    call("undo")
    check("file layer: undo -> " + "".join(want), names() == want, names())
gp.startEditing()
err, d = call("add_features", {"layer": "gp", "features": [{"geometry_wkt": SQUARE}]})
check("a layer the user is editing is left alone", err and "editing" in str(d))
gp.rollBack()

# ---- keys: environment variables, personal variables, layer addresses
answer[0] = False
SAY = "env('QMCP_TEST_VAR')"
tries = [("field_stats", {"layer": "src", "expression": SAY}),
         ("field_stats", {"layer": "src", "expression": "eval('env(''QMCP_TEST_VAR'')')"}),
         ("field_stats", {"layer": "src", "expression": "@user_account_name"}),
         ("field_stats", {"layer": "src", "expression": "var('user_account_name')"}),
         ("field_stats", {"layer": "src", "expression": "layer_property('tiles','source')"}),
         ("get_features", {"layer": "src", "filter": SAY + " like 'F%'"}),
         ("select_features", {"layer": "src", "expression": SAY + " like 'F%'"}),
         ("calculate_field", {"layer": "src", "field": "leak", "expression": SAY}),
         ("delete_features", {"layer": "src", "filter": SAY + " like 'F%'"}),
         ("style_by_field", {"layer": "src", "field": SAY}),
         ("set_labels", {"layer": "src", "field": SAY})]
for form in (SAY, "env /* x */ ('QMCP_TEST_VAR')", "'--' || " + SAY + "\n"):
    tries.append(("run_algorithm", {"algorithm": "native:fieldcalculator", "parameters": {
        "INPUT": "src", "FIELD_NAME": "leak", "FIELD_TYPE": 2, "FORMULA": form}}))
for sql in ("select env('QMCP_TEST_VAR') as a", "select \"env\"('QMCP_TEST_VAR') as a",
            "select env/**/('QMCP_TEST_VAR') as a"):
    tries.append(("run_algorithm", {"algorithm": "qgis:executesql", "parameters": {"INPUT_QUERY": sql}}))
for name, args in tries:
    err, d = call(name, args)
    what = args.get("expression") or args.get("filter") or args.get("field") \
        or list(args["parameters"].values())[-1]
    check("no key through %s: %s" % (name, what.strip()), err and "cannot be used" in str(d) and FAKE not in str(d), d)
err, d = call("field_stats", {"layer": "src", "expression": "$area"})
check("normal expressions work", not err)

tiles = QgsRasterLayer("type=xyz&url=https://tiles.example.invalid/%7Bz%7D/%7Bx%7D/%7By%7D.png?key%3D" + FAKE
                       + "&zmax=19&zmin=0", "tiles", "wms")
project.addMapLayer(tiles)
err, d = call("layer_details", {"layer": "tiles"})
check("web layer: only the host is shared", not err and FAKE not in json.dumps(d)
      and "tiles.example.invalid" in d["source"], d["source"])
for text in ("https://a.b/x?key=" + FAKE, "https://a.b/x?a=1&apikey=" + FAKE + "&b=2", "url%3Fkey%3D" + FAKE + "%26b",
             "%26access_token%3D" + FAKE, "https://user:" + FAKE + "@a.b/x", "password='" + FAKE + "'",
             '{"api_key": "' + FAKE + '"}', "s" + "k-" + FAKE * 2, "gh" + "p_" + FAKE * 2, "Bear" + "er " + FAKE):
    check("cleaned: " + text.replace(FAKE, "KEY")[:40], FAKE not in protect.clean(text), protect.clean(text))
for text in ("key=value", "monkey=banana", '"floors" > 3', "tokenization", "Park 12"):
    check("left alone: " + text, protect.clean(text) == text)
home_file = os.path.join(os.path.expanduser("~"), "x", "a.gpkg")
check("home folder is shown as ~", protect.clean(json.dumps(home_file)).startswith('"~'), protect.clean(home_file))
check("~ from the AI app is understood", protect.expand_home({"a": ["~/x/a.gpkg"]})["a"][0].startswith(protect.HOME))

# ---- files
tools._approved_files.clear()
err, d = call("add_layer", {"source": inside})
check("unsaved project: every file asks", err and len(asked) == 1)
project.write(os.path.join(proj_dir, "p.qgz"))
err, d = call("add_layer", {"source": inside, "name": "in"})
check("file in the project folder never asks", not err and not asked, d)
err, d = call("add_layer", {"source": outside})
check("other file asks; declined is not opened", err and len(asked) == 1 and not project.mapLayersByName("out"), asked)
err, d = call("run_algorithm", {"algorithm": "native:centroids", "parameters": {"INPUT": outside}})
check("the same through run_algorithm", err and len(asked) == 1, asked)
err, d = call("add_layer", {"source": os.path.join(proj_dir, "..", "other", "out.gpkg")})
check("'..' does not get around it", err and len(asked) == 1)
err, d = call("add_layer", {"source": "<OGRVRTDataSource><OGRVRTLayer name='x'/></OGRVRTDataSource>"})
check("inline VRT asks", err and len(asked) == 1)
answer[0] = True
err, d = call("add_layer", {"source": outside, "name": "out"})
call("add_layer", {"source": outside, "name": "out2"})
check("an allowed file is asked for once", not err and not asked and len(project.mapLayersByName("out2")) == 1)
for name in (".env", "my.env", "server.pem", "credentials.csv", "api_keys.csv", "secrets.json", "qgis-auth.db"):
    p = os.path.join(proj_dir, name)
    with open(p, "w") as fh:
        fh.write("a,b\nx," + FAKE + "\n")
    for a in (("add_layer", {"source": p}), ("add_layer", {"source": "CSV:" + p}),
              ("run_algorithm", {"algorithm": "native:savefeatures", "parameters": {"INPUT": p}})):
        err, d = call(*a)
        check("never opened, even if the user would allow: %s (%s)" % (name, a[0]),
              err and "does not open" in str(d) and not asked, d)
for src in (os.path.join(proj_dir, "p.qgz"), "/vsizip/" + os.path.join(proj_dir, "p.qgz") + "/p.qgs"):
    err, d = call("add_layer", {"source": src})
    check("project file is not opened as data", err and "does not open" in str(d), d)
err, d = call("run_algorithm", {"algorithm": "native:exportlayersinformation", "parameters": {"LAYERS": ["tiles"]}})
check("layer addresses are not exported to a table", err and "cannot be used" in str(d), d)
privacy.set_private(gp, True)
err, d = call("add_layer", {"source": inside, "name": "again"})
check("file of a private layer comes in private", not err and d["added"].get("private"), d)
err, d = call("get_features", {"layer": "again"})
check("  and cannot be read", err and "private" in str(d))
err, d = call("run_algorithm", {"algorithm": "native:centroids", "parameters": {"INPUT": inside}})
check("  nor through run_algorithm", not err and d["output_layers"][0].get("private"), d)
err, d = call("add_features", {"layer": "gp", "features": [{"geometry_wkt": SQUARE}]})
check("private layers are not edited", err and "private" in str(d))

# ---- the report
log.clear()
server = QMCPServer()  # not started: no port, no runtime file
for n, a in (("list_layers", {}), ("add_layer", {"source": "https://a.invalid/x?key=" + FAKE}),
             ("buffer", {"layer": "<script>alert(1)</script>", "distance": 5})):
    answer[0] = False
    server.dispatch({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": n, "arguments": a}})
from qmcp.ui.panel import QMCPPanel  # noqa: E402
panel = QMCPPanel(server)
target = os.path.join(tmp, "report")
panel.write_report(target)
with open(target + ".html", encoding="utf-8") as fh:
    page = fh.read()
check("report lists every step", all(t in page for t in ("list_layers", "add_layer", "buffer", "EPSG:5253")))
check("report holds no key and no running script", FAKE not in page and "<script" not in page)
check("reading and changing steps are told apart", [r["changes"] for r in log.rows()] == [False, True, True])

settings.set_ask_before_changes(old_ask)
history.history().clear()
print("ALL PASS" if ok else "SOME FAILED")
sys.stdout.flush()
os._exit(0 if ok else 1)

# -*- coding: utf-8 -*-
"""0.2.0 tools: calculate_field, field_stats, style_by_field, set_labels and undo.

Run:  python-qgis-ltr.bat tests/features_test.py
Uses a memory layer and a real GeoPackage in a temp folder. The permission
dialog is replaced by a recorder.
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))

from qgis.core import (QgsApplication, QgsFeature, QgsGeometry, QgsProject,  # noqa: E402
                       QgsVectorFileWriter, QgsVectorLayer)

app = QgsApplication([], False)
app.initQgis()
sys.path.append(os.path.join(QgsApplication.prefixPath(), "python", "plugins"))
from processing.core.Processing import Processing  # noqa: E402
Processing.initialize()

from qmcp.core import history, settings, registry, tools  # noqa: E402

project = QgsProject.instance()
project.setCrs(project.crs().fromEpsgId(5253))


def square(x, y, s=10):
    return QgsGeometry.fromWkt("POLYGON((%d %d,%d %d,%d %d,%d %d,%d %d))" % (
        x, y, x + s, y, x + s, y + s, x, y + s, x, y))


def make_layer(name):
    lyr = QgsVectorLayer("Polygon?crs=EPSG:5253&field=name:string&field=type:string&field=floors:integer",
                         name, "memory")
    feats = []
    for i, (t, fl) in enumerate([("house", 2), ("house", 3), ("school", 4), ("shop", 1)]):
        f = QgsFeature(lyr.fields())
        f.setGeometry(square(500000 + i * 30, 4250000))
        f.setAttributes(["b%d" % i, t, fl])
        feats.append(f)
    lyr.dataProvider().addFeatures(feats)
    return lyr


bld = make_layer("buildings")
other = make_layer("other")
project.addMapLayer(bld)
project.addMapLayer(other)

asked = []
answer = [True]


def fake_confirm(title, text, details=None):
    asked.append(title)
    return answer[0]


tools._confirm = fake_confirm
old_ask = settings.ask_before_changes()
settings.set_ask_before_changes(True) if hasattr(settings, "set_ask_before_changes") else None
ok = True


def check(name, cond, info=""):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name + ("  " + str(info) if info else ""))


def call(name, args=None):
    asked.clear()
    r = registry.call_tool(name, args or {})
    text = r["content"][0].get("text", "")
    try:
        data = json.loads(text)
    except ValueError:
        data = text
    return r["isError"], data


def values(layer, field):
    return [f[field] for f in layer.getFeatures()]


# ---- calculate_field: new column, memory layer -> no question
err, d = call("calculate_field", {"layer": "buildings", "field": "area_m2", "expression": "$area"})
areas = values(bld, "area_m2")
check("new column added on memory layer without asking", not err and not asked and "area_m2" in bld.fields().names(), d)
check("$area is about 100 m2 per 10 m square", all(abs(a - 100) < 1 for a in areas), areas)
err, d = call("undo")
check("undo removes the new column", not err and "area_m2" not in bld.fields().names(), d)

# ---- overwrite an existing column, with filter
before = values(bld, "floors")
err, d = call("calculate_field", {"layer": "buildings", "field": "floors",
                                  "expression": '"floors" + 10', "filter": "\"type\" = 'house'"})
check("filter limits the update", values(bld, "floors") == [12, 13, 4, 1], values(bld, "floors"))
call("undo")
check("undo restores old values", values(bld, "floors") == before, values(bld, "floors"))

# ---- field_stats
err, d = call("field_stats", {"layer": "buildings", "field": "floors"})
check("numeric stats", not err and d["sum"] == 10 and d["mean"] == 2.5 and d["min"] == 1 and d["max"] == 4, d)
err, d = call("field_stats", {"layer": "buildings", "field": "type"})
check("text stats give most common", not err and d["most_common"][0] == {"value": "house", "count": 2}, d)
err, d = call("field_stats", {"layer": "buildings", "expression": "$area", "filter": "\"floors\" > 2"})
check("expression stats with filter", not err and d["count"] == 2, d)

# ---- style_by_field
start_type = bld.renderer().type()
err, d = call("style_by_field", {"layer": "buildings", "field": "type"})
check("categories by type", not err and bld.renderer().type() == "categorizedSymbol"
      and len(bld.renderer().categories()) == 3, d)
err, d = call("style_by_field", {"layer": "buildings", "field": "floors", "mode": "graduated",
                                 "classes": 3, "method": "equal", "color_ramp": "viridis"})
check("graduated by floors", not err and bld.renderer().type() == "graduatedSymbol"
      and len(bld.renderer().ranges()) == 3, d)
err, d = call("style_by_field", {"layer": "buildings", "field": "floors", "color_ramp": "nope"})
check("unknown ramp lists the ramps", err and "Available" in str(d))
call("undo")
check("undo goes back to categories", bld.renderer().type() == "categorizedSymbol", bld.renderer().type())
call("undo")
check("second undo goes back to the first style", bld.renderer().type() == start_type, bld.renderer().type())

# ---- labels
err, d = call("set_labels", {"layer": "buildings", "field": "name"})
check("labels on", not err and bld.labelsEnabled() and bld.labeling() is not None, d)
call("undo")
check("undo switches labels off", not bld.labelsEnabled())

# ---- rename / visibility / selection
call("rename_layer", {"layer": "buildings", "new_name": "B"})
call("undo")
check("undo rename", bld.name() == "buildings", bld.name())
call("set_visibility", {"layer": "buildings", "visible": False})
call("undo")
check("undo hide", project.layerTreeRoot().findLayer(bld.id()).itemVisibilityChecked())
bld.selectByIds([bld.allFeatureIds()[0]])
call("select_features", {"layer": "buildings", "expression": "\"floors\" > 1"})
call("undo")
check("undo selection", len(bld.selectedFeatureIds()) == 1, bld.selectedFeatureIds())

# ---- new layers and removed layers
n = len(project.mapLayers())
call("buffer", {"layer": "buildings", "distance": 5})
check("buffer adds a layer", len(project.mapLayers()) == n + 1)
call("undo")
check("undo removes the buffer layer", len(project.mapLayers()) == n)

order = [l.name() for l in project.layerTreeRoot().layerOrder()]
err, d = call("remove_layer", {"layer": "other"})
check("layer removed", not err and project.mapLayer(other.id()) is None, d)
err, d = call("undo")
back = project.mapLayer(other.id())
check("undo brings the removed layer back with its features",
      back is not None and back.featureCount() == 4 and project.layerTreeRoot().findLayer(other.id()) is not None, d)
check("and in the same place", [l.name() for l in project.layerTreeRoot().layerOrder()] == order,
      [l.name() for l in project.layerTreeRoot().layerOrder()])

# ---- file layer: asks, writes to the file, undo works on the file
tmp = tempfile.mkdtemp()
path = os.path.join(tmp, "blds.gpkg")
opts = QgsVectorFileWriter.SaveVectorOptions()
opts.driverName = "GPKG"
QgsVectorFileWriter.writeAsVectorFormatV3(bld, path, project.transformContext(), opts)
gp = QgsVectorLayer(path, "gpkg_buildings", "ogr")
project.addMapLayer(gp)
answer[0] = False
err, d = call("calculate_field", {"layer": "gpkg_buildings", "field": "h", "expression": '"floors" * 3'})
check("file layer asks first; declined changes nothing", err and asked and "h" not in gp.fields().names(), asked)
answer[0] = True
err, d = call("calculate_field", {"layer": "gpkg_buildings", "field": "h", "expression": '"floors" * 3'})
fresh = QgsVectorLayer(path, "check", "ogr")
check("allowed: column saved in the file", not err and sorted(values(fresh, "h")) == [3, 6, 9, 12],
      values(fresh, "h") if "h" in fresh.fields().names() else d)
del fresh
call("undo")
fresh = QgsVectorLayer(path, "check2", "ogr")
check("undo removes the column from the file", "h" not in fresh.fields().names(), fresh.fields().names())
del fresh

# ---- empty history
history.history().clear()
err, d = call("undo")
check("undo with nothing to undo is not an error", not err and d["undone"] is None, d)

if hasattr(settings, "set_ask_before_changes"):
    settings.set_ask_before_changes(old_ask)
print("ALL PASS" if ok else "SOME FAILED")
app.exitQgis()
sys.exit(0 if ok else 1)

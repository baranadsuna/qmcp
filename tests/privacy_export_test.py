# -*- coding: utf-8 -*-
"""0.3.0: private layers, background Processing tasks and export_map.

Run:  python-qgis-ltr.bat tests/privacy_export_test.py [folder to keep the exported map in]
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))

from qgis.core import (QgsApplication, QgsFeature, QgsGeometry, QgsProject,  # noqa: E402
                       QgsVectorLayer)

app = QgsApplication([], True)
app.initQgis()
sys.path.append(os.path.join(QgsApplication.prefixPath(), "python", "plugins"))
from processing.core.Processing import Processing  # noqa: E402
Processing.initialize()

from qgis.PyQt.QtGui import QImage  # noqa: E402

from qmcp.core import privacy, settings, registry, tools  # noqa: E402

project = QgsProject.instance()
project.setCrs(project.crs().fromEpsgId(5253))
asked = []
answer = [True]
tmp = tempfile.mkdtemp()
tools._confirm = lambda title, text, details=None: (asked.append(title), answer[0])[1]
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
        return r["isError"], json.loads(text)
    except ValueError:
        return r["isError"], text


def make(name, n=6):
    lyr = QgsVectorLayer("Polygon?crs=EPSG:5253&field=owner:string&field=value:integer", name, "memory")
    feats = []
    for i in range(n):
        f = QgsFeature(lyr.fields())
        x, y = 500000 + (i % 3) * 40, 4250000 + (i // 3) * 40
        f.setGeometry(QgsGeometry.fromWkt("POLYGON((%d %d,%d %d,%d %d,%d %d,%d %d))" % (
            x, y, x + 25, y, x + 25, y + 25, x, y + 25, x, y)))
        f.setAttributes(["Person %d" % i, 1000 * (i + 1)])
        feats.append(f)
    lyr.dataProvider().addFeatures(feats)
    project.addMapLayer(lyr)
    return lyr


parcels = make("parcels")
public = make("public")
privacy.set_private(parcels, True)

# ---- private layer: values stay hidden
err, d = call("get_features", {"layer": "parcels"})
check("private: get_features refused", err and "private" in str(d) and "Person" not in str(d))
err, d = call("field_stats", {"layer": "parcels", "field": "value"})
check("private: field_stats refused", err and "private" in str(d))
err, d = call("list_layers")
row = [x for x in d["layers"] if x["name"] == "parcels"][0]
check("private: still listed and marked", row.get("private") is True, row)
err, d = call("layer_details", {"layer": "parcels"})
check("private: no extent or source", "extent" not in d and "source" not in d and d.get("fields"), d)
err, d = call("style_by_field", {"layer": "parcels", "field": "owner"})
check("private: styling works but class values are hidden", not err and "Person" not in json.dumps(d), d)
err, d = call("get_features", {"layer": "public"})
check("normal layer still readable", not err and d["count_returned"] == 6)

# ---- results made from a private layer are private
err, d = call("buffer", {"layer": "parcels", "distance": 2})
out = project.mapLayer(d["output_layers"][0]["id"])
check("buffer of a private layer is private", privacy.is_private(out), d)
err, d = call("run_algorithm", {"algorithm": "qgis:basicstatisticsforfields",
                                "parameters": {"INPUT_LAYER": "parcels", "FIELD_NAME": "value"}})
check("statistics algorithm on a private layer shares no numbers",
      not err and "other_outputs" not in d and "21000" not in json.dumps(d) and "MEAN" not in json.dumps(d), d)
err, d = call("run_algorithm", {"algorithm": "native:centroids", "parameters": {"INPUT": "public"}})
check("normal layer gives a normal result", not err and not d["output_layers"][0].get("private"), d)

# ---- background task path and the old path give the same result
for bg in (True, False):
    from qgis.core import QgsSettings
    QgsSettings().setValue("qmcp/background_tasks", bg)
    err, d = call("buffer", {"layer": "public", "distance": 3, "output_name": "bg%s" % bg})
    lyr = project.mapLayer(d["output_layers"][0]["id"]) if not err else None
    check("buffer works with background_tasks=%s" % bg, lyr is not None and lyr.featureCount() == 6, d)
QgsSettings().remove("qmcp/background_tasks")
err, d = call("run_algorithm", {"algorithm": "native:buffer", "parameters": {"INPUT": "nope", "DISTANCE": 1}})
check("bad input gives a clear error", err and "native:buffer" in str(d), d)

# ---- export_map
keep = sys.argv[1] if len(sys.argv) > 1 else tmp
pdf = os.path.join(tmp, "map.pdf")
answer[0] = False
err, d = call("export_map", {"title": "Parcels", "path": pdf})
check("export asks; declined writes nothing", err and asked == ["Save a map file?"] and not os.path.exists(pdf))
answer[0] = True
n_layouts = len(project.layoutManager().layouts())
err, d = call("export_map", {"title": "Parcels and public land", "subtitle": "Test area, EPSG:5253", "path": pdf})
head = open(pdf, "rb").read(5) if os.path.exists(pdf) else b""
check("PDF written", not err and head == b"%PDF-" and os.path.getsize(pdf) > 5000, d)
check("layout added to the project", len(project.layoutManager().layouts()) == n_layouts + 1)
call("undo")
check("undo removes the layout, keeps the file", len(project.layoutManager().layouts()) == n_layouts
      and os.path.exists(pdf))
png = os.path.join(keep, "export_map_sample.png")
err, d = call("export_map", {"title": "Parcels and public land", "subtitle": "Test area, EPSG:5253",
                             "path": png, "dpi": 100, "keep_layout": False})
img = QImage(png)
check("PNG written at the page size (A4 landscape, 100 dpi)", not err and abs(img.width() - 1169) <= 2
      and abs(img.height() - 827) <= 2, (img.width(), img.height()))
err, d = call("export_map", {"title": "x", "path": os.path.join(tmp, "x.docx")})
check("wrong file type is refused", err and ".pdf" in str(d))

# ---- the mark is saved with the project (last: memory layers come back empty)
qgz = os.path.join(tmp, "p.qgz")
project.write(qgz)
project.clear()
project.read(qgz)
again = project.mapLayersByName("parcels")[0]
check("private mark survives save and reopen", privacy.is_private(again)
      and not privacy.is_private(project.mapLayersByName("public")[0]))

# ---- lock icon draws
from qmcp.ui.privacy_menu import lock_icon  # noqa: E402
check("lock icon draws", not lock_icon().pixmap(16, 16).toImage().isNull())

print("ALL PASS" if ok else "SOME FAILED")
app.exitQgis()
sys.exit(0 if ok else 1)

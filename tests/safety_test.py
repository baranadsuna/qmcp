# -*- coding: utf-8 -*-
"""QGIS must ask before web layers, internet tools and file writes; plain work never asks.

Run:  python-qgis-ltr.bat tests/safety_test.py
The permission dialog is replaced by a recorder that answers 'no' (or 'yes').
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))

from qgis.core import QgsApplication, QgsFeature, QgsGeometry, QgsProject, QgsVectorLayer  # noqa: E402

app = QgsApplication([], False)
app.initQgis()
sys.path.append(os.path.join(QgsApplication.prefixPath(), "python", "plugins"))
from processing.core.Processing import Processing  # noqa: E402
Processing.initialize()

from qmcp.core import registry, tools  # noqa: E402

layer = QgsVectorLayer("Point?crs=EPSG:5253&field=id:integer", "points", "memory")
f = QgsFeature(layer.fields())
f.setGeometry(QgsGeometry.fromWkt("POINT(500000 4250000)"))
f.setAttributes([1])
layer.dataProvider().addFeatures([f])
QgsProject.instance().addMapLayer(layer)

asked = []
answer = [False]


def fake_confirm(title, text, details=None):
    asked.append((title, details))
    return answer[0]


tools._confirm = fake_confirm
ok = True


def check(name, cond, info=""):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name + ("  " + info if info else ""))


def run(name, args):
    asked.clear()
    return registry.call_tool(name, args)


# plain work: no question
r = run("buffer", {"layer": "points", "distance": 5})
check("buffer never asks", not asked and not r["isError"])
r = run("run_algorithm", {"algorithm": "native:centroids", "parameters": {"INPUT": "points"}})
check("temporary output never asks", not asked and not r["isError"])

# web layer
r = run("add_layer", {"source": "https://tile.openstreetmap.org/{z}/{x}/{y}.png", "name": "OSM"})
check("web layer asks", len(asked) == 1 and "openstreetmap" in (asked[0][1] or ""))
check("declined web layer not added", r["isError"] and not QgsProject.instance().mapLayersByName("OSM"))

# internet tool
out = os.path.join(tempfile.mkdtemp(prefix="qmcp_safety_"), "x.txt")
r = run("run_algorithm", {"algorithm": "native:filedownloader",
                          "parameters": {"URL": "https://example.com/data?secret=1", "OUTPUT": out}})
check("download tool asks", len(asked) == 1 and "example.com" in asked[0][1], (asked[0][1] if asked else "").replace("\n", " | "))
check("declined download does not run", r["isError"] and not os.path.exists(out))

# file write
target = os.path.join(os.path.dirname(out), "centroids.gpkg")
r = run("run_algorithm", {"algorithm": "native:centroids",
                          "parameters": {"INPUT": "points", "OUTPUT": target}})
check("file write asks", len(asked) == 1 and "centroids.gpkg" in asked[0][1])
check("declined file not written", r["isError"] and not os.path.exists(target))

answer[0] = True
r = run("run_algorithm", {"algorithm": "native:centroids",
                          "parameters": {"INPUT": "points", "OUTPUT": target}})
check("allowed file is written", not r["isError"] and os.path.exists(target))
r = run("run_algorithm", {"algorithm": "native:centroids",
                          "parameters": {"INPUT": "points", "OUTPUT": target}})
check("overwrite is named in the question", asked and "replaced" in asked[0][1])

print("ALL PASS" if ok else "SOME FAILED")
QgsProject.instance().clear()
app.exitQgis()

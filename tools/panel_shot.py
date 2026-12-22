# -*- coding: utf-8 -*-
"""Render the QMCP panel (each tab and two intro frames) to PNG files.

Run:  python-qgis-ltr.bat tools/panel_shot.py <out_dir>
Activity rows come from real tool calls on an in-memory layer, not made up.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))
out_dir = sys.argv[1] if len(sys.argv) > 1 else HERE
os.makedirs(out_dir, exist_ok=True)

from qgis.core import QgsApplication, QgsFeature, QgsGeometry, QgsProject, QgsVectorLayer  # noqa: E402

app = QgsApplication([], True)
app.initQgis()
sys.path.append(os.path.join(QgsApplication.prefixPath(), "python", "plugins"))
from processing.core.Processing import Processing  # noqa: E402
Processing.initialize()

from qmcp.core.server import QMCPServer  # noqa: E402
from qmcp.ui.panel import QMCPPanel  # noqa: E402

layer = QgsVectorLayer("Polygon?crs=EPSG:4326&field=floors:integer", "buildings", "memory")
f = QgsFeature(layer.fields())
f.setGeometry(QgsGeometry.fromWkt("POLYGON((27.1428 38.4237,27.1429 38.4237,27.1429 38.4238,27.1428 38.4238,27.1428 38.4237))"))
f.setAttributes([3])
layer.dataProvider().addFeatures([f])
QgsProject.instance().addMapLayer(layer)

server = QMCPServer()
server.start()
panel = QMCPPanel(server)
panel.resize(430, 660)
panel.show()


def pump(n=40):
    import time
    end = time.time() + n * 0.015
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


pump()
panel.grab().save(os.path.join(out_dir, "panel_apps.png"))

for req in ({"name": "list_layers", "arguments": {}},
            {"name": "buffer", "arguments": {"layer": "buildings", "distance": 5}},
            {"name": "buffer", "arguments": {"layer": "roads", "distance": 5}}):
    server.dispatch({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": req})
pump(80)
panel.show_page(1)
pump()
panel.grab().save(os.path.join(out_dir, "panel_activity.png"))
panel.show_page(2)
pump()
panel.grab().save(os.path.join(out_dir, "panel_settings.png"))

panel.stack.setCurrentWidget(panel.splash)
for name, t, w in (("intro_1.png", 0.45, 0.0), ("intro_2.png", 1.0, 1.0)):
    panel.splash._t, panel.splash._word, panel.splash._out = t, w, 0.0
    panel.splash.update()
    pump()
    panel.grab().save(os.path.join(out_dir, name))

server.stop()
print("saved to", out_dir)
app.exitQgis()

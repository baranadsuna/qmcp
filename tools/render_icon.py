# -*- coding: utf-8 -*-
"""Render QMCP's icon.png (and an intro filmstrip for review) from ui/logo.py.

Run with QGIS Python:
    python-qgis-ltr.bat tools/render_icon.py [--strip out.png]
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")
sys.path.insert(0, SRC)

from qgis.core import QgsApplication  # noqa: E402
from qgis.PyQt.QtCore import QRectF, Qt  # noqa: E402
from qgis.PyQt.QtGui import QColor, QImage, QPainter  # noqa: E402

app = QgsApplication([], False)
app.initQgis()

from qmcp.ui.logo import paint_logo  # noqa: E402


def render(size, progress=1.0):
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    paint_logo(p, QRectF(0, 0, size, size), progress)
    p.end()
    return img


out_dir = os.path.join(SRC, "qmcp", "icons")
os.makedirs(out_dir, exist_ok=True)
render(256).save(os.path.join(out_dir, "icon.png"))
render(64).save(os.path.join(out_dir, "icon_64.png"))
print("icon written to", out_dir)

if "--strip" in sys.argv:
    target = sys.argv[sys.argv.index("--strip") + 1]
    frames = [0.1, 0.25, 0.4, 0.55, 0.7, 0.85, 1.0]
    cell = 180
    strip = QImage(cell * len(frames), cell, QImage.Format.Format_ARGB32)
    strip.fill(QColor("#FFFFFF"))
    p = QPainter(strip)
    for i, f in enumerate(frames):
        paint_logo(p, QRectF(i * cell + 20, 20, cell - 40, cell - 40), f)
    p.end()
    strip.save(target)
    print("strip written to", target)

app.exitQgis()

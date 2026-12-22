# -*- coding: utf-8 -*-
"""'Hide from AI apps' in the Layers panel's right-click menu, plus a lock
icon next to every private layer."""

from qgis.core import QgsProject
from qgis.PyQt.QtCore import QPointF, QRectF, Qt
from qgis.PyQt.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

try:  # Qt6 moved QAction to QtGui
    from qgis.PyQt.QtGui import QAction
except ImportError:
    from qgis.PyQt.QtWidgets import QAction

from ..core import privacy
from . import theme

TEXT = "Hide from AI apps (QMCP)"


def lock_icon(size=32):
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    s = size / 16.0
    pen = QPen(QColor(theme.GREEN_DARK), 1.6 * s)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    shackle = QPainterPath()
    shackle.moveTo(QPointF(5 * s, 7.5 * s))
    shackle.lineTo(QPointF(5 * s, 5.2 * s))
    shackle.arcTo(QRectF(5 * s, 2 * s, 6 * s, 6.4 * s), 180, -180)
    shackle.lineTo(QPointF(11 * s, 7.5 * s))
    p.drawPath(shackle)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(theme.GREEN))
    p.drawRoundedRect(QRectF(3 * s, 7 * s, 10 * s, 7.5 * s), 1.6 * s, 1.6 * s)
    p.setBrush(QColor("#FFFFFF"))
    p.drawEllipse(QPointF(8 * s, 10.4 * s), 1.2 * s, 1.2 * s)
    p.end()
    return QIcon(pm)


def _layer_types():
    from qgis.core import Qgis
    t = Qgis.LayerType
    return [t.Vector, t.Raster, t.Mesh, t.VectorTile, t.PointCloud]


class PrivacyMenu:
    def __init__(self, iface):
        self.iface = iface
        self.view = iface.layerTreeView()
        self.icon = lock_icon()
        self.actions = []
        self.marked = {}  # layer id -> node the indicator is on
        self.indicator = None
        try:
            from qgis.gui import QgsLayerTreeViewIndicator
            self.indicator = QgsLayerTreeViewIndicator(self.view)
            self.indicator.setIcon(self.icon)
            self.indicator.setToolTip("Private: QMCP does not share this layer's values or picture with AI apps")
        except Exception:
            self.indicator = None
        for layer_type in _layer_types():
            action = QAction(self.icon, TEXT, iface.mainWindow())
            action.setCheckable(True)
            action.toggled.connect(self._toggled)
            try:
                iface.addCustomActionForLayerType(action, "", layer_type, True)
            except (AttributeError, TypeError):
                continue  # this QGIS has no such layer type
            self.actions.append(action)
        self.view.currentLayerChanged.connect(self._sync)
        project = QgsProject.instance()
        project.readProject.connect(self.refresh)
        project.layersAdded.connect(self.refresh)
        project.layersRemoved.connect(self.refresh)
        self.refresh()

    def _sync(self, layer=None):
        layer = layer if layer is not None else self._current()
        on = privacy.is_private(layer)
        for a in self.actions:
            a.blockSignals(True)
            a.setChecked(on)
            a.blockSignals(False)

    def _current(self):
        layer = self.view.currentLayer()
        if layer is None:
            try:
                layer = self.iface.activeLayer()
            except Exception:
                layer = None
        return layer

    def _toggled(self, on):
        layer = self._current()
        if layer is None:
            return
        privacy.set_private(layer, on)
        QgsProject.instance().setDirty(True)
        self._sync(layer)
        self.refresh()

    def refresh(self, *_):
        if self.indicator is None:
            return
        root = QgsProject.instance().layerTreeRoot()
        for node in list(self.marked.values()):
            try:
                self.view.removeIndicator(node, self.indicator)
            except RuntimeError:
                continue  # the layer is already gone
        self.marked = {}
        for layer in privacy.private_layers():
            node = root.findLayer(layer.id())
            if node is not None:
                self.view.addIndicator(node, self.indicator)
                self.marked[layer.id()] = node

    def unload(self):
        project = QgsProject.instance()
        for sig in (project.readProject, project.layersAdded, project.layersRemoved):
            try:
                sig.disconnect(self.refresh)
            except (TypeError, RuntimeError):
                pass
        try:
            self.view.currentLayerChanged.disconnect(self._sync)
        except (TypeError, RuntimeError):
            pass
        for node in self.marked.values():
            try:
                self.view.removeIndicator(node, self.indicator)
            except RuntimeError:
                continue
        self.marked = {}
        for a in self.actions:
            self.iface.removeCustomActionForLayerType(a)
            a.deleteLater()
        self.actions = []

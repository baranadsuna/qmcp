# -*- coding: utf-8 -*-
"""Undo history for changes AI apps make through QMCP.

Each tool that changes something records one step: a short label and a
function that puts things back. Steps live only for this QGIS session.
"""

from qgis.PyQt.QtCore import QObject, pyqtSignal

MAX_STEPS = 30


class _History(QObject):
    changed = pyqtSignal()

    def __init__(self):
        super().__init__()
        self._steps = []

    def record(self, label, undo):
        self._steps.append((label, undo))
        del self._steps[:-MAX_STEPS]
        self.changed.emit()

    def can_undo(self):
        return bool(self._steps)

    def last_label(self):
        return self._steps[-1][0] if self._steps else None

    def labels(self):
        return [label for label, _ in reversed(self._steps)]

    def undo(self):
        """Undo the newest step. Returns its label, or None if there is none."""
        if not self._steps:
            return None
        label, fn = self._steps.pop()
        try:
            fn()
        finally:
            self.changed.emit()
        return label

    def clear(self):
        self._steps = []
        _fids.clear()
        self.changed.emit()


_fids = {}  # (layer id, old feature id) -> id after an undone delete put the feature back


def remember_fid(layer_id, old, new):
    if old != new:
        _fids[(layer_id, old)] = new


def current_fid(layer_id, fid):
    seen = set()
    while (layer_id, fid) in _fids and fid not in seen:
        seen.add(fid)
        fid = _fids[(layer_id, fid)]
    return fid


_INSTANCE = None


def history():
    global _INSTANCE
    if _INSTANCE is None:
        _INSTANCE = _History()
    return _INSTANCE


def record(label, undo):
    history().record(label, undo)


# ---------------------------------------------------------------- helpers

def _project():
    from qgis.core import QgsProject
    return QgsProject.instance()


def record_new_layers(label, layer_ids):
    """Undo = remove the layers a tool added (if they are still there)."""
    ids = [i for i in layer_ids if i]
    if not ids:
        return

    def undo():
        project = _project()
        for lid in ids:
            if project.mapLayer(lid) is not None:
                project.removeMapLayer(lid)
    record(label, undo)


def style_snapshot(layer):
    """Return a function that restores the layer's whole style as it is now."""
    from qgis.core import QgsMapLayerStyle
    style = QgsMapLayerStyle()
    style.readFromLayer(layer)
    opacity = layer.opacity()
    lid = layer.id()

    def restore():
        lyr = _project().mapLayer(lid)
        if lyr is None:
            return
        style.writeToLayer(lyr)
        lyr.setOpacity(opacity)
        lyr.triggerRepaint()
        try:
            from qgis.utils import iface
            if iface is not None:
                iface.layerTreeView().refreshLayerSymbology(lid)
        except Exception:
            pass
    return restore


def layer_by_id(lid):
    return _project().mapLayer(lid)

# -*- coding: utf-8 -*-
"""Private layers: their values and their picture are never shared with AI apps.

The mark is a custom property, so it is saved with the project. AI apps
still see that a private layer exists (name, type, column names) and may
run tools on it; layers made from a private layer are private too.
"""

import os

from qgis.core import QgsMapLayer, QgsProject

from . import protect

KEY = "qmcp/private"


def _marked(layer):
    return layer is not None and str(layer.customProperty(KEY, "")).lower() in ("1", "true", "yes")


def is_private(layer):
    """Marked by the user, or showing the columns of a marked layer through a join."""
    if _marked(layer):
        return True
    joins = layer.vectorJoins() if hasattr(layer, "vectorJoins") else ()
    return any(_marked(QgsProject.instance().mapLayer(j.joinLayerId())) for j in joins)


def set_private(layer, on):
    if on:
        layer.setCustomProperty(KEY, "true")
    else:
        layer.removeCustomProperty(KEY)


def private_layers():
    return [lyr for lyr in QgsProject.instance().mapLayers().values() if is_private(lyr)]


def private_ids_in(value):
    """Ids of private project layers referenced anywhere in a parameter value."""
    found = set()
    project = QgsProject.instance()
    files = {}
    for layer in private_layers():  # the file behind a private layer is private too
        path = protect.plain_path(layer.source())
        if layer.providerType() != "memory" and path and os.path.exists(path):
            files[path] = layer.id()

    def walk(v):
        if isinstance(v, QgsMapLayer):
            if is_private(v):
                found.add(v.id())
        elif isinstance(v, str):
            lyr = project.mapLayer(v)
            if lyr is None:
                hits = project.mapLayersByName(v)
                lyr = hits[0] if len(hits) == 1 else None
            if lyr is not None and is_private(lyr):
                found.add(lyr.id())
            if files and protect.local_paths(v):
                low = os.path.normcase(v)
                path = protect.plain_path(v)
                found.update(lid for p, lid in files.items() if p == path or p in low)
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, (list, tuple, set)):
            for x in v:
                walk(x)
        else:
            source = getattr(v, "source", None)  # QgsProcessingFeatureSourceDefinition
            if source is not None:
                try:
                    walk(source.staticValue())
                except Exception:
                    pass
    walk(value)
    return found


MESSAGE = ("'%s' is marked private in QMCP, so its values and its picture are not shared "
           "with AI apps. You can still run tools on it (results are private too). "
           "Only the user can remove the mark: right-click the layer > Hide from AI apps.")

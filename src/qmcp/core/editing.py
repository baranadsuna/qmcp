# -*- coding: utf-8 -*-
"""Drawing and editing tools: new layers, add, change and delete features."""

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsDistanceArea,
    QgsFeature,
    QgsField,
    QgsGeometry,
    QgsProject,
    QgsVectorDataProvider,
    QgsVectorLayer,
    QgsVectorLayerUtils,
    QgsWkbTypes,
)

from . import history, settings, tools
from .tools import ToolError

MAX_FEATURES = 2000
_GEOMETRIES = {"point": "Point", "line": "LineString", "polygon": "Polygon", "multipoint": "MultiPoint",
               "multiline": "MultiLineString", "multipolygon": "MultiPolygon", "table": "None"}


# ---------------------------------------------------------------- helpers

def _editable(ref, *capabilities):
    layer = tools.resolve_layer(ref, "vector")
    tools._guard_private(layer)
    if layer.isEditable():
        raise ToolError("The user is editing '%s' right now. Ask them to save or stop editing first." % layer.name())
    caps = layer.dataProvider().capabilities()
    for name in capabilities:
        cap = getattr(QgsVectorDataProvider.Capability, name)
        if not caps & cap:
            raise ToolError("'%s' cannot be changed this way (read-only source)." % layer.name())
    return layer


def _allowed(layer, what):
    if layer.providerType() == "memory" or not settings.ask_before_changes():
        return True
    where = layer.publicSource() if hasattr(layer, "publicSource") else layer.source()
    return tools._confirm("Change data in a file?",
                          "An AI app wants to %s in \u201c%s\u201d. This is saved into the layer's file. "
                          "You can undo it from QMCP." % (what, layer.name()), "File: " + where.split("|")[0])


def _crs(text):
    crs = QgsCoordinateReferenceSystem(str(text).strip())
    if not crs.isValid():
        raise ToolError("'%s' is not a known CRS. Use e.g. EPSG:5253 or EPSG:4326." % text)
    return crs


def _geometry(layer, wkt, crs):
    """WKT -> a valid geometry of the layer's type in the layer's CRS."""
    geom = QgsGeometry.fromWkt(str(wkt))
    if geom.isNull() or geom.isEmpty():
        raise ToolError("Not a valid WKT geometry: %s" % str(wkt)[:120])
    if geom.type() != layer.geometryType():
        raise ToolError("'%s' holds %s, but the geometry is %s." % (
            layer.name(), QgsWkbTypes.displayString(layer.wkbType()), QgsWkbTypes.displayString(geom.wkbType())))
    given = crs or layer.crs()
    box = geom.boundingBox()
    if given.isValid() and given.isGeographic() and (
            max(abs(box.xMinimum()), abs(box.xMaximum())) > 360 or max(abs(box.yMinimum()), abs(box.yMaximum())) > 90):
        raise ToolError("These coordinates are not degrees, but %s needs longitude latitude." % given.authid())
    if crs is not None and crs != layer.crs():
        try:
            geom.transform(QgsCoordinateTransform(crs, layer.crs(), QgsProject.instance()))
        except Exception as err:
            raise ToolError("The coordinates do not fit %s: %s" % (crs.authid(), err))
    elif crs is None and layer.crs().isValid() and not layer.crs().isGeographic():
        if max(abs(box.xMinimum()), abs(box.xMaximum())) <= 180 and max(abs(box.yMinimum()), abs(box.yMaximum())) <= 90:
            raise ToolError("These coordinates look like degrees, but '%s' uses %s. Give crs 'EPSG:4326' if they "
                            "are longitude/latitude." % (layer.name(), layer.crs().authid()))
    if not geom.isGeosValid():
        raise ToolError("The geometry is not valid (for example it crosses itself): %s" % str(wkt)[:120])
    parts = geom.coerceToType(layer.wkbType())
    if len(parts) != 1:
        raise ToolError("'%s' holds single-part features; add each part as its own feature." % layer.name())
    return parts[0]


def _attributes(layer, values):
    """{field name: value} -> {field index: value in the field's type}."""
    out = {}
    fields = layer.fields()
    for name, value in (values or {}).items():
        index = fields.indexFromName(name)
        if index < 0:
            raise ToolError("No field '%s' in '%s'. Fields: %s" % (
                name, layer.name(), ", ".join(f.name() for f in fields)))
        field = fields[index]
        if value is not None:
            if isinstance(value, float) and value != round(value) and tools._is_integer_field(field):
                raise ToolError("'%s' holds whole numbers, so %s does not fit." % (name, value))
            try:
                value = field.convertCompatible(value)
            except (ValueError, TypeError) as err:
                raise ToolError("Value for '%s' does not fit: %s" % (name, err))
        out[index] = value
    return out


def _new_features(layer, items, crs):
    if not isinstance(items, list) or not items:
        raise ToolError("features must be a list with at least one item.")
    if len(items) > MAX_FEATURES:
        raise ToolError("At most %d features per call." % MAX_FEATURES)
    has_geometry = layer.isSpatial()
    out = []
    for n, item in enumerate(items, 1):
        try:
            wkt = item.get("geometry_wkt")
            if has_geometry and not wkt:
                raise ToolError("geometry_wkt is required.")
            geom = _geometry(layer, wkt, crs) if has_geometry else QgsGeometry()
            out.append(QgsVectorLayerUtils.createFeature(layer, geom, _attributes(layer, item.get("attributes"))))
        except AttributeError:
            raise ToolError("Feature %d must be an object with geometry_wkt and attributes." % n)
        except ToolError as err:
            raise ToolError("Feature %d: %s Nothing was added." % (n, err))
    return out


def _insert(layer, features):
    """Add features through the provider and return them with their final ids, in order."""
    done, added = layer.dataProvider().addFeatures(features)
    if not done:
        ids = [f.id() for f in added if f.id() > 0]
        if ids and layer.providerType() == "memory":
            layer.dataProvider().deleteFeatures(ids)
        raise ToolError("The features could not be added: " + "; ".join(layer.dataProvider().errors()[-3:]))
    _changed(layer)
    return added


def _delete(layer, ids):
    if ids and not layer.dataProvider().deleteFeatures(ids):
        raise ToolError("The features could not be deleted: " + "; ".join(layer.dataProvider().errors()[-3:]))
    _changed(layer)


def _changed(layer):
    layer.dataProvider().clearErrors()
    layer.updateExtents()
    layer.triggerRepaint()


def _measured(layer, features):
    """Ids with the real size on the ground, so the AI app can check what it drew."""
    da = QgsDistanceArea()
    project = QgsProject.instance()
    da.setSourceCrs(layer.crs(), project.transformContext())
    da.setEllipsoid(project.ellipsoid() if project.ellipsoid() not in ("", "NONE") else "EPSG:7030")
    out = []
    for f in features[:200]:
        row = {"fid": f.id()}
        if layer.crs().isValid() and f.hasGeometry():
            kind = QgsWkbTypes.geometryDisplayString(f.geometry().type()).lower()
            if kind == "polygon":
                row["area_m2"] = round(da.measureArea(f.geometry()), 2)
            elif kind == "line":
                row["length_m"] = round(da.measureLength(f.geometry()), 2)
        out.append(row)
    return out


# ------------------------------------------------------------------ tools

def t_create_layer(args):
    name = (args.get("name") or "").strip()
    if not name:
        raise ToolError("name is required")
    kind = (args.get("geometry") or "").lower()
    if kind not in _GEOMETRIES:
        raise ToolError("geometry must be one of: " + ", ".join(_GEOMETRIES))
    project_crs = QgsProject.instance().crs()
    crs = _crs(args["crs"]) if args.get("crs") else (
        project_crs if project_crs.isValid() else _crs("EPSG:4326"))
    layer = QgsVectorLayer(_GEOMETRIES[kind], name, "memory")
    if kind != "table":
        layer.setCrs(crs)
    fields = []
    for item in args.get("fields") or []:
        ftype = str(item.get("type") or "text").lower()
        fname = str(item.get("name") or "").strip()
        if not fname or ftype not in tools._FIELD_KINDS:
            raise ToolError("Each field needs a name and a type (%s)." % ", ".join(tools._FIELD_KINDS))
        if fname.lower() in {f.name().lower() for f in fields}:
            raise ToolError("The field '%s' is given twice." % fname)
        fields.append(QgsField(fname, tools._field_type(ftype, True)))
    if fields:
        layer.dataProvider().addAttributes(fields)
        layer.updateFields()
    added = []
    if args.get("features"):
        fcrs = _crs(args["features_crs"]) if args.get("features_crs") else None
        added = _insert(layer, _new_features(layer, args["features"], fcrs))
    tools._add_to_project(layer)
    history.record_new_layers("Create layer " + name, [layer.id()])
    out = {"created": tools.layer_summary(layer),
           "note": "This is a temporary layer: it is lost when QGIS closes unless it is saved to a file "
                   "(native:savefeatures, or right-click > Make Permanent). Tell the user."}
    if added:
        out["features"] = _measured(layer, added)
    return out


def t_add_features(args):
    layer = _editable(args.get("layer"), "AddFeatures")
    features = _new_features(layer, args.get("features"), _crs(args["crs"]) if args.get("crs") else None)
    if not _allowed(layer, "add %d features" % len(features)):
        return tools._declined("adding features to a file")
    added = _insert(layer, features)
    lid, ids = layer.id(), [f.id() for f in added]

    def undo():
        lyr = history.layer_by_id(lid)
        if lyr is not None:
            _delete(lyr, [history.current_fid(lid, i) for i in ids])
    history.record("Add %d features to %s" % (len(ids), layer.name()), undo)
    return {"layer": layer.name(), "added": len(ids), "features": _measured(layer, added)}


def _moved(layer, geom, move):
    """Shift a geometry by meters east and north."""
    try:
        east, north = float(move[0]), float(move[1])
    except (TypeError, ValueError, IndexError, KeyError):
        raise ToolError("move_m must be [meters east, meters north], e.g. [10, 0]")
    crs, project = layer.crs(), QgsProject.instance()
    geom = QgsGeometry(geom)
    direct = tools._true_distances(layer, crs) and (not crs.isValid() or crs.mapUnits() == tools._meters_unit())
    if direct:
        geom.translate(east, north)
        return geom
    metric = tools._metric_crs_for(layer)
    geom.transform(QgsCoordinateTransform(crs, metric, project))
    geom.translate(east, north)
    geom.transform(QgsCoordinateTransform(metric, crs, project))
    return geom


def _apply(layer, changes):
    """Write {fid: (geometry or None, {index: value})} in one edit: all or nothing."""
    if not layer.startEditing():
        raise ToolError("'%s' cannot be edited (read-only source)." % layer.name())
    try:
        for fid, (geom, attrs) in changes.items():
            if geom is not None and not layer.changeGeometry(fid, geom):
                raise ToolError("The geometry of feature %s could not be changed." % fid)
            for index, value in attrs.items():
                if not layer.changeAttributeValue(fid, index, value):
                    # QGIS also says no when the value is already the same
                    if layer.getFeature(fid)[index] != value:
                        raise ToolError("A value of feature %s could not be changed." % fid)
        if not layer.commitChanges():
            raise ToolError("Saving the edits failed: " + "; ".join(layer.commitErrors()[:3]))
    except Exception:
        if layer.isEditable():
            layer.rollBack()
        raise
    _changed(layer)


def t_update_features(args):
    layer = _editable(args.get("layer"), "ChangeAttributeValues")
    items = args.get("updates")
    if not isinstance(items, list) or not items:
        raise ToolError("updates must be a list, e.g. [{\"fid\": 3, \"attributes\": {\"name\": \"Park\"}}]")
    if len(items) > MAX_FEATURES:
        raise ToolError("At most %d features per call." % MAX_FEATURES)
    crs = _crs(args["crs"]) if args.get("crs") else None
    new, old = {}, {}
    for item in items:
        try:
            fid = int(item["fid"])
        except (KeyError, TypeError, ValueError):
            raise ToolError("Every update needs a fid (get_features lists them). Nothing was changed.")
        if fid in new:
            raise ToolError("Feature %d is given twice. Nothing was changed." % fid)
        feat = layer.getFeature(fid)
        if not feat.isValid():
            raise ToolError("'%s' has no feature %d. Nothing was changed." % (layer.name(), fid))
        if item.get("geometry_wkt") and item.get("move_m"):
            raise ToolError("Give geometry_wkt or move_m, not both.")
        geom = None
        if item.get("geometry_wkt"):
            geom = _geometry(layer, item["geometry_wkt"], crs)
        elif item.get("move_m"):
            geom = _moved(layer, feat.geometry(), item["move_m"])
        attrs = _attributes(layer, item.get("attributes"))
        if geom is None and not attrs:
            raise ToolError("Feature %d: give attributes, geometry_wkt or move_m. Nothing was changed." % fid)
        new[fid] = (geom, attrs)
        old[fid] = (QgsGeometry(feat.geometry()) if geom is not None else None, {i: feat[i] for i in attrs})
    if not _allowed(layer, "change %d features" % len(new)):
        return tools._declined("changing features in a file")
    _apply(layer, new)
    lid = layer.id()

    def undo():
        lyr = history.layer_by_id(lid)
        if lyr is not None:
            _apply(lyr, {history.current_fid(lid, f): v for f, v in old.items()})
    history.record("Change %d features in %s" % (len(new), layer.name()), undo)
    return {"layer": layer.name(), "changed": len(new),
            "features": _measured(layer, [layer.getFeature(f) for f in new])}


def t_delete_features(args):
    layer = _editable(args.get("layer"), "DeleteFeatures")
    fids, flt = args.get("fids"), (args.get("filter") or "").strip()
    if sum(map(bool, (fids, flt, args.get("selected_only")))) != 1:
        raise ToolError("Give exactly one of: fids, filter, selected_only.")
    if fids:
        kept = [layer.getFeature(int(i)) for i in dict.fromkeys(fids)]
        missing = [i for i, f in zip(dict.fromkeys(fids), kept) if not f.isValid()]
        if missing:
            raise ToolError("'%s' has no feature %s. Nothing was deleted." % (
                layer.name(), ", ".join(map(str, missing[:10]))))
    else:
        kept = list(tools._features_for(layer, args))
    if not kept:
        raise ToolError("No features matched, nothing was deleted.")
    total = layer.featureCount()
    if not _allowed(layer, "delete %d of %d features" % (len(kept), total)):
        return tools._declined("deleting features from a file")
    kept = [QgsFeature(f) for f in kept]
    _delete(layer, [f.id() for f in kept])
    lid = layer.id()

    def undo():
        lyr = history.layer_by_id(lid)
        if lyr is None:
            return
        for before, after in zip(kept, _insert(lyr, [QgsFeature(f) for f in kept])):
            history.remember_fid(lid, before.id(), after.id())
    history.record("Delete %d features from %s" % (len(kept), layer.name()), undo)
    return {"layer": layer.name(), "deleted": len(kept), "features_left": layer.featureCount(),
            "note": "The user can undo this from QMCP, or you can call undo."}


# -------------------------------------------------------------- catalogue

_CRS_ARG = {"type": "string", "description": "CRS of the WKT coordinates, e.g. EPSG:4326 for longitude/latitude. "
                                             "Default: the layer's CRS."}
_FEATURES = {"type": "array", "maxItems": MAX_FEATURES, "items": {"type": "object", "properties": {
    "geometry_wkt": {"type": "string", "description": "e.g. POLYGON((x y, x y, x y, x y))"},
    "attributes": {"type": "object", "description": "Field name -> value."}}, "additionalProperties": False}}

TOOLS = [
    {
        "name": "create_layer", "handler": t_create_layer,
        "title": "Create a layer",
        "description": "Make a new empty temporary layer, or one with features you draw (WKT), and add it to the map. Use qgis_info for the current map view when the user says 'here'. Returns the real area or length of what was drawn. Can be undone.",
        "inputSchema": tools._schema({
            "name": {"type": "string"},
            "geometry": {"type": "string", "enum": list(_GEOMETRIES)},
            "crs": {"type": "string", "description": "Default: the project CRS."},
            "fields": {"type": "array", "items": {"type": "object", "properties": {
                "name": {"type": "string"}, "type": {"type": "string", "enum": list(tools._FIELD_KINDS)}},
                "required": ["name"], "additionalProperties": False}},
            "features": _FEATURES,
            "features_crs": _CRS_ARG,
        }, ["name", "geometry"]),
    },
    {
        "name": "add_features", "handler": t_add_features,
        "title": "Add features",
        "description": "Draw new features (WKT plus attribute values) into an existing vector layer. All or nothing. For layers stored in a file QGIS asks the user first. Can be undone.",
        "inputSchema": tools._schema({"layer": tools.LAYER, "features": _FEATURES, "crs": _CRS_ARG},
                                     ["layer", "features"]),
    },
    {
        "name": "update_features", "handler": t_update_features,
        "title": "Change features",
        "description": "Change attribute values, replace the geometry (WKT) or move features by meters east/north. Take the fid from get_features. All or nothing. For layers stored in a file QGIS asks the user first. Can be undone.",
        "inputSchema": tools._schema({
            "layer": tools.LAYER,
            "updates": {"type": "array", "maxItems": MAX_FEATURES, "items": {"type": "object", "properties": {
                "fid": {"type": "integer"},
                "attributes": {"type": "object", "description": "Field name -> new value."},
                "geometry_wkt": {"type": "string"},
                "move_m": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2,
                           "description": "[meters east, meters north]"}},
                "required": ["fid"], "additionalProperties": False}},
            "crs": _CRS_ARG,
        }, ["layer", "updates"]),
    },
    {
        "name": "delete_features", "handler": t_delete_features, "destructive": True,
        "title": "Delete features",
        "description": "Delete features by fid, by a QGIS expression filter, or the selected ones. For layers stored in a file QGIS asks the user first. Can be undone.",
        "inputSchema": tools._schema({
            "layer": tools.LAYER,
            "fids": {"type": "array", "items": {"type": "integer"}},
            "filter": {"type": "string", "description": "QGIS expression."},
            "selected_only": {"type": "boolean", "default": False},
        }, ["layer"]),
    },
]

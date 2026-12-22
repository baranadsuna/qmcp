# -*- coding: utf-8 -*-
"""Tools for tables, rasters, the order of the Layers panel and background jobs."""

from qgis.core import (
    QgsColorRampShader,
    QgsContrastEnhancement,
    QgsFeatureRequest,
    QgsHillshadeRenderer,
    QgsProject,
    QgsRasterBandStats,
    QgsRectangle,
    QgsSingleBandGrayRenderer,
    QgsSingleBandPseudoColorRenderer,
    QgsVectorLayerJoinInfo,
)
from qgis.PyQt.QtGui import QPainter

from . import history, jobs, privacy, tools
from .tools import ToolError


# ------------------------------------------------------------------- join

def _key(value):
    """The text QGIS compares when it joins two columns (12, 12.0 and "12" are equal)."""
    value = tools._value(value)
    if value is None or value == "":
        return None
    if isinstance(value, float) and value == int(value):
        value = int(value)
    return str(value)


def _loose(key):
    return key.strip().lower().lstrip("0")


def _keys(layer, field):
    request = QgsFeatureRequest().setSubsetOfAttributes([field], layer.fields())
    return [_key(f[field]) for f in layer.getFeatures(request)]


def _field(layer, name):
    names = [f.name() for f in layer.fields()]
    if name in names:
        return name
    same = [n for n in names if n.lower() == str(name or "").strip().lower()]
    if len(same) == 1:
        return same[0]
    raise ToolError("No field '%s' in '%s'. Fields: %s" % (name, layer.name(), ", ".join(names)))


def t_join_table(args):
    layer = tools.resolve_layer(args.get("layer"), "vector")
    table = tools.resolve_layer(args.get("table"), "vector")
    tools._guard_private(layer)
    tools._guard_private(table)
    if layer.id() == table.id():
        raise ToolError("layer and table must be two different layers.")
    if any(j.joinLayerId() == table.id() for j in layer.vectorJoins()):
        raise ToolError("'%s' is already joined to '%s'." % (table.name(), layer.name()))
    target, source = _field(layer, args.get("layer_field")), _field(table, args.get("table_field"))
    columns = [_field(table, n) for n in args.get("columns") or []] or \
              [f.name() for f in table.fields() if f.name() != source]
    columns = [c for c in columns if c != source]
    if not columns:
        raise ToolError("'%s' has no column to add." % table.name())

    here, there = _keys(layer, target), _keys(table, source)
    counts = {}
    for k in there:
        if k is not None:
            counts[k] = counts.get(k, 0) + 1
    matched = sum(1 for k in here if k in counts)
    missing = list(dict.fromkeys(k for k in here if k is not None and k not in counts))
    if not matched:
        hint = ""
        if {_loose(k) for k in missing} & {_loose(k) for k in counts}:
            hint = " Some values differ only by spaces, capitals or leading zeros."
        raise ToolError("No value of '%s' matches '%s', so nothing was joined.%s Examples: %s / %s" % (
            target, source, hint, ", ".join(missing[:5]), ", ".join(list(counts)[:5])))

    prefix = args.get("prefix")
    if prefix is None:
        taken = {f.name().lower() for f in layer.fields()}
        prefix = table.name() + "_" if any(c.lower() in taken for c in columns) else ""
    before = {f.name() for f in layer.fields()}
    info = QgsVectorLayerJoinInfo()
    info.setJoinLayer(table)
    info.setJoinFieldName(source)
    info.setTargetFieldName(target)
    info.setUsingMemoryCache(True)
    info.setPrefix(prefix)
    info.setJoinFieldNamesSubset(columns)
    if not layer.addJoin(info):
        raise ToolError("QGIS could not join '%s' to '%s'." % (table.name(), layer.name()))
    lid, tid = layer.id(), table.id()

    def undo():
        lyr = history.layer_by_id(lid)
        if lyr is not None:
            lyr.removeJoin(tid)
    history.record("Join %s to %s" % (table.name(), layer.name()), undo)
    out = {"layer": layer.name(), "new_columns": [f.name() for f in layer.fields() if f.name() not in before],
           "features_matched": matched, "features_without_match": len(here) - matched,
           "note": "The join lives in the project: both layers must stay in it. Use run_algorithm "
                   "native:savefeatures to write the result to a file."}
    if missing:
        out["unmatched_examples"] = missing[:10]
    double = [k for k, n in counts.items() if n > 1]
    if double:
        out["warning"] = "%d values are in the table more than once; only one row is used for each: %s" % (
            len(double), ", ".join(double[:5]))
    return out


# ----------------------------------------------------------------- raster

def _range(layer, band):
    """Value range without the outermost 2%, so a few odd cells do not spoil the colors."""
    provider = layer.dataProvider()
    low, high = provider.cumulativeCut(band, 0.02, 0.98, QgsRectangle(), 250000)
    if not low < high:
        stats = provider.bandStatistics(band, tools._enum(QgsRasterBandStats, "Stats", "All"), QgsRectangle(), 250000)
        low, high = stats.minimumValue, stats.maximumValue
    return low, high


def t_style_raster(args):
    layer = tools.resolve_layer(args.get("layer"), "raster")
    mode = (args.get("mode") or "colors").lower()
    if mode not in ("colors", "gray", "hillshade"):
        raise ToolError("mode must be colors, gray or hillshade")
    band = int(args.get("band") or 1)
    if not 1 <= band <= layer.bandCount():
        raise ToolError("'%s' has %d band(s)." % (layer.name(), layer.bandCount()))
    provider = layer.dataProvider()
    out = {"layer": layer.name(), "mode": mode, "band": band}
    if mode == "hillshade":
        renderer = QgsHillshadeRenderer(provider, band, float(args.get("azimuth", 315)), float(args.get("altitude", 45)))
        if layer.crs().isGeographic():
            renderer.setZFactor(1 / 111320.0)  # heights in meters on a grid in degrees
    else:
        low, high = args.get("min"), args.get("max")
        given = low is not None and high is not None
        if not given:
            auto = _range(layer, band)
            low = auto[0] if low is None else low
            high = auto[1] if high is None else high
        low, high = float(low), float(high)
        if not low < high:
            raise ToolError("min must be smaller than max." if given else
                            "'%s' has one single value or no data, so it cannot be colored by value." % layer.name())
        if mode == "gray":
            renderer = QgsSingleBandGrayRenderer(provider, band)
            stretch = QgsContrastEnhancement(provider.dataType(band))
            stretch.setMinimumValue(low)
            stretch.setMaximumValue(high)
            stretch.setContrastEnhancementAlgorithm(tools._enum(
                QgsContrastEnhancement, "ContrastEnhancementAlgorithm", "StretchToMinimumMaximum"))
            renderer.setContrastEnhancement(stretch)
        else:
            ramp_name = args.get("color_ramp") or "Viridis"
            ramp = tools._color_ramp(ramp_name, bool(args.get("reverse")))
            classes = args.get("classes")
            renderer = QgsSingleBandPseudoColorRenderer(provider, band)
            renderer.setClassificationMin(low)
            renderer.setClassificationMax(high)
            renderer.createShader(
                ramp,
                tools._enum(QgsColorRampShader, "Type", "Discrete" if classes else "Interpolated"),
                tools._enum(QgsColorRampShader, "ClassificationMode", "EqualInterval" if classes else "Continuous"),
                max(2, min(int(classes or 5), 20)))
            out["color_ramp"] = ramp_name
        if given or not privacy.is_private(layer):
            out["min"], out["max"] = low, high
            if not given:
                out["note"] = "The lowest and highest 2% of the cells get the end colors."
    restore = history.style_snapshot(layer)
    layer.setRenderer(renderer)
    if args.get("multiply") is not None:
        layer.setBlendMode(QPainter.CompositionMode.CompositionMode_Multiply if args["multiply"]
                           else QPainter.CompositionMode.CompositionMode_SourceOver)
    tools._refresh(layer)
    history.record("Style " + layer.name(), restore)
    return out


# ------------------------------------------------------------ layer panel

def t_arrange_layers(args):
    refs = args.get("layers")
    if not isinstance(refs, list) or not refs:
        raise ToolError("layers must be a list of layer names, in the order you want (top first).")
    root = QgsProject.instance().layerTreeRoot()

    def node_of(ref):
        layer = tools.resolve_layer(ref)
        node = root.findLayer(layer.id())
        if node is None:
            raise ToolError("'%s' is not in the Layers panel." % layer.name())
        return node
    nodes = [node_of(r) for r in refs]
    ids = [n.layerId() for n in nodes]
    if len(set(ids)) != len(ids):
        raise ToolError("A layer is given twice.")
    position = (args.get("position") or "top").lower()
    if position not in ("top", "bottom", "above", "below"):
        raise ToolError("position must be top, bottom, above or below")
    anchor = None
    if position in ("above", "below"):
        if not args.get("reference"):
            raise ToolError("Give reference: the layer to put them above or below.")
        anchor = node_of(args["reference"])
        if anchor.layerId() in ids:
            raise ToolError("reference cannot be one of the moved layers.")

    group_name, created = args.get("group"), None
    if anchor is not None:
        target = anchor.parent()
        if group_name is not None and group_name != ("" if target is root else target.name()):
            raise ToolError("The reference layer is not in that group.")
    elif group_name is None:
        target = None  # each layer stays in its own group
    elif group_name.strip() == "":
        target = root
    else:
        target = root.findGroup(group_name.strip())
        if target is None:
            created = target = root.insertGroup(0, group_name.strip())

    moved = []
    for i, node in enumerate(nodes):
        parent = node.parent()
        to = target if target is not None else parent
        moved.append((node.layerId(), parent, parent.children().index(node)))
        if position == "bottom":
            at = len(to.children())
        elif position == "above":
            at = to.children().index(anchor)
        elif position == "below":
            at = to.children().index(anchor) + 1 + i
        else:
            at = sum(1 for lid, _, _ in moved[:-1] if root.findLayer(lid).parent() is to)
        to.insertChildNode(at, node.clone())
        parent.removeChildNode(node)

    def undo():
        from qgis.PyQt import sip
        for lid, parent, index in reversed(moved):
            node = root.findLayer(lid)
            if node is None:
                continue
            home = root if sip.isdeleted(parent) else parent
            copy = node.clone()
            node.parent().removeChildNode(node)
            home.insertChildNode(min(index, len(home.children())), copy)
        if created is not None and not sip.isdeleted(created) and not created.children():
            created.parent().removeChildNode(created)
    history.record("Arrange %d layers" % len(ids), undo)
    return {"layers_panel": _tree(root)}


def _tree(group):
    out = []
    for node in group.children():
        if hasattr(node, "layerId"):
            out.append(node.name())
        else:
            out.append({"group": node.name(), "layers": _tree(node)})
    return out


# ------------------------------------------------------------------- jobs

def _job(args):
    job = jobs.get(args.get("job_id"))
    if job is None:
        raise ToolError("No job '%s'. Jobs: %s" % (
            args.get("job_id"), ", ".join(j.id for j in jobs.all_jobs()) or "none"))
    return job


def t_check_job(args):
    if not args.get("job_id"):
        return {"jobs": [{k: v for k, v in j.info().items() if k != "result"} for j in jobs.all_jobs()]}
    job = _job(args)
    seconds = max(0, min(float(args.get("wait_seconds") or 0), 45))
    if seconds:
        jobs.wait(job, seconds)
    return job.info()


def t_cancel_job(args):
    job = _job(args)
    if job.state == "running":
        job.feedback.cancel()
        jobs.wait(job, 5)
    return job.info()


# -------------------------------------------------------------- catalogue

TOOLS = [
    {
        "name": "join_table", "handler": t_join_table,
        "title": "Join a table",
        "description": "Add the columns of a table (Excel, CSV, any layer) to a layer by a common column, e.g. population by neighbourhood code. Open the table with add_layer first. Reports how many features matched. Can be undone.",
        "inputSchema": tools._schema({
            "layer": tools.LAYER,
            "table": {"type": "string", "description": "Name or id of the table in the project."},
            "layer_field": {"type": "string", "description": "Common column in the layer."},
            "table_field": {"type": "string", "description": "Common column in the table."},
            "columns": {"type": "array", "items": {"type": "string"}, "description": "Only these columns; default all."},
            "prefix": {"type": "string", "description": "Put before the new column names. Default: none, or the table name if names clash."},
        }, ["layer", "table", "layer_field", "table_field"]),
    },
    {
        "name": "style_raster", "handler": t_style_raster,
        "title": "Style a raster",
        "description": "Color a raster by value (elevation, slope, heatmap...), show it in gray, or as a hillshade. multiply=true lets the layers below show through, e.g. colors over a hillshade. For slope or aspect run native:slope or native:aspect first. Can be undone.",
        "inputSchema": tools._schema({
            "layer": tools.LAYER,
            "mode": {"type": "string", "enum": ["colors", "gray", "hillshade"], "default": "colors"},
            "band": {"type": "integer", "default": 1},
            "color_ramp": {"type": "string", "description": "e.g. Viridis, Spectral, YlOrRd, RdYlGn. Default Viridis."},
            "reverse": {"type": "boolean", "default": False},
            "classes": {"type": "integer", "minimum": 2, "maximum": 20, "description": "Equal steps instead of smooth colors."},
            "min": {"type": "number"},
            "max": {"type": "number"},
            "azimuth": {"type": "number", "default": 315, "description": "Hillshade light direction."},
            "altitude": {"type": "number", "default": 45, "description": "Hillshade light height."},
            "multiply": {"type": "boolean"},
        }, ["layer"]),
    },
    {
        "name": "arrange_layers", "handler": t_arrange_layers,
        "title": "Group and order layers",
        "description": "Move layers in the Layers panel: into a group (made if it does not exist; \"\" = out of any group), to the top or bottom, or above/below another layer. Can be undone.",
        "inputSchema": tools._schema({
            "layers": {"type": "array", "items": {"type": "string"}, "description": "Layer names, top first."},
            "group": {"type": "string"},
            "position": {"type": "string", "enum": ["top", "bottom", "above", "below"], "default": "top"},
            "reference": {"type": "string", "description": "The layer for above/below."},
        }, ["layers"]),
    },
    {
        "name": "check_job", "handler": t_check_job, "read_only": True,
        "title": "Check a background job",
        "description": "State, percent and result of a tool started with run_algorithm background=true. wait_seconds waits for it to finish. Without job_id: all jobs.",
        "inputSchema": tools._schema({
            "job_id": {"type": "string"},
            "wait_seconds": {"type": "number", "default": 0, "minimum": 0, "maximum": 45},
        }),
    },
    {
        "name": "cancel_job", "handler": t_cancel_job,
        "title": "Cancel a background job",
        "description": "Stop a tool started with run_algorithm background=true.",
        "inputSchema": tools._schema({"job_id": {"type": "string"}}, ["job_id"]),
    },
]

# -*- coding: utf-8 -*-
"""The QGIS tools QMCP offers to AI apps.

Every tool runs on QGIS's main thread (the server calls them from Qt's event
loop), takes a dict of JSON arguments and returns either a JSON-able value or
a ``ToolResult`` with ready MCP content blocks.
"""

import base64
import contextlib
import io
import math
import os
import re
import traceback

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsExpression,
    QgsFeatureRequest,
    QgsMapLayer,
    QgsMapRendererParallelJob,
    QgsMapSettings,
    QgsProcessingContext,
    QgsProcessingFeatureSourceDefinition,
    QgsProcessingFeedback,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsUnitTypes,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.PyQt.QtCore import QBuffer, QByteArray, QIODevice, QSize
from qgis.PyQt.QtGui import QColor

from . import history, jobs, privacy, protect, settings


class ToolError(Exception):
    """A problem the AI should read and fix (bad layer name, bad argument)."""


class ToolResult:
    def __init__(self, content, is_error=False):
        self.content = content
        self.is_error = is_error


# --------------------------------------------------------------------------
# helpers

def _meters_unit():
    return Qgis.DistanceUnit.Meters


def _unit_name(unit):
    try:
        return QgsUnitTypes.toString(unit)
    except Exception:  # pragma: no cover - defensive
        return str(unit)


def _layer_kind(layer):
    if isinstance(layer, QgsVectorLayer):
        return "vector"
    if isinstance(layer, QgsRasterLayer):
        return "raster"
    return layer.__class__.__name__.replace("Qgs", "").replace("Layer", "").lower() or "layer"


def _geom_name(layer):
    try:
        return QgsWkbTypes.displayString(layer.wkbType())
    except Exception:
        return ""


def _layers():
    return list(QgsProject.instance().mapLayers().values())


def resolve_layer(ref, kind=None):
    """Find a layer by id, exact name, case-insensitive name or unique part."""
    if ref is None or str(ref).strip() == "":
        raise ToolError("A layer is required. Call list_layers to see the names.")
    ref = str(ref).strip()
    project = QgsProject.instance()
    layer = project.mapLayer(ref)
    if layer is None:
        exact = project.mapLayersByName(ref)
        if exact:
            layer = exact[0]
    if layer is None:
        low = ref.lower()
        same = [lyr for lyr in _layers() if lyr.name().lower() == low]
        part = [lyr for lyr in _layers() if low in lyr.name().lower()]
        if same:
            layer = same[0]
        elif len(part) == 1:
            layer = part[0]
        elif len(part) > 1:
            raise ToolError("'%s' matches several layers: %s. Use the exact name or id."
                            % (ref, ", ".join(sorted(lyr.name() for lyr in part))))
    if layer is None:
        names = ", ".join(sorted(lyr.name() for lyr in _layers())) or "(the project has no layers)"
        raise ToolError("No layer called '%s'. Layers in the project: %s" % (ref, names))
    if kind == "vector" and not isinstance(layer, QgsVectorLayer):
        raise ToolError("'%s' is not a vector layer." % layer.name())
    if kind == "raster" and not isinstance(layer, QgsRasterLayer):
        raise ToolError("'%s' is not a raster layer." % layer.name())
    return layer


def _extent_dict(rect, crs=None):
    if rect is None or rect.isNull():
        return None
    out = {"xmin": rect.xMinimum(), "ymin": rect.yMinimum(),
           "xmax": rect.xMaximum(), "ymax": rect.yMaximum()}
    if crs is not None:
        out["crs"] = crs.authid()
    return out


def _value(v):
    """Make attribute values JSON friendly."""
    if v is None:
        return None
    try:
        from qgis.PyQt.QtCore import QDate, QDateTime, QTime, QVariant
        if isinstance(v, QVariant):
            v = None if v.isNull() else v.value()
        if isinstance(v, (QDate, QDateTime, QTime)):
            return v.toString("yyyy-MM-dd HH:mm:ss") if isinstance(v, QDateTime) else v.toString()
    except Exception:
        pass
    if isinstance(v, (int, float, str, bool)):
        if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
            return None
        return v
    if isinstance(v, (list, tuple)):
        return [_value(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _value(x) for k, x in v.items()}
    try:
        if v.isNull():
            return None
    except Exception:
        pass
    return str(v)


def layer_summary(layer):
    info = {
        "id": layer.id(),
        "name": layer.name(),
        "type": _layer_kind(layer),
        "crs": layer.crs().authid(),
        "provider": layer.providerType() if layer.dataProvider() else "",
    }
    node = QgsProject.instance().layerTreeRoot().findLayer(layer.id())
    if node is not None:
        info["visible"] = node.isVisible()
        group = node.parent()
        if group is not None and group.parent() is not None:
            info["group"] = group.name()
    if privacy.is_private(layer):
        info["private"] = True
    if isinstance(layer, QgsVectorLayer):
        info["geometry"] = _geom_name(layer)
        if not privacy.is_private(layer):  # a count answers questions about hidden values
            info["features"] = layer.featureCount()
            info["selected"] = layer.selectedFeatureCount()
    elif isinstance(layer, QgsRasterLayer):
        info["bands"] = layer.bandCount()
        info["size"] = [layer.width(), layer.height()]
    return info


def _add_to_project(layer, name=None):
    if name:
        layer.setName(name)
    QgsProject.instance().addMapLayer(layer)
    return layer


class _Feedback(QgsProcessingFeedback):
    def __init__(self):
        super().__init__()
        self.messages = []

    def reportError(self, error, fatalError=False):  # noqa: N802,N803
        self.messages.append("ERROR: " + str(error))
        super().reportError(error, fatalError)

    def pushWarning(self, warning):  # noqa: N802
        self.messages.append("WARNING: " + str(warning))
        super().pushWarning(warning)


def _iface():
    from qgis.utils import iface
    return iface


def _confirm(title, text, details=None):
    from ..ui.dialogs import ask_permission
    return ask_permission(title, text, details)


def _record_selection(layer):
    old, lid = list(layer.selectedFeatureIds()), layer.id()

    def undo():
        lyr = history.layer_by_id(lid)
        if lyr is not None:
            lyr.selectByIds(old)
    history.record("Select in " + layer.name(), undo)


# Steps that could send data out of QGIS or change files on disk are always
# shown to the user first (data in a layer could carry instructions that
# trick an AI app into such a step).
# Expression functions that can read a layer other than the one they run on.
_CROSS_LAYER_FUNCTIONS = {
    "aggregate", "relation_aggregate", "get_feature", "get_feature_by_id", "eval", "eval_template",
    "layer_property", "load_layer", "decode_uri", "represent_value", "represent_attributes",
    "raster_value", "raster_statistic", "raster_attributes", "overlay_contains", "overlay_crosses",
    "overlay_disjoint", "overlay_equals", "overlay_intersects", "overlay_nearest",
    "overlay_touches", "overlay_within"}
_CROSS_LAYER_WORDS = re.compile(r"\b(%s)\b" % "|".join(sorted(_CROSS_LAYER_FUNCTIONS)), re.I)


def _cross_layer_error(names):
    return ToolError("The project has private layers, so expressions that can read other layers (%s) are "
                     "not available to AI apps. Do not try to get around that. The user can "
                     "remove the mark: right-click the layer > Hide from AI apps." % ", ".join(sorted(names)))


def _forbidden_error(names):
    return ToolError("%s cannot be used by AI apps: it could read keys, files or personal details on "
                     "this computer. Do not try to get around that." % ", ".join(sorted(names)))


def _guard_expression(text, layer=None):
    """Refuse an expression that could read keys or files on this computer, or
    carry a private layer's values into a readable result."""
    bad = protect.forbidden_in_expression(text)
    if bad:
        raise _forbidden_error(bad)
    if not privacy.private_layers() or (layer is not None and privacy.is_private(layer)):
        return
    used = {str(f).lower() for f in QgsExpression(text).referencedFunctions()} & _CROSS_LAYER_FUNCTIONS
    if used:
        raise _cross_layer_error(used)


def _guard_algorithm(alg, params, private):
    """The same for a Processing run: expressions, SQL and tools that change a readable layer."""
    used, bad = set(), set()

    def walk(v):
        if isinstance(v, str):
            bad.update(protect.forbidden_in_text(v))
            used.update(w.lower() for w in _CROSS_LAYER_WORDS.findall(v))
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)
    walk(params)
    if alg.id() == "native:exportlayersinformation":  # a table of layer addresses
        bad.add(alg.id())
    if bad:
        raise _forbidden_error(bad)
    if not privacy.private_layers():
        return
    if used:
        raise _cross_layer_error(used)
    if alg.id() == "qgis:executesql":
        raise _cross_layer_error({"SQL"})
    if private and not any(p.isDestination() for p in alg.parameterDefinitions()):
        for v in params.values():
            lyr = QgsProject.instance().mapLayer(v) if isinstance(v, str) else None
            if lyr is not None and not privacy.is_private(lyr):
                raise ToolError("%s would put information from a private layer into '%s', which AI apps can "
                                "read. Use a tool that makes a new layer instead." % (alg.id(), lyr.name()))


def _guard_private(layer):
    if privacy.is_private(layer):
        raise ToolError(privacy.MESSAGE % layer.name())


NETWORK_ALGORITHMS = {"native:filedownloader", "native:httprequest", "native:openurl",
                      "native:downloadvectortiles", "native:batchnominatimgeocoder",
                      "native:importintopostgis", "native:postgisexecutesql",
                      "qgis:postgisexecuteandloadsql",
                      "gdal:importvectorintopostgisdatabaseavailableconnections",
                      "gdal:importvectorintopostgisdatabasenewconnection"}
# Tools that change existing data, files or a database directly, without an
# output parameter that would show it. QMCP cannot undo them.
MODIFYING_ALGORITHMS = {
    "native:truncatetable", "native:importintopostgis", "native:postgisexecutesql",
    "qgis:postgisexecuteandloadsql", "native:spatialiteexecutesql",
    "native:spatialiteexecutesqlregistered", "qgis:importintospatialite", "gdal:executesql",
    "gdal:importvectorintopostgisdatabaseavailableconnections",
    "gdal:importvectorintopostgisdatabasenewconnection", "gdal:assignprojection",
    "gdal:extractprojection", "gdal:overviews", "gdal:rasterize_over",
    "gdal:rasterize_over_fixed_value", "native:zonalstatistics", "native:alignrasters",
    "native:atlaslayouttoimage", "native:atlaslayouttomultiplepdf", "native:createdirectory",
    "native:createattributeindex", "native:createspatialindex",
    "native:definecurrentprojection", "qgis:definecurrentprojection",
    "native:repairshapefile", "native:uploadgpsdata"}
# Processing tools whose parameters are Python code.
PYTHON_ALGORITHMS = {"qgis:advancedpythonfieldcalculator": ("GLOBAL", "FORMULA"),
                     "gdal:rastercalculator": ("FORMULA",)}  # gdal_calc runs its formula as Python
_FORMULA_WORDS = {"abs", "absolute", "arccos", "arcsin", "arctan", "arctan2", "ceil", "clip", "cos", "deg2rad",
                  "exp", "floor", "fmax", "fmin", "hypot", "isfinite", "isnan", "log", "log10", "log2",
                  "logical_and", "logical_not", "logical_or", "logical_xor", "maximum", "minimum", "mod", "nan",
                  "nan_to_num", "pi", "power", "rad2deg", "round", "sign", "sin", "sqrt", "square", "tan", "where"}
# These providers work inside QGIS; the others start another program with the text they get.
_INSIDE_QGIS = ("native", "qgis", "3d", "model", "script", "project")
_PLAIN_OPTIONS = re.compile(r"\w+=[\w.,:+-]*(?:\|\w+=[\w.,:+-]*)*")


def _is_plain_formula(text):
    """True for arithmetic on the bands A-Z with well-known number functions."""
    text = re.sub(r"\b\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?", "0", text)
    text = re.sub(r"\b(?:numpy|np)\.(?=[a-z])", "", text)
    words = re.findall(r"[^\W\d]\w*", text)
    return (all(re.fullmatch("[A-Z]", w) or w in _FORMULA_WORDS for w in words)
            and re.fullmatch(r"[\w\s+\-*/%()<>=!&|~,]*", text) is not None)


def _python_in(alg, params):
    """The Python code a Processing run would execute, as lines for the user."""
    out = []
    for name in PYTHON_ALGORITHMS.get(alg.id(), ()):
        text = str(params.get(name) or "")
        if text.strip() and not (alg.id() == "gdal:rastercalculator" and _is_plain_formula(text)):
            out.append("%s:\n%s" % (name, text))
    return out


def _program_options_in(alg, params):
    """Free text that would become command line options of another program."""
    if alg.provider() is None or alg.provider().id() in _INSIDE_QGIS:
        return []
    out = []
    for name, value in params.items():
        for v in value if isinstance(value, (list, tuple)) else [value]:
            if not isinstance(v, str) or not v.strip() or QgsProject.instance().mapLayer(v) \
                    or name in PYTHON_ALGORITHMS.get(alg.id(), ()):
                continue
            if name == "EXTRA" or (name.endswith("OPTIONS") and not _PLAIN_OPTIONS.fullmatch(v.strip())) \
                    or re.search(r"[&<>^`$\"'\n;]|(?:^|\s)-{1,2}[A-Za-z]", v):
                out.append("%s: %s" % (name, v[:500]))
    return out


_REMOTE_MARKS = ("http://", "https://", "ftp://", "ftps://", "url=", "/vsicurl", "/vsis3",
                 "/vsigs", "/vsiaz", "/vsiadls", "/vsioss", "/vsiswift", "/vsihdfs", "/vsiwebhdfs")
_REMOTE_STARTS = ("//", "pg:", "postgresql:", "mysql:", "mssql:", "oci:", "mongodb", "wfs:", "wms:",
                  "wcs:", "wmts:", "oapif:", "odbc:")
_TEMP_OUTPUTS = ("", "temporary_output", "memory:")


def _remote_values(value):
    """Every string inside ``value`` that points to the internet."""
    if isinstance(value, str):
        low = value.strip().strip("'\"").lower().replace("\\", "/")
        remote = (any(m in low for m in _REMOTE_MARKS)
                  or low.startswith(_REMOTE_STARTS)  # databases and \\\\server\\share
                  or "host=" in low or "service=" in low
                  or (low.startswith("/vsi") and "//" in low[1:])
                  or (low.startswith("file://") and not low.startswith("file:///")))
        return [value] if remote else []
    if isinstance(value, dict):
        return [x for v in value.values() for x in _remote_values(v)]
    if isinstance(value, (list, tuple)):
        return [x for v in value for x in _remote_values(v)]
    return []


_approved_files = set()  # files the user allowed in this QGIS session


def _file_key(source):
    return protect.plain_path(source) or source.strip()


def _guard_files(sources):
    """Files that hold keys are never opened; files outside the project folder
    need the user's permission once per QGIS session. False if the user said no."""
    ask = []
    for src in sources:
        if protect.is_sensitive(src) or protect.is_sensitive(protect.plain_path(src) or ""):
            raise ToolError("QMCP does not open this file for AI apps, because files with such names usually "
                            "hold keys or passwords. The user can add it in QGIS themselves.")
        if not protect.in_project_folder(src) and _file_key(src) not in _approved_files:
            ask.append(src)
    if not ask:
        return True
    if not _confirm("Let the AI app open a file?",
                    "An AI app wants to open this from your computer. What it reads can be sent to that "
                    "app's AI service.", "\n".join(ask)):
        return False
    _approved_files.update(_file_key(s) for s in ask)
    return True


def _source_text(layer):
    """Where a layer comes from, without web addresses (they can hold keys)."""
    src = layer.publicSource() if hasattr(layer, "publicSource") else layer.source()
    if _remote_values(src):
        from urllib.parse import unquote
        host = re.search(r"(?:://|host=)'?(?:[^/@\s]*@)?([\w.-]+)", unquote(unquote(src)))
        return "online or database layer%s; the full address is not shared" % (
            " from " + host.group(1) if host else "")
    return src


def _declined(what):
    return ToolResult([{"type": "text", "text": "The user did not allow this (%s). Do not retry "
                        "without asking the user first." % what}], True)


def _true_distances(layer, crs):
    """False if distances in ``crs`` are more than 1% off on the ground at the
    layer (degrees, or Web Mercator: 27% too long at 38 degrees north)."""
    from qgis.core import QgsDistanceArea, QgsPointXY
    if not crs.isValid():
        return True  # local coordinates: nothing to compare with
    if crs.isGeographic():
        return False
    extent = layer.extent()
    if extent.isNull():
        return True
    project = QgsProject.instance()
    try:
        c = QgsCoordinateTransform(layer.crs(), crs, project).transform(extent.center())
        da = QgsDistanceArea()
        da.setSourceCrs(crs, project.transformContext())
        da.setEllipsoid("EPSG:7030")
        step = 100.0 * QgsUnitTypes.fromUnitToUnitFactor(_meters_unit(), crs.mapUnits())
        for dx, dy in ((step, 0), (0, step)):
            real = da.measureLine(c, QgsPointXY(c.x() + dx, c.y() + dy))
            if abs(real / 100.0 - 1) > 0.01:
                return False
    except Exception:
        return True
    return True


def _metric_crs_for(layer):
    """A metric CRS for a layer: the project's if it is projected in meters and
    true to scale there, else the WGS 84 / UTM zone over the layer."""
    project_crs = QgsProject.instance().crs()
    if project_crs.isValid() and not project_crs.isGeographic() \
            and project_crs.mapUnits() == _meters_unit() and _true_distances(layer, project_crs):
        return project_crs
    wgs = QgsCoordinateReferenceSystem("EPSG:4326")
    center = layer.extent().center()
    try:
        tr = QgsCoordinateTransform(layer.crs(), wgs, QgsProject.instance())
        center = tr.transform(center)
    except Exception:
        pass
    zone = int((center.x() + 180.0) / 6.0) + 1
    zone = max(1, min(60, zone))
    code = (32600 if center.y() >= 0 else 32700) + zone
    return QgsCoordinateReferenceSystem("EPSG:%d" % code)


def _processing():
    import processing  # noqa: F401  (QGIS's Python processing package)
    return processing


def _no_threading(alg):
    flag = Qgis.ProcessingAlgorithmFlag.NoThreading
    try:
        return bool(alg.flags() & flag)
    except TypeError:
        return bool(int(alg.flags()) & int(flag))


def _failure(alg_id, msg, feedback, private):
    extra = [] if private else [m for m in feedback.messages if m.startswith("ERROR")][-5:]
    return ToolError("%s failed: %s%s" % (alg_id, msg, ("\n" + "\n".join(extra)) if extra else ""))


def _start_task(alg, params, context, feedback, finished):
    """Run a thread-safe algorithm as a QGIS task; ``finished(success, results)`` is
    called on the main thread. None if the algorithm could not be prepared."""
    from qgis.core import QgsProcessingAlgRunnerTask
    task = QgsProcessingAlgRunnerTask(alg, params, context, feedback)
    task.setDescription("QMCP: " + alg.displayName())
    task.executed.connect(lambda success, results: finished(success, results or {}))
    if task.isCanceled():
        return None
    QgsApplication.taskManager().addTask(task)
    return task


def _result_layers(results, context):
    """Like processing.run: layer objects, not ids in the context's store."""
    results = dict(results)
    for key, value in results.items():
        if isinstance(value, str) and value:
            lyr = context.takeResultLayer(value)
            if lyr is not None:
                results[key] = lyr
    return results


def _run_processing(alg_id, params, private=False):
    """Run an algorithm. Thread-safe algorithms run as a QGIS background task
    (progress bar, Cancel button, QGIS stays responsive); the call still waits
    for the result."""
    call = jobs.current()
    if call is not None and call.cancelled:
        raise ToolError("Cancelled.")
    context = QgsProcessingContext()
    context.setProject(QgsProject.instance())
    feedback = _Feedback()
    if call is not None:
        call.attach(feedback)

    alg = QgsApplication.processingRegistry().createAlgorithmById(alg_id)
    if alg is None or _no_threading(alg) or not settings.background_tasks():
        try:
            results = _processing().run(alg_id, params, context=context, feedback=feedback)
        except Exception as err:
            raise _failure(alg_id, str(err).strip() or err.__class__.__name__, feedback, private)
        return results, context, feedback

    from qgis.PyQt.QtCore import QEventLoop
    ok, msg = alg.checkParameterValues(params, context)
    if not ok:
        raise _failure(alg_id, msg, feedback, private)
    loop = QEventLoop()
    done = {}

    def finished(success, results):
        done["ok"] = success
        done["results"] = results
        loop.quit()
    task = _start_task(alg, params, context, feedback, finished)
    if task is None:
        done["ok"] = False
    elif "ok" not in done:
        loop.exec()
    if feedback.isCanceled():
        raise ToolError("%s was cancelled." % alg.displayName())
    if not done.get("ok"):
        raise _failure(alg_id, "see the messages" if feedback.messages else "the algorithm did not finish",
                       feedback, private)
    return _result_layers(done["results"], context), context, feedback


def _start_job(alg_id, params, args, private):
    """Start an algorithm and return at once; check_job gives the result."""
    alg = QgsApplication.processingRegistry().createAlgorithmById(alg_id)
    if alg is None or _no_threading(alg):
        raise ToolError("%s cannot run in the background. Run it without background." % alg_id)
    if len(jobs.running()) >= jobs.MAX_RUNNING:
        raise ToolError("%d jobs are running already. Wait for one (check_job) or cancel one." % jobs.MAX_RUNNING)
    context = QgsProcessingContext()
    context.setProject(QgsProject.instance())
    feedback = _Feedback()
    ok, msg = alg.checkParameterValues(params, context)
    if not ok:
        raise _failure(alg_id, msg, feedback, private)
    job = jobs.Job(alg.displayName(), feedback)

    def finished(success, results):
        if job.state != "running":  # the project was closed meanwhile
            return
        # the user may have marked a layer private while the tool ran
        hide = private or bool(privacy.private_ids_in(params))
        try:
            if feedback.isCanceled():
                job.finish("cancelled")
            elif not success:
                raise _failure(alg_id, "see the messages" if feedback.messages else
                               "the algorithm did not finish", feedback, hide)
            else:
                job.finish("finished", _algorithm_result(alg, args, _result_layers(results, context),
                                                         context, feedback, hide))
        except Exception as err:
            job.finish("failed", error=str(err))
    task = _start_task(alg, params, context, feedback, finished)
    if task is None:
        raise _failure(alg_id, "it could not be started", feedback, private)
    job.refs = (alg, params, context, task)
    jobs.add(job)
    return {"job_id": job.id, "state": job.state,
            "note": "Running in QGIS. Use check_job (with wait_seconds) for the result, cancel_job to stop it."}


def _load_outputs(alg, results, context, base_name, private=False):
    """Add layer outputs of a Processing run to the project."""
    loaded = []
    other = {}
    added = []
    layer_outputs = set()
    for out in alg.outputDefinitions():
        t = out.type()
        if t in ("outputVector", "outputRaster", "outputLayer", "outputPointCloud", "outputVectorTile"):
            layer_outputs.add(out.name())
    multi = len(layer_outputs) > 1
    for key, value in results.items():
        if key not in layer_outputs:
            other[key] = _value(value)
            continue
        layer = None
        if isinstance(value, QgsMapLayer):
            layer = value
        elif isinstance(value, str) and value:
            layer = context.takeResultLayer(value) if hasattr(context, "takeResultLayer") else None
            if layer is None:
                layer = QgsProject.instance().mapLayer(value)
                if layer is not None:
                    loaded.append(layer_summary(layer))
                    continue
            if layer is None:
                kind = "raster" if any(value.lower().endswith(e) for e in (".tif", ".tiff", ".vrt", ".asc", ".img", ".nc")) else "vector"
                layer = QgsRasterLayer(value, key) if kind == "raster" else QgsVectorLayer(value, key, "ogr")
                if not layer.isValid():
                    other[key] = value
                    continue
        if layer is None:
            continue
        name = base_name if not multi else "%s (%s)" % (base_name, key.lower())
        if private:
            privacy.set_private(layer, True)
        _add_to_project(layer, name)
        added.append(layer.id())
        loaded.append(layer_summary(layer))
    history.record_new_layers("Add " + base_name, added)
    return loaded, other


# --------------------------------------------------------------------------
# tools

def t_qgis_info(args):
    project = QgsProject.instance()
    info = {
        "qgis_version": Qgis.QGIS_VERSION,
        "project_file": project.fileName() or None,
        "project_title": project.title() or None,
        "project_crs": project.crs().authid(),
        "layer_count": len(project.mapLayers()),
        "unsaved_changes": project.isDirty(),
    }
    iface = _iface()
    if iface is not None:
        canvas = iface.mapCanvas()
        info["map_view"] = _extent_dict(canvas.extent(), canvas.mapSettings().destinationCrs())
        info["map_scale"] = round(canvas.scale())
        active = iface.activeLayer()
        info["active_layer"] = active.name() if active else None
    return info


def t_list_layers(args):
    root = QgsProject.instance().layerTreeRoot()
    ordered = [n.layer() for n in root.findLayers() if n.layer() is not None]
    seen = {lyr.id() for lyr in ordered}
    ordered += [lyr for lyr in _layers() if lyr.id() not in seen]
    return {"layers": [layer_summary(lyr) for lyr in ordered],
            "note": "Listed top to bottom as in the Layers panel."}


def t_layer_details(args):
    layer = resolve_layer(args.get("layer"))
    info = layer_summary(layer)
    crs = layer.crs()
    info["crs_name"] = crs.description()
    info["crs_units"] = _unit_name(crs.mapUnits())
    if not privacy.is_private(layer):
        if not crs.isGeographic() and not _true_distances(layer, crs):
            info["distance_warning"] = ("Distances and areas in this CRS are not true on the ground here. "
                                        "Reproject before measuring or using distances in run_algorithm; "
                                        "the buffer tool does that by itself.")
        info["extent"] = _extent_dict(layer.extent(), crs)
        info["source"] = _source_text(layer)
    if isinstance(layer, QgsVectorLayer):
        info["fields"] = [{"name": f.name(), "type": f.typeName(), "alias": f.alias() or None}
                          for f in layer.fields()]
        info["editing"] = layer.isEditable()
        try:
            info["renderer"] = layer.renderer().type()
        except Exception:
            pass
    elif isinstance(layer, QgsRasterLayer):
        info["pixel_size"] = [layer.rasterUnitsPerPixelX(), layer.rasterUnitsPerPixelY()]
        info["band_names"] = [layer.bandName(i) for i in range(1, layer.bandCount() + 1)]
    return info


def t_get_features(args):
    layer = resolve_layer(args.get("layer"), "vector")
    _guard_private(layer)
    limit = max(1, min(int(args.get("limit", 20)), 500))
    request = QgsFeatureRequest()
    expr = (args.get("filter") or "").strip()
    if expr:
        e = QgsExpression(expr)
        if e.hasParserError():
            raise ToolError("Filter expression error: " + e.parserErrorString())
        _guard_expression(expr, layer)
        request.setFilterExpression(expr)
    if args.get("selected_only"):
        ids = layer.selectedFeatureIds()
        if not ids:
            return {"features": [], "note": "Nothing is selected in '%s'." % layer.name()}
        request.setFilterFids(ids)
    want = args.get("fields")
    names = [f.name() for f in layer.fields()]
    if want:
        missing = [w for w in want if w not in names]
        if missing:
            raise ToolError("Unknown fields: %s. Fields: %s" % (", ".join(missing), ", ".join(names)))
        names = list(want)
    with_geom = bool(args.get("include_geometry", False))
    if not with_geom:
        request.setFlags(Qgis.FeatureRequestFlag.NoGeometry)
    request.setLimit(limit)
    rows = []
    for feat in layer.getFeatures(request):
        row = {"fid": feat.id()}
        for n in names:
            row[n] = _value(feat[n])
        if with_geom and feat.hasGeometry():
            wkt = feat.geometry().asWkt(3)
            row["geometry_wkt"] = wkt if len(wkt) <= 2000 else wkt[:2000] + "...(cut)"
        rows.append(row)
    return {"layer": layer.name(), "count_returned": len(rows),
            "total_features": layer.featureCount(), "features": rows}


def t_select_features(args):
    layer = resolve_layer(args.get("layer"), "vector")
    expr = (args.get("expression") or "").strip()
    mode = (args.get("mode") or "new").lower()
    if not expr:
        if mode == "clear" or mode == "new":
            _record_selection(layer)
            layer.removeSelection()
            return {"layer": layer.name(), "selected": 0}
        raise ToolError("An expression is required, e.g. \"area\" > 500")
    e = QgsExpression(expr)
    if e.hasParserError():
        raise ToolError("Expression error: " + e.parserErrorString())
    _guard_expression(expr, layer)
    behaviors = {
        "new": Qgis.SelectBehavior.SetSelection,
        "add": Qgis.SelectBehavior.AddToSelection,
        "remove": Qgis.SelectBehavior.RemoveFromSelection,
        "intersect": Qgis.SelectBehavior.IntersectSelection,
    }
    if mode not in behaviors:
        raise ToolError("mode must be new, add, remove or intersect")
    _record_selection(layer)
    layer.selectByExpression(expr, behaviors[mode])
    if privacy.is_private(layer):
        return {"layer": layer.name(), "note": "Selected on the map. The layer is private, so the "
                                               "number of features is not shared."}
    return {"layer": layer.name(), "selected": layer.selectedFeatureCount(),
            "total_features": layer.featureCount()}


def t_buffer(args):
    layer = resolve_layer(args.get("layer"), "vector")
    try:
        distance = float(args.get("distance"))
    except (TypeError, ValueError):
        raise ToolError("distance must be a number, e.g. 5")
    unit = (args.get("unit") or "meters").lower()
    segments = int(args.get("segments", 8))
    dissolve = bool(args.get("dissolve", False))
    selected = bool(args.get("selected_only", False))
    private = privacy.is_private(layer)
    if selected and layer.selectedFeatureCount() == 0 and not private:
        raise ToolError("selected_only is on but nothing is selected in '%s'." % layer.name())

    source = QgsProcessingFeatureSourceDefinition(layer.id(), selected) if selected else layer.id()
    note = None
    work_crs = layer.crs()
    if unit in ("meters", "metres", "m"):
        true_size = _true_distances(layer, work_crs)
        if not true_size or work_crs.mapUnits() != _meters_unit():
            if not true_size:
                target = _metric_crs_for(layer)
                res, _, _ = _run_processing("native:reprojectlayer", {
                    "INPUT": source, "TARGET_CRS": target, "OUTPUT": "TEMPORARY_OUTPUT"}, private)
                source = res["OUTPUT"]
                work_crs = target
                why = "is in degrees" if layer.crs().isGeographic() else "does not keep true distances here"
                note = ("'%s' %s (%s), so it was reprojected to %s for a buffer in meters."
                        % (layer.name(), why, layer.crs().authid(), target.authid()))
            else:
                factor = QgsUnitTypes.fromUnitToUnitFactor(_meters_unit(), work_crs.mapUnits())
                note = "Layer units are %s; %s m = %s %s." % (
                    _unit_name(work_crs.mapUnits()), distance, distance * factor,
                    _unit_name(work_crs.mapUnits()))
                distance *= factor
    elif unit not in ("layer", "map", "crs"):
        raise ToolError("unit must be 'meters' or 'layer' (the layer's own units)")

    params = {"INPUT": source, "DISTANCE": distance, "SEGMENTS": segments,
              "END_CAP_STYLE": 0, "JOIN_STYLE": 0, "MITER_LIMIT": 2,
              "DISSOLVE": dissolve, "OUTPUT": "TEMPORARY_OUTPUT"}
    results, context, _ = _run_processing("native:buffer", params, private)
    alg = QgsApplication.processingRegistry().algorithmById("native:buffer")
    d_label = ("%g m" % float(args.get("distance"))) if unit.startswith("m") else ("%g" % distance)
    name = args.get("output_name") or "%s buffer %s" % (layer.name(), d_label)
    loaded, _ = _load_outputs(alg, results, context, name, private)
    out = {"output_layers": loaded, "crs": work_crs.authid()}
    if note:
        out["note"] = note
    return out


def t_find_algorithms(args):
    query = (args.get("query") or "").lower().split()
    found = []
    for alg in QgsApplication.processingRegistry().algorithms():
        hay = " ".join([alg.id(), alg.displayName(), alg.group() or "",
                        " ".join(alg.tags() or [])]).lower()
        if all(q in hay for q in query):
            score = sum(3 if q in alg.displayName().lower() else 1 for q in query)
            if alg.provider() is not None and alg.provider().id() == "native":
                score += 2
            found.append((score, alg))
    found.sort(key=lambda x: (-x[0], x[1].id()))
    limit = max(1, min(int(args.get("limit", 25)), 80))
    return {"matches": len(found),
            "algorithms": [{"id": a.id(), "name": a.displayName(), "group": a.group()}
                           for _, a in found[:limit]]}


def _is_optional(param):
    flag = Qgis.ProcessingParameterFlag.Optional
    try:
        return bool(param.flags() & flag)
    except TypeError:
        return bool(int(param.flags()) & int(flag))


def t_algorithm_help(args):
    alg_id = (args.get("algorithm") or "").strip()
    alg = QgsApplication.processingRegistry().algorithmById(alg_id)
    if alg is None:
        raise ToolError("No algorithm '%s'. Use find_algorithms first." % alg_id)
    params = []
    for p in alg.parameterDefinitions():
        item = {"name": p.name(), "description": p.description(), "type": p.type(),
                "optional": _is_optional(p)}
        dv = p.defaultValue()
        if dv is not None:
            item["default"] = _value(dv)
        if hasattr(p, "options") and p.type() == "enum":
            item["options"] = {str(i): o for i, o in enumerate(p.options())}
        if p.isDestination():
            item["note"] = "Output. Leave out to get a temporary layer."
        params.append(item)
    helptext = alg.shortHelpString() or ""
    helptext = re.sub(r"<[^>]+>", " ", helptext)
    helptext = re.sub(r"\s+", " ", helptext).strip()
    return {"id": alg.id(), "name": alg.displayName(),
            "help": helptext[:1500], "parameters": params,
            "outputs": [{"name": o.name(), "type": o.type()} for o in alg.outputDefinitions()]}


_LAYER_PARAM_TYPES = {"source", "vector", "raster", "layer", "mesh", "pointcloud",
                      "multilayer", "band", "field"}


def t_run_algorithm(args):
    alg_id = (args.get("algorithm") or "").strip()
    alg = QgsApplication.processingRegistry().algorithmById(alg_id)
    if alg is None:
        raise ToolError("No algorithm '%s'. Use find_algorithms first." % alg_id)
    alg_id = alg.id()  # QGIS also accepts other names (qgis:... for native:...)
    params = dict(args.get("parameters") or {})
    known = {p.name(): p for p in alg.parameterDefinitions()}
    unknown = [k for k in params if k not in known]
    if unknown:
        raise ToolError("Unknown parameters for %s: %s. Valid: %s" % (
            alg_id, ", ".join(unknown), ", ".join(known)))
    for name, p in known.items():
        t = p.type()
        if name in params and t in ("source", "vector", "raster", "layer", "mesh", "pointcloud"):
            v = params[name]
            if isinstance(v, str) and not QgsProject.instance().mapLayer(v):
                try:
                    params[name] = resolve_layer(v).id()
                except ToolError:
                    pass  # may be a file path; Processing will check it
        if name in params and t == "multilayer" and isinstance(params[name], list):
            fixed = []
            for v in params[name]:
                try:
                    fixed.append(resolve_layer(v).id() if isinstance(v, str) else v)
                except ToolError:
                    fixed.append(v)
            params[name] = fixed
        if p.isDestination() and name not in params:
            params[name] = "TEMPORARY_OUTPUT"
    private = bool(privacy.private_ids_in(params))
    _guard_algorithm(alg, params, private)
    code = _python_in(alg, params)
    if code and not settings.allow_python():
        raise ToolError("This would run Python code, and running Python is switched off. Use another tool "
                        "(calculate_field, native:rastercalc), or in gdal:rastercalculator only the bands A-Z, "
                        "numbers and functions such as where, log10 and maximum. The user can switch Python on "
                        "in QMCP > Settings > 'Let AI apps run Python code'.")
    options = _program_options_in(alg, params)
    urls = _remote_values(params)
    files = []
    inputs = {k: v for k, v in params.items() if k not in known or not known[k].isDestination()}
    if not _guard_files([v for v in protect.local_paths(inputs) if not _remote_values(v)]):
        return _declined("opening a file")
    for name, p in known.items():
        v = params.get(name)
        if p.isDestination() and isinstance(v, str) and v.strip().lower() not in _TEMP_OUTPUTS \
                and not v.lower().startswith("memory:"):
            files.append(v + ("   (exists: it will be replaced)" if not _remote_values(v) and os.path.exists(v.split("|")[0]) else ""))
    modifies = alg_id in MODIFYING_ALGORITHMS
    if alg_id in NETWORK_ALGORITHMS or urls or files or modifies or code or options:
        lines = ["Runs this Python code. Allow it only if you understand it.\n" + c for c in code]
        if options:
            lines.append("Starts another program with these options, written by the AI app:")
            lines += ["  " + o for o in options]
        if alg_id in NETWORK_ALGORITHMS or urls:
            lines.append("Internet or network: "
                         + (", ".join(urls) if urls else "this tool can connect to another computer"))
        if modifies:
            lines.append("Changes existing data or writes files directly. QMCP cannot undo this.")
            for key, v in params.items():
                lyr = QgsProject.instance().mapLayer(v) if isinstance(v, str) else None
                lines.append("  %s: %s" % (key, "layer \u201c%s\u201d" % lyr.name() if lyr else str(v)[:500]))
        lines += ["Writes file: " + f for f in files]
        if not _confirm("Allow this QGIS tool?",
                        "An AI app wants to run \u201c%s\u201d. It will:" % alg.displayName(),
                        "\n".join(lines)):
            return _declined("internet access, code, program options, changing data or writing files")
        for name, p in known.items():  # the user just allowed these files
            if p.isDestination() and isinstance(params.get(name), str) and not _remote_values(params[name]):
                _approved_files.add(_file_key(params[name]))
    if args.get("background"):
        return _start_job(alg_id, params, args, private)
    results, context, feedback = _run_processing(alg_id, params, private)
    return _algorithm_result(alg, args, results, context, feedback, private)


def _algorithm_result(alg, args, results, context, feedback, private):
    out = {"algorithm": alg.id()}
    if args.get("load_outputs", True):
        name = args.get("output_name") or alg.displayName()
        loaded, other = _load_outputs(alg, results, context, name, private)
        out["output_layers"] = loaded
        if other:
            out["other_outputs"] = other
    else:
        out["outputs"] = {k: (v.name() if isinstance(v, QgsMapLayer) else _value(v))
                          for k, v in results.items()}
    warn = [m for m in feedback.messages if m.startswith("WARNING")][-5:]
    if warn:
        out["warnings"] = warn
    if private:
        for key in ("other_outputs", "outputs", "warnings"):
            out.pop(key, None)
        out["note"] = ("A private layer was used, so the new layers are private too and "
                       "other results are not shared.")
    return out


def t_add_layer(args):
    src = (args.get("source") or "").strip()
    if not src:
        raise ToolError("source is required: a file path or a URL")
    if _remote_values(src):
        if not _confirm("Open data from the internet?",
                        "An AI app wants QGIS to load a layer from this web, network or database address:", src):
            return _declined("loading a layer from the internet")
    elif not _guard_files([src]):
        return _declined("opening a file")
    name = args.get("name") or None
    kind = (args.get("kind") or "auto").lower()
    if "{z}" in src and "{x}" in src:
        uri = "type=xyz&url=%s&zmax=19&zmin=0" % src.replace("&", "%26").replace("=", "%3D")
        layer = QgsRasterLayer(uri, name or "XYZ tiles", "wms")
    elif kind == "raster" or (kind == "auto" and src.lower().split("?")[0].endswith(
            (".tif", ".tiff", ".vrt", ".jp2", ".asc", ".img", ".png", ".jpg", ".nc", ".ecw"))):
        layer = QgsRasterLayer(src, name or _basename(src))
    else:
        layer = None
        if src.lower().endswith(".csv") and not _remote_values(src):
            # numbers come in as numbers; codes such as 01 stay text
            layer = QgsVectorLayer(src + "|option:AUTODETECT_TYPE=YES", name or _basename(src), "ogr")
        if layer is None or not layer.isValid():
            layer = QgsVectorLayer(src, name or _basename(src), "ogr")
        if not layer.isValid() and kind == "auto":
            raster = QgsRasterLayer(src, name or _basename(src))
            if raster.isValid():
                layer = raster
    if not layer.isValid():
        raise ToolError("QGIS could not open '%s'." % src)
    if privacy.private_ids_in(src):  # the same file is already in the project as a private layer
        privacy.set_private(layer, True)
    _add_to_project(layer)
    history.record_new_layers("Add layer " + layer.name(), [layer.id()])
    out = {"added": layer_summary(layer)}
    if isinstance(layer, QgsVectorLayer) and "layername=" not in src.lower():
        from qgis.core import QgsDataProvider
        parts = [s.split(QgsDataProvider.sublayerSeparator()) for s in layer.dataProvider().subLayers()]
        names = [p[1] for p in parts if len(p) > 1]
        if len(names) > 1:
            out["sheets_or_layers_in_file"] = names
            out["note"] = "Only the first was opened. For another one use source '<path>|layername=<name>'."
    return out


def _basename(src):
    base = os.path.basename(src.split("|")[0].split("?")[0].rstrip("/\\")) or "layer"
    return os.path.splitext(base)[0]


def t_zoom_to(args):
    iface = _iface()
    canvas = iface.mapCanvas()
    target = args.get("layer")
    if not target:
        rect = canvas.fullExtent()
        canvas.setExtent(rect)
        canvas.refresh()
        return {"zoomed_to": "all layers"}
    layer = resolve_layer(target)
    if args.get("selected_only") and isinstance(layer, QgsVectorLayer):
        _guard_private(layer)  # the map view would tell where the selected feature is
        if layer.selectedFeatureCount() == 0:
            raise ToolError("Nothing is selected in '%s'." % layer.name())
        rect = layer.boundingBoxOfSelected()
    else:
        rect = layer.extent()
    tr = QgsCoordinateTransform(layer.crs(), canvas.mapSettings().destinationCrs(),
                                QgsProject.instance())
    try:
        rect = tr.transformBoundingBox(rect)
    except Exception:
        pass
    if rect.width() == 0 and rect.height() == 0:
        c = rect.center()
        rect = QgsRectangle(c.x() - 50, c.y() - 50, c.x() + 50, c.y() + 50)
    rect.scale(1.08)
    canvas.setExtent(rect)
    canvas.refresh()
    return {"zoomed_to": layer.name(), "map_scale": round(canvas.scale())}


def t_set_style(args):
    layer = resolve_layer(args.get("layer"))
    restore = history.style_snapshot(layer)
    changed = []
    if "opacity" in args and args["opacity"] is not None:
        op = float(args["opacity"])
        op = op / 100.0 if op > 1 else op
        layer.setOpacity(max(0.0, min(1.0, op)))
        changed.append("opacity")
    if isinstance(layer, QgsVectorLayer):
        from qgis.core import QgsSingleSymbolRenderer, QgsSymbol
        renderer = layer.renderer()
        symbol = None
        if isinstance(renderer, QgsSingleSymbolRenderer):
            symbol = renderer.symbol()
        elif any(k in args for k in ("color", "stroke_color", "stroke_width", "size")):
            symbol = QgsSymbol.defaultSymbol(layer.geometryType())
            layer.setRenderer(QgsSingleSymbolRenderer(symbol))
            symbol = layer.renderer().symbol()
            changed.append("renderer reset to single symbol")
        if symbol is not None:
            for key in ("color", "stroke_color"):
                if args.get(key) and not QColor(args[key]).isValid():
                    raise ToolError("%s '%s' is not a color. Use e.g. #e07a5f or red." % (key, args[key]))
            if args.get("color"):
                symbol.setColor(QColor(args["color"]))
                changed.append("color")
            for i in range(symbol.symbolLayerCount()):
                sl = symbol.symbolLayer(i)
                if args.get("stroke_color") and hasattr(sl, "setStrokeColor"):
                    sl.setStrokeColor(QColor(args["stroke_color"]))
                if args.get("stroke_width") is not None and hasattr(sl, "setStrokeWidth"):
                    sl.setStrokeWidth(float(args["stroke_width"]))
                if args.get("size") is not None and hasattr(sl, "setSize"):
                    sl.setSize(float(args["size"]))
            if args.get("stroke_color"):
                changed.append("stroke_color")
            if args.get("stroke_width") is not None:
                if layer.geometryType() == _line_type():
                    symbol.setWidth(float(args["stroke_width"]))
                changed.append("stroke_width")
            if args.get("size") is not None:
                changed.append("size")
    layer.triggerRepaint()
    iface = _iface()
    if iface is not None:
        iface.layerTreeView().refreshLayerSymbology(layer.id())
    if not changed:
        raise ToolError("Nothing to change. Give color, stroke_color, stroke_width, size or opacity.")
    history.record("Style " + layer.name(), restore)
    return {"layer": layer.name(), "changed": changed}


def _line_type():
    return Qgis.GeometryType.Line


def t_set_visibility(args):
    layer = resolve_layer(args.get("layer"))
    node = QgsProject.instance().layerTreeRoot().findLayer(layer.id())
    if node is None:
        raise ToolError("'%s' is not in the Layers panel." % layer.name())
    old, lid = node.itemVisibilityChecked(), layer.id()

    def undo():
        n = QgsProject.instance().layerTreeRoot().findLayer(lid)
        if n is not None:
            n.setItemVisibilityChecked(old)
    node.setItemVisibilityChecked(bool(args.get("visible", True)))
    history.record(("Show " if args.get("visible", True) else "Hide ") + layer.name(), undo)
    return {"layer": layer.name(), "visible": node.isVisible()}


def t_rename_layer(args):
    layer = resolve_layer(args.get("layer"))
    new = (args.get("new_name") or "").strip()
    if not new:
        raise ToolError("new_name is required")
    old, lid = layer.name(), layer.id()
    layer.setName(new)

    def undo():
        lyr = history.layer_by_id(lid)
        if lyr is not None:
            lyr.setName(old)
    history.record("Rename %s to %s" % (old, new), undo)
    return {"renamed": old, "to": new}


def t_remove_layer(args):
    layer = resolve_layer(args.get("layer"))
    if settings.ask_before_changes():
        if not _confirm("Remove a layer?",
                        "An AI app asks to remove the layer “%s” from the project." % layer.name(),
                        "The file on disk is not deleted."):
            return ToolResult([{"type": "text", "text": "The user declined: the layer was not removed."}], True)
    name = layer.name()
    project = QgsProject.instance()
    node = project.layerTreeRoot().findLayer(layer.id())
    parent = node.parent() if node is not None else project.layerTreeRoot()
    index = parent.children().index(node) if node is not None else 0
    visible = node.itemVisibilityChecked() if node is not None else True
    kept = project.takeMapLayer(layer)  # still alive, so undo can bring it back
    root_node = project.layerTreeRoot().findLayer(kept.id()) if kept is not None else None
    if root_node is not None:  # older QGIS may leave the tree node behind
        root_node.parent().removeChildNode(root_node)

    def undo():
        from qgis.PyQt import sip
        if kept is None or project.mapLayer(kept.id()) is not None:
            return
        project.addMapLayer(kept, False)
        target = parent if parent is not None and not sip.isdeleted(parent) else project.layerTreeRoot()
        new_node = target.insertLayer(min(index, len(target.children())), kept)
        new_node.setItemVisibilityChecked(visible)
    history.record("Remove " + name, undo)
    return {"removed": name, "note": "The user can undo this from QMCP, or you can call undo."}


def t_save_project(args):
    project = QgsProject.instance()
    path = (args.get("path") or "").strip() or project.fileName()
    if not path:
        raise ToolError("The project has never been saved. Give a path ending in .qgz.")
    if settings.ask_before_changes() or _remote_values(path):
        if not _confirm("Save the project?",
                        "An AI app asks to save the QGIS project to:\n%s" % path):
            return ToolResult([{"type": "text", "text": "The user declined: the project was not saved."}], True)
    if not project.write(path):
        raise ToolError("Saving failed: " + project.error())
    return {"saved": path}


def t_map_image(args):
    iface = _iface()
    canvas = iface.mapCanvas()
    w = max(200, min(int(args.get("width", 900)), 2000))
    h = max(200, min(int(args.get("height", 600)), 2000))
    ms = QgsMapSettings(canvas.mapSettings())
    shown = ms.layers()
    hidden = [lyr for lyr in shown if privacy.is_private(lyr)]
    if hidden:
        ms.setLayers([lyr for lyr in shown if not privacy.is_private(lyr)])
    ms.setOutputSize(QSize(w, h))
    ms.setExtent(canvas.extent())
    job = QgsMapRendererParallelJob(ms)
    job.start()
    job.waitForFinished()
    img = job.renderedImage()
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    buf.close()
    b64 = base64.b64encode(bytes(data)).decode("ascii")
    ext = canvas.extent()
    text = "Map view %dx%d px, scale 1:%d, CRS %s, extent %.2f,%.2f : %.2f,%.2f" % (
        w, h, round(canvas.scale()), ms.destinationCrs().authid(),
        ext.xMinimum(), ext.yMinimum(), ext.xMaximum(), ext.yMaximum())
    if hidden:
        text += ". Not drawn because they are private: " + ", ".join(lyr.name() for lyr in hidden)
    return ToolResult([{"type": "image", "data": b64, "mimeType": "image/png"},
                       {"type": "text", "text": text}])


def t_run_pyqgis(args):
    code = args.get("code") or ""
    if not code.strip():
        raise ToolError("code is required")
    if not settings.allow_python():
        raise ToolError("Running Python is switched off. The user can switch it on in "
                        "QMCP > Settings > 'Let AI apps run Python code'.")
    if not _confirm("Run Python code from an AI app?",
                    "An AI app wants to run this PyQGIS code in your QGIS. "
                    "Python can read every file and key on this computer. "
                    "Run it only if you understand it.", code):
        return ToolResult([{"type": "text", "text": "The user declined: the code was not run."}], True)
    import qgis.core as qcore
    ns = {"iface": _iface(), "QgsProject": QgsProject, "project": QgsProject.instance(),
          "processing": _processing(), "qgis": __import__("qgis"), "result": None}
    for name in dir(qcore):
        if name.startswith("Qgs") or name == "Qgis":
            ns[name] = getattr(qcore, name)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            exec(compile(code, "<qmcp>", "exec"), ns)  # noqa: S102 - user approved
    except Exception:
        return ToolResult([{"type": "text", "text": "Python error:\n" + traceback.format_exc(limit=6)
                            + ("\nOutput before the error:\n" + out.getvalue() if out.getvalue() else "")}], True)
    return {"stdout": out.getvalue()[-8000:], "result": _value(ns.get("result"))}


# -------------------------------------------------------------- attributes

_FIELD_KINDS = ("integer", "decimal", "text", "date", "boolean")


def _field_type(kind, big=False):
    """Field type value for QgsField."""
    from qgis.PyQt.QtCore import QMetaType
    return {"integer": QMetaType.Type.LongLong if big else QMetaType.Type.Int, "decimal": QMetaType.Type.Double,
            "text": QMetaType.Type.QString, "date": QMetaType.Type.QDate,
            "boolean": QMetaType.Type.Bool}[kind]


def _guess_kind(values):
    """The field type that holds every value (not only the first one)."""
    from qgis.PyQt.QtCore import QDate, QDateTime
    values = [v for v in values if _value(v) is not None]
    if not values:
        return "text"
    if all(isinstance(v, bool) for v in values):
        return "boolean"
    if all(isinstance(v, int) for v in values):
        return "integer"
    if all(isinstance(v, (int, float)) for v in values):
        return "decimal"
    if all(isinstance(v, (QDate, QDateTime)) for v in values):
        return "date"
    return "text"


def _is_integer_field(field):
    kind = field.type()
    return getattr(kind, "value", kind) in (2, 3, 4, 5)  # Int, UInt, LongLong, ULongLong


def _expression(layer, text):
    """A prepared QgsExpression that measures areas/lengths in m²/m like the field calculator."""
    from qgis.core import QgsDistanceArea, QgsExpressionContext, QgsExpressionContextUtils
    exp = QgsExpression(text)
    if exp.hasParserError():
        raise ToolError("Expression error: " + exp.parserErrorString())
    _guard_expression(text, layer)
    project = QgsProject.instance()
    da = QgsDistanceArea()
    da.setSourceCrs(layer.crs(), project.transformContext())
    da.setEllipsoid(project.ellipsoid() or "EPSG:7030")
    exp.setGeomCalculator(da)
    exp.setDistanceUnits(_meters_unit())
    exp.setAreaUnits(Qgis.AreaUnit.SquareMeters)
    ctx = QgsExpressionContext()
    ctx.appendScopes(QgsExpressionContextUtils.globalProjectLayerScopes(layer))
    exp.prepare(ctx)
    return exp, ctx


def _features_for(layer, args):
    request = QgsFeatureRequest()
    flt = (args.get("filter") or "").strip()
    if flt:
        e = QgsExpression(flt)
        if e.hasParserError():
            raise ToolError("Filter expression error: " + e.parserErrorString())
        _guard_expression(flt, layer)
        request.setFilterExpression(flt)
    if args.get("selected_only"):
        ids = layer.selectedFeatureIds()
        if not ids and not privacy.is_private(layer):
            raise ToolError("selected_only is on but nothing is selected in '%s'." % layer.name())
        request.setFilterFids(ids)
    return layer.getFeatures(request)


def _write_values(layer, field_index, values, new_field=None):
    """Write {fid: value} (and maybe add a field) in one edit; keeps a user's open edit session open."""
    was_editing = layer.isEditable()
    if not was_editing and not layer.startEditing():
        raise ToolError("'%s' cannot be edited (read-only source)." % layer.name())
    try:
        if new_field is not None:
            if not layer.addAttribute(new_field):
                raise ToolError("Could not add field '%s'." % new_field.name())
            field_index = layer.fields().indexFromName(new_field.name())
        for fid, val in values.items():
            layer.changeAttributeValue(fid, field_index, val)
        if not was_editing and not layer.commitChanges():
            errors = "; ".join(layer.commitErrors()[:3])
            layer.rollBack()
            raise ToolError("Saving the edits failed: " + errors)
    except Exception:
        if not was_editing and layer.isEditable():
            layer.rollBack()
        raise
    return field_index


def t_calculate_field(args):
    from qgis.core import QgsField
    layer = resolve_layer(args.get("layer"), "vector")
    name = (args.get("field") or "").strip()
    text = (args.get("expression") or "").strip()
    if not name or not text:
        raise ToolError("field and expression are required, e.g. field 'area_m2', expression '$area'")
    kind = (args.get("field_type") or "auto").lower()
    if kind != "auto" and kind not in _FIELD_KINDS:
        raise ToolError("field_type must be auto or one of: " + ", ".join(_FIELD_KINDS))
    private = privacy.is_private(layer)
    if private and kind == "auto" and layer.fields().indexFromName(name) < 0:
        raise ToolError("'%s' is private, so give field_type yourself (one of: %s)."
                        % (layer.name(), ", ".join(_FIELD_KINDS)))
    exp, ctx = _expression(layer, text)
    values = {}
    errors = 0
    for feat in _features_for(layer, args):
        ctx.setFeature(feat)
        val = exp.evaluate(ctx)
        if exp.hasEvalError():
            errors += 1
            if errors == 1:
                first_error = exp.evalErrorString()
            val = None
        values[feat.id()] = val
    if not values and not private:
        raise ToolError("No features matched, nothing was calculated.")
    if errors and errors == len(values) and not private:
        raise ToolError("The expression failed on every feature: " + first_error)

    index = layer.fields().indexFromName(name)
    is_new = index < 0
    new_field = None
    if is_new:
        if kind == "auto":
            kind = _guess_kind(values.values())
        big = any(isinstance(v, (int, float)) and abs(v) > 2147483647 for v in values.values())
        new_field = QgsField(name, _field_type(kind, big))
        # three decimals read well, unless they would spoil small numbers
        if kind == "decimal" and all(abs(round(v, 3) - v) <= abs(v) * 1e-3 for v in values.values()
                                     if isinstance(v, (int, float)) and math.isfinite(v)):
            new_field.setLength(20)
            new_field.setPrecision(3)

    in_file = layer.providerType() != "memory"
    if in_file and settings.ask_before_changes() and not layer.isEditable():
        where = layer.publicSource() if hasattr(layer, "publicSource") else layer.source()
        what = ("add the column “%s” and fill it" % name) if is_new else \
               ("overwrite the column “%s”" % name)
        # (the user sees the number of features; the AI app does not for a private layer)
        if not _confirm("Change data in a file?",
                        "An AI app wants to %s in %d features of “%s”. This is saved "
                        "into the layer's file. You can undo it from QMCP." % (what, len(values), layer.name()),
                        "%s = %s\nFile: %s" % (name, text, where.split("|")[0])):
            return _declined("changing data in a file")

    old = {}
    if not is_new:
        for feat in layer.getFeatures(QgsFeatureRequest().setFilterFids(list(values))):
            old[feat.id()] = feat[index]
    _write_values(layer, index, values, new_field)
    lid = layer.id()

    def undo():
        lyr = history.layer_by_id(lid)
        if lyr is None:
            return
        if is_new:
            idx = lyr.fields().indexFromName(name)
            if idx < 0:
                return
            editing = lyr.isEditable()
            if not editing:
                lyr.startEditing()
            lyr.deleteAttribute(idx)
            if not editing:
                lyr.commitChanges()
        else:
            _write_values(lyr, lyr.fields().indexFromName(name),
                          {history.current_fid(lid, f): v for f, v in old.items()})
    history.record("Calculate %s in %s" % (name, layer.name()), undo)
    if private:
        return {"layer": layer.name(), "field": name, "new_field": is_new,
                "note": "Done. The layer is private, so counts and errors are not shared."}
    out = {"layer": layer.name(), "field": name, "new_field": is_new,
           "features_updated": len(values)}
    if is_new:
        out["field_type"] = kind
    elif _is_integer_field(layer.fields()[index]):
        cut = sum(1 for v in values.values() if isinstance(v, float) and v != round(v))
        if cut:
            out["rounded"] = ("'%s' holds whole numbers, so %d decimal values were rounded. Use a new "
                              "decimal column to keep them." % (name, cut))
    if errors:
        out["warning"] = "%d features gave an error and were left empty: %s" % (errors, first_error)
    if layer.isEditable():
        out["note"] = "The layer was already in edit mode, so the changes wait in its edit buffer."
    return out


def t_field_stats(args):
    from qgis.core import QgsStatisticalSummary
    layer = resolve_layer(args.get("layer"), "vector")
    _guard_private(layer)
    field = (args.get("field") or "").strip()
    text = (args.get("expression") or "").strip()
    if not field and not text:
        raise ToolError("Give a field name, or an expression such as $area.")
    if field:
        if layer.fields().indexFromName(field) < 0:
            raise ToolError("No field '%s'. Fields: %s" % (field, ", ".join(f.name() for f in layer.fields())))
        text = '"%s"' % field.replace('"', '""')
    exp, ctx = _expression(layer, text)
    nums, counts, empty, total = [], {}, 0, 0
    for feat in _features_for(layer, args):
        total += 1
        ctx.setFeature(feat)
        v = _value(exp.evaluate(ctx))
        if v is None or v == "":
            empty += 1
            continue
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            nums.append(float(v))
        key = str(v)
        counts[key] = counts.get(key, 0) + 1
    out = {"layer": layer.name(), "of": field or text, "features": total, "empty": empty,
           "distinct_values": len(counts)}
    if nums and len(nums) == total - empty:
        s = QgsStatisticalSummary()
        s.calculate(nums)
        out.update({"count": s.count(), "sum": round(s.sum(), 6), "mean": round(s.mean(), 6),
                    "median": round(s.median(), 6), "min": s.min(), "max": s.max(),
                    "std_dev": round(s.stDev(), 6)})
    else:
        top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:20]
        out["most_common"] = [{"value": k, "count": c} for k, c in top]
    return out


# ------------------------------------------------------------------- style

_CLASS_METHODS = ("jenks", "quantile", "equal", "pretty", "stddev")


def _color_ramp(name, reverse=False):
    from qgis.core import QgsRandomColorRamp, QgsStyle
    if not name:
        return None
    style = QgsStyle.defaultStyle()
    names = style.colorRampNames()
    match = next((n for n in names if n.lower() == name.lower()), None)
    if match is None:
        if name.lower() == "random":
            return QgsRandomColorRamp()
        raise ToolError("Unknown color ramp '%s'. Available: %s, random" % (name, ", ".join(sorted(names))))
    ramp = style.colorRamp(match)
    if reverse and hasattr(ramp, "invert"):
        ramp.invert()
    return ramp


def _base_symbol(layer):
    from qgis.core import QgsSymbol
    sym = QgsSymbol.defaultSymbol(layer.geometryType())
    try:
        old = layer.renderer().symbol()
        if old is not None:
            sym = old.clone()
    except Exception:
        pass
    return sym


def _refresh(layer):
    layer.triggerRepaint()
    iface = _iface()
    if iface is not None:
        iface.layerTreeView().refreshLayerSymbology(layer.id())


def t_style_by_field(args):
    from qgis.core import (QgsCategorizedSymbolRenderer, QgsGraduatedSymbolRenderer,
                           QgsRendererCategory)
    layer = resolve_layer(args.get("layer"), "vector")
    field = (args.get("field") or "").strip()
    if not field:
        raise ToolError("field is required (a field name or an expression).")
    names = [f.name() for f in layer.fields()]
    if field not in names:
        _guard_private(layer)  # an expression could be used to ask about hidden values
        e = QgsExpression(field)
        if e.hasParserError():
            raise ToolError("'%s' is not a field or a valid expression. Fields: %s" % (field, ", ".join(names)))
    mode = (args.get("mode") or "auto").lower()
    classes = max(2, min(int(args.get("classes", 5)), 12))
    method = (args.get("method") or "jenks").lower()
    if method not in _CLASS_METHODS:
        raise ToolError("method must be one of: " + ", ".join(_CLASS_METHODS))

    exp, ctx = _expression(layer, field if field not in names else '"%s"' % field.replace('"', '""'))
    values, numeric = set(), True
    for feat in layer.getFeatures():
        ctx.setFeature(feat)
        v = _value(exp.evaluate(ctx))
        if v is None:
            continue
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            numeric = False
        values.add(v if isinstance(v, (int, float, str, bool)) else str(v))
        if len(values) > 5000:
            break
    if privacy.is_private(layer) and (not values or (mode != "graduated" and not numeric and len(values) > 60)):
        raise ToolError("'%s' cannot be colored by '%s'." % (layer.name(), field))
    if not values:
        raise ToolError("'%s' has no values in '%s'." % (field, layer.name()))
    if mode == "auto":
        mode = "graduated" if numeric and len(values) > 12 else "categories"
    if mode not in ("categories", "graduated"):
        raise ToolError("mode must be auto, categories or graduated")
    if mode == "graduated" and not numeric:
        raise ToolError("'%s' is not numeric, so use mode 'categories'." % field)
    if mode == "categories" and len(values) > 60:
        count = "too many" if privacy.is_private(layer) else str(len(values))
        raise ToolError("'%s' has %s different values; too many for categories. Use mode 'graduated' "
                        "for numbers, or a coarser field." % (field, count))

    restore = history.style_snapshot(layer)
    base = _base_symbol(layer)
    ramp_name = args.get("color_ramp") or ("random" if mode == "categories" else "YlOrRd")
    ramp = _color_ramp(ramp_name, bool(args.get("reverse")))
    if mode == "categories":
        cats = []
        for v in sorted(values, key=lambda x: (str(type(x)), x)):
            cats.append(QgsRendererCategory(v, base.clone(), str(v)))
        renderer = QgsCategorizedSymbolRenderer(field, cats)
        renderer.updateColorRamp(ramp)
        legend = [c.label() for c in renderer.categories()]
    else:
        from qgis.core import (QgsClassificationEqualInterval, QgsClassificationJenks,
                               QgsClassificationPrettyBreaks, QgsClassificationQuantile,
                               QgsClassificationStandardDeviation)
        renderer = QgsGraduatedSymbolRenderer(field)
        renderer.setSourceSymbol(base.clone())
        renderer.setClassificationMethod({
            "jenks": QgsClassificationJenks, "quantile": QgsClassificationQuantile,
            "equal": QgsClassificationEqualInterval, "pretty": QgsClassificationPrettyBreaks,
            "stddev": QgsClassificationStandardDeviation}[method]())
        renderer.setSourceColorRamp(ramp)
        renderer.updateClasses(layer, classes)
        renderer.updateColorRamp(ramp)
        legend = [r.label() for r in renderer.ranges()]
    layer.setRenderer(renderer)
    _refresh(layer)
    history.record("Color %s by %s" % (layer.name(), field), restore)
    if privacy.is_private(layer):
        legend = "hidden: the layer is private"
    return {"layer": layer.name(), "mode": mode, "field": field, "color_ramp": ramp_name,
            "classes": legend}


def t_set_labels(args):
    from qgis.core import (QgsPalLayerSettings, QgsTextBufferSettings, QgsTextFormat,
                           QgsVectorLayerSimpleLabeling)
    layer = resolve_layer(args.get("layer"), "vector")
    restore = history.style_snapshot(layer)
    if args.get("enabled") is False:
        layer.setLabelsEnabled(False)
        _refresh(layer)
        history.record("Labels off " + layer.name(), restore)
        return {"layer": layer.name(), "labels": "off"}
    field = (args.get("field") or "").strip()
    if not field:
        raise ToolError("field is required (a field name or an expression).")
    names = [f.name() for f in layer.fields()]
    is_expr = field not in names
    if is_expr and QgsExpression(field).hasParserError():
        raise ToolError("'%s' is not a field or a valid expression. Fields: %s" % (field, ", ".join(names)))
    if is_expr:
        _guard_expression(field, layer)
    color = args.get("color") or "#1F2621"
    if not QColor(color).isValid():
        raise ToolError("color '%s' is not a color." % color)
    fmt = QgsTextFormat()
    fmt.setSize(float(args.get("size", 9)))
    fmt.setColor(QColor(color))
    if args.get("halo", True):
        buf = QgsTextBufferSettings()
        buf.setEnabled(True)
        buf.setSize(0.8)
        buf.setColor(QColor("#FFFFFF"))
        fmt.setBuffer(buf)
    pal = QgsPalLayerSettings()
    pal.fieldName = field
    pal.isExpression = is_expr
    pal.setFormat(fmt)
    layer.setLabeling(QgsVectorLayerSimpleLabeling(pal))
    layer.setLabelsEnabled(True)
    _refresh(layer)
    history.record("Labels on " + layer.name(), restore)
    return {"layer": layer.name(), "labels": field}


def t_undo(args):
    h = history.history()
    label = h.undo()
    if label is None:
        return {"undone": None, "note": "There is nothing to undo."}
    return {"undone": label, "next_undo": h.last_label()}

# --------------------------------------------------------------------- map

_PAGES = {"A4": (297, 210), "A3": (420, 297), "A5": (210, 148), "LETTER": (279.4, 215.9)}


def _enum(owner, scoped, member, flat=None):
    """owner.scoped.member on new PyQt, owner.member (or flat) on old."""
    try:
        return getattr(getattr(owner, scoped), member)
    except AttributeError:
        return getattr(owner, flat or member)


def _label_item(layout, text, size, bold=False, color="#1F2621"):
    from qgis.core import QgsLayoutItemLabel
    from qgis.PyQt.QtGui import QFont
    item = QgsLayoutItemLabel(layout)
    item.setText(text)
    font = QFont("Segoe UI" if os.name == "nt" else "Sans Serif")
    font.setPointSizeF(size)
    font.setBold(bold)
    try:
        from qgis.core import QgsTextFormat
        fmt = QgsTextFormat.fromQFont(font)
        fmt.setSize(size)
        fmt.setColor(QColor(color))
        item.setTextFormat(fmt)
    except (ImportError, AttributeError):  # QGIS < 3.24
        item.setFont(font)
        item.setFontColor(QColor(color))
    layout.addLayoutItem(item)
    return item


def _visible_extent():
    iface = _iface()
    if iface is not None:
        try:
            canvas = iface.mapCanvas()
            if not canvas.extent().isEmpty():
                return canvas.extent(), canvas.mapSettings().destinationCrs()
        except Exception:
            pass
    project = QgsProject.instance()
    crs = project.crs()
    rect = QgsRectangle()
    rect.setMinimal()
    for node in project.layerTreeRoot().findLayers():
        lyr = node.layer()
        if lyr is None or not node.isVisible():
            continue
        ext = lyr.extent()
        if lyr.crs() != crs:
            try:
                ext = QgsCoordinateTransform(lyr.crs(), crs, project).transformBoundingBox(ext)
            except Exception:
                continue
        rect.combineExtentWith(ext)
    if rect.isEmpty():
        raise ToolError("There is nothing visible to put on a map.")
    rect.scale(1.05)
    return rect, crs


def _guard_legend():
    """QGIS works out [% expressions %] in legend texts, also when they come from
    a layer name or a value in the data."""
    for node in QgsProject.instance().layerTreeRoot().findLayers():
        layer = node.layer()
        if layer is None:
            continue
        texts = [layer.name(), node.name()]
        renderer = layer.renderer() if isinstance(layer, QgsVectorLayer) else None
        if renderer is not None:
            texts += [item.label() for item in renderer.legendSymbolItems()]
        for text in texts:
            bad = protect.forbidden_in_text(text) if "[%" in text else None
            if bad:
                raise _forbidden_error(bad)


def t_export_map(args):
    import datetime
    from qgis.core import (QgsLayoutExporter, QgsLayoutItemLegend, QgsLayoutItemMap,
                           QgsLayoutItemPage, QgsLayoutItemPicture, QgsLayoutItemScaleBar,
                           QgsLayoutPoint, QgsLayoutSize, QgsPrintLayout, QgsSymbolLayerUtils)
    project = QgsProject.instance()
    title = (args.get("title") or project.title() or "Map").strip()
    subtitle = (args.get("subtitle") or "").strip()
    # [% ... %] in a layout label is an expression; the AI app's text is only text
    title, subtitle = title.replace("[%", "[ %"), subtitle.replace("[%", "[ %")
    path = (args.get("path") or "").strip()
    if not path:
        safe = re.sub(r"[^\w\- ]+", "", title).strip() or "map"
        path = os.path.join(os.path.expanduser("~"), "Documents", "QMCP", safe + ".pdf")
    ext = os.path.splitext(path)[1].lower()
    if ext not in (".pdf", ".png", ".jpg", ".jpeg"):
        raise ToolError("path must end in .pdf, .png or .jpg")
    page_name = (args.get("page") or "A4").upper()
    if page_name not in _PAGES:
        raise ToolError("page must be one of: " + ", ".join(_PAGES))
    portrait = (args.get("orientation") or "landscape").lower() == "portrait"
    with_legend = args.get("legend", True)
    extent, crs = _visible_extent()
    if with_legend:
        _guard_legend()

    exists = not _remote_values(path) and os.path.exists(path)
    if not _confirm("Save a map file?",
                    "An AI app wants to save the map \u201c%s\u201d as a %s file:" % (title, ext[1:].upper()),
                    path + ("   (exists: it will be replaced)" if exists else "")):
        return _declined("saving a map file")

    w, h = _PAGES[page_name]
    if portrait:
        w, h = h, w
    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    orient = _enum(QgsLayoutItemPage, "Orientation", "Portrait" if portrait else "Landscape")
    layout.pageCollection().page(0).setPageSize(page_name if page_name != "LETTER" else "Letter", orient)
    names = {lay.name() for lay in project.layoutManager().layouts()}
    name, n = "QMCP \u2013 " + title, 2
    while name in names:
        name, n = "QMCP \u2013 %s (%d)" % (title, n), n + 1
    layout.setName(name)

    m = 10.0
    top = m + (17 if subtitle else 12)
    legend_w = 58.0 if with_legend else 0.0
    head = _label_item(layout, title, 20, True)
    head.attemptMove(QgsLayoutPoint(m, m - 2))
    head.attemptResize(QgsLayoutSize(w - 2 * m, 10))
    if subtitle:
        sub = _label_item(layout, subtitle, 10.5, False, "#5C675E")
        sub.attemptMove(QgsLayoutPoint(m, m + 8.5))
        sub.attemptResize(QgsLayoutSize(w - 2 * m, 6))

    map_item = QgsLayoutItemMap(layout)
    map_item.attemptMove(QgsLayoutPoint(m, top))
    map_w, map_h = w - 2 * m - (legend_w + 4 if with_legend else 0), h - top - m - 7
    map_item.attemptResize(QgsLayoutSize(map_w, map_h))
    map_item.setCrs(crs)
    map_item.setFrameEnabled(True)
    map_item.setFrameStrokeColor(QColor("#8A938A"))
    layout.addLayoutItem(map_item)
    map_item.zoomToExtent(extent)

    if with_legend:
        legend = QgsLayoutItemLegend(layout)
        legend.setTitle("Legend")
        legend.setLinkedMap(map_item)
        try:
            legend.setLegendFilterByMapEnabled(True)
        except AttributeError:
            pass
        layout.addLayoutItem(legend)
        legend.attemptMove(QgsLayoutPoint(w - m - legend_w, top))
        legend.setResizeToContents(True)

    bar = QgsLayoutItemScaleBar(layout)
    bar.setStyle("Single Box")
    bar.setLinkedMap(map_item)
    bar.applyDefaultSize()
    layout.addLayoutItem(bar)
    bar.attemptMove(QgsLayoutPoint(m + 4, top + map_h - 14))

    arrow_svg = QgsSymbolLayerUtils.svgSymbolNameToPath("arrows/NorthArrow_02.svg", project.pathResolver())
    if arrow_svg and os.path.exists(arrow_svg):
        arrow = QgsLayoutItemPicture(layout)
        arrow.setPicturePath(arrow_svg)
        layout.addLayoutItem(arrow)
        arrow.attemptResize(QgsLayoutSize(11, 14))
        arrow.attemptMove(QgsLayoutPoint(m + map_w - 15, top + 4))
        try:
            arrow.setLinkedMap(map_item)
        except AttributeError:
            pass

    foot = _label_item(layout, "%s  \u00b7  %s  \u00b7  Made with QGIS" % (
        crs.authid() or crs.description(), datetime.date.today().isoformat()), 7.5, False, "#8A938A")
    foot.attemptMove(QgsLayoutPoint(m, h - m - 4))
    foot.attemptResize(QgsLayoutSize(w - 2 * m, 5))

    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    exporter = QgsLayoutExporter(layout)
    if ext == ".pdf":
        result = exporter.exportToPdf(path, QgsLayoutExporter.PdfExportSettings())
    else:
        settings_img = QgsLayoutExporter.ImageExportSettings()
        settings_img.dpi = int(args.get("dpi", 200))
        result = exporter.exportToImage(path, settings_img)
    success = _enum(QgsLayoutExporter, "ExportResult", "Success")
    if result != success:
        raise ToolError("QGIS could not write the map file (error code %s). Is the file open in "
                        "another program?" % int(result))
    out = {"saved": path, "page": "%s %s" % (page_name, "portrait" if portrait else "landscape"),
           "crs": crs.authid()}
    if args.get("keep_layout", True):
        project.layoutManager().addLayout(layout)

        def undo():
            lay = project.layoutManager().layoutByName(name)
            if lay is not None:
                project.layoutManager().removeLayout(lay)
        history.record("Add map layout " + name, undo)
        out["layout"] = name
        out["note"] = ("The page is also in Project > Layouts as '%s', where the user can "
                       "change it. The file is not deleted by undo." % name)
    return out

# --------------------------------------------------------------------------
# catalogue

def _schema(props, required=()):
    return {"type": "object", "properties": props, "required": list(required),
            "additionalProperties": False}


LAYER = {"type": "string", "description": "Layer name (as in the Layers panel) or layer id."}

TOOLS = [
    {
        "name": "qgis_info", "handler": t_qgis_info, "read_only": True,
        "title": "Project overview",
        "description": "QGIS version, project file and CRS, number of layers, the current map view and the active layer. Call this first.",
        "inputSchema": _schema({}),
    },
    {
        "name": "list_layers", "handler": t_list_layers, "read_only": True,
        "title": "List layers",
        "description": "All layers in the open project with id, type, geometry, CRS, feature count and visibility.",
        "inputSchema": _schema({}),
    },
    {
        "name": "layer_details", "handler": t_layer_details, "read_only": True,
        "title": "Layer details",
        "description": "Fields, CRS and its units, extent, source and more for one layer.",
        "inputSchema": _schema({"layer": LAYER}, ["layer"]),
    },
    {
        "name": "get_features", "handler": t_get_features, "read_only": True,
        "title": "Read features",
        "description": "Read attribute rows (and optionally WKT geometry) of a vector layer, with an optional QGIS expression filter.",
        "inputSchema": _schema({
            "layer": LAYER,
            "filter": {"type": "string", "description": "QGIS expression, e.g. \"floors\" >= 3"},
            "fields": {"type": "array", "items": {"type": "string"}, "description": "Only these fields."},
            "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 500},
            "include_geometry": {"type": "boolean", "default": False},
            "selected_only": {"type": "boolean", "default": False},
        }, ["layer"]),
    },
    {
        "name": "select_features", "handler": t_select_features,
        "title": "Select features",
        "description": "Select features of a vector layer with a QGIS expression (shown in yellow on the map).",
        "inputSchema": _schema({
            "layer": LAYER,
            "expression": {"type": "string", "description": "QGIS expression, e.g. \"type\" = 'school'"},
            "mode": {"type": "string", "enum": ["new", "add", "remove", "intersect"], "default": "new"},
        }, ["layer"]),
    },
    {
        "name": "buffer", "handler": t_buffer,
        "title": "Buffer",
        "description": "Make a buffer around a vector layer's features and add it to the map. Distances are in meters by default; layers in degrees are reprojected to a metric CRS automatically.",
        "inputSchema": _schema({
            "layer": LAYER,
            "distance": {"type": "number", "description": "Buffer distance, e.g. 5"},
            "unit": {"type": "string", "enum": ["meters", "layer"], "default": "meters",
                     "description": "'layer' uses the layer CRS units as they are."},
            "dissolve": {"type": "boolean", "default": False, "description": "Merge all buffers into one."},
            "segments": {"type": "integer", "default": 8},
            "selected_only": {"type": "boolean", "default": False},
            "output_name": {"type": "string"},
        }, ["layer", "distance"]),
    },
    {
        "name": "find_algorithms", "handler": t_find_algorithms, "read_only": True,
        "title": "Find Processing tools",
        "description": "Search the QGIS Processing Toolbox (QGIS, GDAL, GRASS, SAGA, plugins) by words, e.g. 'clip', 'dissolve', 'heatmap'.",
        "inputSchema": _schema({
            "query": {"type": "string"},
            "limit": {"type": "integer", "default": 25},
        }, ["query"]),
    },
    {
        "name": "algorithm_help", "handler": t_algorithm_help, "read_only": True,
        "title": "Processing tool help",
        "description": "Parameters (names, types, options, defaults) and outputs of one Processing algorithm. Call before run_algorithm.",
        "inputSchema": _schema({"algorithm": {"type": "string", "description": "e.g. native:clip"}}, ["algorithm"]),
    },
    {
        "name": "run_algorithm", "handler": t_run_algorithm,
        "title": "Run a Processing tool",
        "description": "Run any Processing algorithm. Layer parameters accept layer names. Outputs left out become temporary layers and are added to the map (preferred). Changing existing data, writing files or reaching the internet makes QGIS ask the user first.",
        "inputSchema": _schema({
            "algorithm": {"type": "string", "description": "e.g. native:clip"},
            "parameters": {"type": "object", "description": "Parameter name -> value, as algorithm_help lists them."},
            "load_outputs": {"type": "boolean", "default": True},
            "background": {"type": "boolean", "default": False, "description": "For work that may take minutes: return a job_id at once, then use check_job."},
            "output_name": {"type": "string", "description": "Name for the new layer(s)."},
        }, ["algorithm", "parameters"]),
    },
    {
        "name": "add_layer", "handler": t_add_layer,
        "title": "Add a layer",
        "description": "Open a file (GeoPackage, Shapefile, GeoJSON, GeoTIFF, Excel, CSV...) or a URL (XYZ tiles with {z}/{x}/{y}, WFS/OGR URLs) as a layer. For web addresses QGIS asks the user first.",
        "inputSchema": _schema({
            "source": {"type": "string", "description": "File path or URL. For one sheet or layer of a file: path|layername=Sheet1"},
            "name": {"type": "string"},
            "kind": {"type": "string", "enum": ["auto", "vector", "raster"], "default": "auto"},
        }, ["source"]),
    },
    {
        "name": "zoom_to", "handler": t_zoom_to,
        "title": "Zoom the map",
        "description": "Zoom the map to a layer, to its selected features, or (no layer) to everything.",
        "inputSchema": _schema({"layer": LAYER, "selected_only": {"type": "boolean", "default": False}}),
    },
    {
        "name": "set_style", "handler": t_set_style,
        "title": "Style a layer",
        "description": "Simple styling (one symbol for the whole layer; can be undone): fill/line color, outline color and width (mm), point size (mm), opacity (0-1).",
        "inputSchema": _schema({
            "layer": LAYER,
            "color": {"type": "string", "description": "e.g. #3cc8b4 or 'orange'"},
            "stroke_color": {"type": "string"},
            "stroke_width": {"type": "number"},
            "size": {"type": "number"},
            "opacity": {"type": "number", "minimum": 0, "maximum": 1},
        }, ["layer"]),
    },
    {
        "name": "set_visibility", "handler": t_set_visibility,
        "title": "Show or hide a layer",
        "description": "Tick or untick a layer in the Layers panel.",
        "inputSchema": _schema({"layer": LAYER, "visible": {"type": "boolean"}}, ["layer", "visible"]),
    },
    {
        "name": "rename_layer", "handler": t_rename_layer,
        "title": "Rename a layer",
        "description": "Change a layer's name in the project.",
        "inputSchema": _schema({"layer": LAYER, "new_name": {"type": "string"}}, ["layer", "new_name"]),
    },
    {
        "name": "map_image", "handler": t_map_image, "read_only": True,
        "title": "See the map",
        "description": "A PNG picture of the current QGIS map view, so you can check a result visually.",
        "inputSchema": _schema({
            "width": {"type": "integer", "default": 900},
            "height": {"type": "integer", "default": 600},
        }),
    },
    {
        "name": "remove_layer", "handler": t_remove_layer, "destructive": True,
        "title": "Remove a layer",
        "description": "Remove a layer from the project (the file on disk stays). QGIS may ask the user first.",
        "inputSchema": _schema({"layer": LAYER}, ["layer"]),
    },
    {
        "name": "save_project", "handler": t_save_project, "destructive": True,
        "title": "Save the project",
        "description": "Save the QGIS project (to its file, or to a new .qgz path). QGIS may ask the user first.",
        "inputSchema": _schema({"path": {"type": "string"}}),
    },
    {
        "name": "run_pyqgis", "handler": t_run_pyqgis, "destructive": True,
        "title": "Run PyQGIS code",
        "description": "Run Python code inside QGIS (iface, QgsProject, processing and qgis.core names are ready; print() output and a variable named result come back). Off unless the user switched it on; the user approves every run.",
        "inputSchema": _schema({"code": {"type": "string"}}, ["code"]),
    },
    {
        "name": "calculate_field", "handler": t_calculate_field,
        "title": "Calculate a column",
        "description": "Add a new column or fill an existing one with a QGIS expression, e.g. field 'area_m2' = '$area' or 'height' = '\"floors\" * 3'. $area and $length are in m\u00b2 and m. Memory layers change at once; for layers stored in a file QGIS asks the user first. Can be undone.",
        "inputSchema": _schema({
            "layer": LAYER,
            "field": {"type": "string", "description": "Column name; created if it does not exist."},
            "expression": {"type": "string", "description": "QGIS expression for the value."},
            "field_type": {"type": "string", "enum": ["auto", "integer", "decimal", "text", "date", "boolean"], "default": "auto"},
            "filter": {"type": "string", "description": "Only features matching this expression."},
            "selected_only": {"type": "boolean", "default": False},
        }, ["layer", "field", "expression"]),
    },
    {
        "name": "field_stats", "handler": t_field_stats, "read_only": True,
        "title": "Column statistics",
        "description": "Summary of a column or expression: count, sum, mean, median, min, max, std dev for numbers; most common values for text. Optional filter.",
        "inputSchema": _schema({
            "layer": LAYER,
            "field": {"type": "string"},
            "expression": {"type": "string", "description": "Instead of field, e.g. $area"},
            "filter": {"type": "string"},
            "selected_only": {"type": "boolean", "default": False},
        }, ["layer"]),
    },
    {
        "name": "style_by_field", "handler": t_style_by_field,
        "title": "Color by a column",
        "description": "Color a vector layer by a column: 'categories' (one color per value, for types/names) or 'graduated' (classes for numbers). 'auto' picks for you. Color ramps: YlOrRd, Viridis, Blues, Greens, Reds, Spectral, RdYlGn, Magma, random and the rest of the QGIS default style. Can be undone.",
        "inputSchema": _schema({
            "layer": LAYER,
            "field": {"type": "string", "description": "Column name or expression."},
            "mode": {"type": "string", "enum": ["auto", "categories", "graduated"], "default": "auto"},
            "classes": {"type": "integer", "default": 5, "minimum": 2, "maximum": 12},
            "method": {"type": "string", "enum": ["jenks", "quantile", "equal", "pretty", "stddev"], "default": "jenks"},
            "color_ramp": {"type": "string"},
            "reverse": {"type": "boolean", "default": False},
        }, ["layer", "field"]),
    },
    {
        "name": "set_labels", "handler": t_set_labels,
        "title": "Labels",
        "description": "Show labels from a column or expression on a vector layer (with a white halo), or switch them off with enabled=false. Can be undone.",
        "inputSchema": _schema({
            "layer": LAYER,
            "field": {"type": "string", "description": "Column name or expression, e.g. \"name\" || ' (' || \"floors\" || ')'"},
            "enabled": {"type": "boolean", "default": True},
            "size": {"type": "number", "default": 9, "description": "Text size in points."},
            "color": {"type": "string", "default": "#1F2621"},
            "halo": {"type": "boolean", "default": True},
        }, ["layer"]),
    },
    {
        "name": "export_map", "handler": t_export_map,
        "title": "Export a map (PDF/PNG)",
        "description": "Make a finished map page from the current map view - title, optional subtitle, legend, scale bar, north arrow, CRS and date - and save it as PDF, PNG or JPG. Without a path it goes to Documents/QMCP/<title>.pdf. QGIS asks the user before saving. The page is also added to the project's layouts so the user can edit it.",
        "inputSchema": _schema({
            "title": {"type": "string"},
            "subtitle": {"type": "string"},
            "path": {"type": "string", "description": "Ends in .pdf, .png or .jpg."},
            "page": {"type": "string", "enum": ["A4", "A3", "A5", "LETTER"], "default": "A4"},
            "orientation": {"type": "string", "enum": ["landscape", "portrait"], "default": "landscape"},
            "legend": {"type": "boolean", "default": True},
            "dpi": {"type": "integer", "default": 200, "description": "For PNG/JPG."},
            "keep_layout": {"type": "boolean", "default": True},
        }, ["title"]),
    },
    {
        "name": "undo", "handler": t_undo, "title": "Undo",
        "description": "Undo the last change made through QMCP (new layers, styles, labels, renames, visibility, selection, drawn, changed and deleted features, joins, layer order, calculated columns, removed layers). One step per call; saving the project and Python code cannot be undone.",
        "inputSchema": _schema({}),
    },
]

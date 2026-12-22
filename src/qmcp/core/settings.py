# -*- coding: utf-8 -*-
"""QMCP's user settings (stored in the QGIS profile through QgsSettings)."""

from qgis.core import QgsSettings

PREFIX = "qmcp/"
DEFAULT_PORT = 47821


def _get(key, default, typ):
    return QgsSettings().value(PREFIX + key, default, type=typ)


def _set(key, value):
    QgsSettings().setValue(PREFIX + key, value)


def ask_before_changes():
    return _get("ask_before_changes", True, bool)


def set_ask_before_changes(on):
    _set("ask_before_changes", bool(on))


def allow_python():
    return _get("allow_python", False, bool)


def set_allow_python(on):
    _set("allow_python", bool(on))


def autostart():
    return _get("autostart", True, bool)


def set_autostart(on):
    _set("autostart", bool(on))


def port():
    return _get("port", DEFAULT_PORT, int)


def set_port(value):
    _set("port", int(value))


def animations():
    return _get("animations", True, bool)


def set_animations(on):
    _set("animations", bool(on))


def dock_area():
    return _get("dock_area", "float", str)


def set_dock_area(value):
    _set("dock_area", value)


def background_tasks():
    """Run thread-safe Processing tools as QGIS background tasks (hidden setting)."""
    return _get("background_tasks", True, bool)

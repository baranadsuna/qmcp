# -*- coding: utf-8 -*-
"""QMCP: connect the AI apps on this computer to the open QGIS session over MCP."""


def classFactory(iface):  # noqa: N802 (QGIS API name)
    from .plugin import QMCPPlugin
    return QMCPPlugin(iface)

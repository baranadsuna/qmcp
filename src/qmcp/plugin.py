# -*- coding: utf-8 -*-
"""QMCP plugin entry: toolbar button, panel and the MCP server's life."""

import os

from qgis.PyQt.QtCore import QPoint, Qt, QTimer
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QDockWidget

try:  # Qt6 moved QAction to QtGui
    from qgis.PyQt.QtGui import QAction
except ImportError:
    from qgis.PyQt.QtWidgets import QAction

from qgis.core import QgsProject

from .core import clients, jobs, settings
from .core.history import history
from .core.server import QMCPServer

HERE = os.path.dirname(os.path.abspath(__file__))
DOCK_SIZE = (430, 660)


class QMCPDock(QDockWidget):
    def __init__(self, panel, parent=None):
        super().__init__("QMCP", parent)
        self.setObjectName("QMCPDock")
        self.setWidget(panel)
        self.setAllowedAreas(Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea)
        self.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetMovable
                         | QDockWidget.DockWidgetFeature.DockWidgetFloatable
                         | QDockWidget.DockWidgetFeature.DockWidgetClosable)


class QMCPPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.action = None
        self.dock = None
        self.panel = None
        self.server = None
        self.privacy = None

    # ----------------------------------------------------------- QGIS hooks
    def initGui(self):  # noqa: N802
        icon = QIcon(os.path.join(HERE, "icons", "icon.png"))
        self.action = QAction(icon, "QMCP", self.iface.mainWindow())
        self.action.setToolTip("QMCP — connect your AI apps to QGIS")
        self.action.triggered.connect(self.show_panel)
        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToWebMenu("&QMCP", self.action)

        self.server = QMCPServer()
        clients.install_bridge()
        # undo steps belong to one project; forget them when another one opens
        QgsProject.instance().cleared.connect(history().clear)
        try:  # right-click > Hide from AI apps, and lock icons in the Layers panel
            from .ui.privacy_menu import PrivacyMenu
            self.privacy = PrivacyMenu(self.iface)
        except Exception:  # never let this stop the plugin from loading
            self.privacy = None
        if settings.autostart():
            # after QGIS finished loading, so a slow start never blocks it
            QTimer.singleShot(0, self.server.start)

    def unload(self):
        try:
            QgsProject.instance().cleared.disconnect(history().clear)
        except (TypeError, RuntimeError):
            pass
        history().clear()
        jobs.unload()
        if self.privacy is not None:
            self.privacy.unload()
            self.privacy = None
        if self.server is not None:
            self.server.stop()
        if self.dock is not None:
            self.iface.removeDockWidget(self.dock)
            self.dock.deleteLater()
            self.dock = None
        if self.action is not None:
            self.iface.removePluginWebMenu("&QMCP", self.action)
            self.iface.removeToolBarIcon(self.action)
            self.action = None

    # ---------------------------------------------------------------- panel
    def show_panel(self):
        first = self.dock is None
        if first:
            from .ui.panel import QMCPPanel
            self.panel = QMCPPanel(self.server)
            self.dock = QMCPDock(self.panel, self.iface.mainWindow())
            area = settings.dock_area()
            where = Qt.DockWidgetArea.LeftDockWidgetArea if area == "left" else Qt.DockWidgetArea.RightDockWidgetArea
            self.iface.addDockWidget(where, self.dock)
            if area not in ("left", "right"):
                self._float_centered()
            self.dock.dockLocationChanged.connect(self._remember_area)
            self.dock.topLevelChanged.connect(self._remember_float)
        elif self.dock.isVisible() and not self.dock.isFloating():
            self.dock.raise_()
            return
        elif self.dock.isFloating() or settings.dock_area() == "float":
            self._float_centered()
        self.dock.show()
        self.dock.raise_()
        self.panel.play_intro()

    def _float_centered(self):
        self.dock.setFloating(True)
        w, h = DOCK_SIZE
        self.dock.resize(w, h)
        geo = self.iface.mainWindow().frameGeometry()
        self.dock.move(geo.center() - QPoint(w // 2, h // 2))

    def _remember_area(self, area):
        if self.dock is None or self.dock.isFloating():
            return
        if area == Qt.DockWidgetArea.LeftDockWidgetArea:
            settings.set_dock_area("left")
        elif area == Qt.DockWidgetArea.RightDockWidgetArea:
            settings.set_dock_area("right")

    def _remember_float(self, floating):
        if floating:
            settings.set_dock_area("float")

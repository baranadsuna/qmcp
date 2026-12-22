# -*- coding: utf-8 -*-
"""Plugin load / open panel / dock / unload with a stand-in QGIS main window.

Run:  python-qgis-ltr.bat tests/plugin_lifecycle_test.py
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))

from qgis.core import QgsApplication  # noqa: E402
from qgis.PyQt.QtCore import Qt  # noqa: E402
from qgis.PyQt.QtWidgets import QMainWindow, QToolBar  # noqa: E402

app = QgsApplication([], True)
app.initQgis()


class FakeIface:
    def __init__(self):
        self.win = QMainWindow()
        self.win.resize(1400, 900)
        self.win.move(100, 80)
        self.bar = QToolBar()
        self.win.addToolBar(self.bar)
        self.win.show()

    def mainWindow(self):  # noqa: N802
        return self.win

    def addToolBarIcon(self, a):  # noqa: N802
        self.bar.addAction(a)

    def removeToolBarIcon(self, a):  # noqa: N802
        self.bar.removeAction(a)

    def addPluginToWebMenu(self, *_):  # noqa: N802
        pass

    def removePluginWebMenu(self, *_):  # noqa: N802
        pass

    def addDockWidget(self, area, dock):  # noqa: N802
        self.win.addDockWidget(area, dock)

    def removeDockWidget(self, dock):  # noqa: N802
        self.win.removeDockWidget(dock)


def pump(sec):
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


from qmcp import classFactory  # noqa: E402
from qmcp.core import settings  # noqa: E402

old_area = settings.dock_area()
settings.set_dock_area("float")
iface = FakeIface()
plugin = classFactory(iface)
plugin.initGui()
pump(0.3)
ok = True


def check(name, cond, info=""):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name + ("  " + info if info else ""))


check("server autostarts", plugin.server.is_running(), "port %s" % plugin.server.port)
plugin.show_panel()
pump(0.2)
dock = plugin.dock
check("panel floats", dock.isFloating())
c_dock = dock.frameGeometry().center()
c_win = iface.win.frameGeometry().center()
check("panel centered", abs(c_dock.x() - c_win.x()) < 40 and abs(c_dock.y() - c_win.y()) < 40,
      "dock %s / window %s" % ((c_dock.x(), c_dock.y()), (c_win.x(), c_win.y())))
check("intro playing", plugin.panel.stack.currentWidget() is plugin.panel.splash)
pump(3.0)
check("intro ends on main page", plugin.panel.stack.currentWidget() is plugin.panel.main)
allowed = dock.allowedAreas()
check("docks left/right only", bool(allowed & Qt.DockWidgetArea.LeftDockWidgetArea)
      and bool(allowed & Qt.DockWidgetArea.RightDockWidgetArea)
      and not bool(allowed & Qt.DockWidgetArea.TopDockWidgetArea))
dock.setFloating(False)
iface.win.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, dock)
pump(0.2)
check("docked area remembered", settings.dock_area() == "left", settings.dock_area())
plugin.unload()
pump(0.2)
check("unload stops server", not plugin.server.is_running())
settings.set_dock_area(old_area)
print("ALL PASS" if ok else "SOME FAILED")
app.exitQgis()

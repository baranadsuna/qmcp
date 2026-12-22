# -*- coding: utf-8 -*-
"""Right-click 'Hide from AI apps' and the lock icon in the Layers panel."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
from qgis.core import QgsApplication, QgsProject, QgsVectorLayer, QgsLayerTreeModel
app = QgsApplication([], True); app.initQgis()
from qgis.gui import QgsLayerTreeView
from qgis.PyQt.QtWidgets import QMainWindow
from qmcp.core import privacy
from qmcp.ui.privacy_menu import PrivacyMenu
ok = True


def check(name, cond):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name)

win = QMainWindow()
view = QgsLayerTreeView(); view.setModel(QgsLayerTreeModel(QgsProject.instance().layerTreeRoot()))
added = []; cur = [None]
class FakeIface:
    def layerTreeView(self): return view
    def mainWindow(self): return win
    def activeLayer(self): return cur[0]
    def addCustomActionForLayerType(self, a, menu, t, all_layers): added.append(a)
    def removeCustomActionForLayerType(self, a): added.remove(a); return True
lyr = QgsVectorLayer("Point?crs=EPSG:5253", "secret", "memory"); QgsProject.instance().addMapLayer(lyr)
lyr2 = QgsVectorLayer("Point?crs=EPSG:5253", "other", "memory"); QgsProject.instance().addMapLayer(lyr2)
pm = PrivacyMenu(FakeIface())
node = QgsProject.instance().layerTreeRoot().findLayer(lyr.id())
cur[0] = lyr; pm._sync(lyr)
added[0].setChecked(True)
check("marked", privacy.is_private(lyr)); check("lock icon on layer", len(view.indicators(node)) == 1); check("others checked too", all(a.isChecked() for a in added))
cur[0] = lyr2; pm._sync(lyr2); check("menu unchecked on other layer", not added[0].isChecked())
QgsProject.instance().removeMapLayer(lyr2.id()); check("still marked after another layer removed", len(view.indicators(node)) == 1)
cur[0] = lyr; pm._sync(lyr); check("menu checked on secret", added[0].isChecked())
added[0].setChecked(False)
check("unmarked", not privacy.is_private(lyr)); check("lock gone", len(view.indicators(node)) == 0)
privacy.set_private(lyr, True); pm.refresh()
pm.unload(); check("actions removed", len(added) == 0); check("lock removed on unload", len(view.indicators(node)) == 0)
print("ALL PASS" if ok else "SOME FAILED")
app.exitQgis()
sys.exit(0 if ok else 1)

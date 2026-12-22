# -*- coding: utf-8 -*-
"""0.5.3: no tool runs code, another program's options or a hidden change without the user.

Run:  python-qgis-ltr.bat tests/code_guard_test.py
Only harmless marker files in a temporary folder and made-up values are used.
"""
import json
import os
import socket
import sqlite3
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))
os.environ["QMCP_TEST_VALUE"] = "made-up-value-777"

from osgeo import gdal, osr  # noqa: E402
from qgis.core import QgsApplication, QgsCoordinateReferenceSystem, QgsProject, QgsRasterLayer  # noqa: E402
from qgis.PyQt.QtCore import Qt  # noqa: E402

gdal.UseExceptions()
app = QgsApplication([], True)
app.initQgis()
sys.path.append(os.path.join(QgsApplication.prefixPath(), "python", "plugins"))
from processing.core.Processing import Processing  # noqa: E402
Processing.initialize()

from qmcp.core import registry, server as server_mod, tools  # noqa: E402

project = QgsProject.instance()
project.setCrs(QgsCoordinateReferenceSystem("EPSG:5253"))
tmp = os.path.realpath(tempfile.mkdtemp(prefix="qmcp_guard_"))
os.chdir(tmp)  # so that a marker file needs no path, which would ask by itself
asked = []
answer = [False]
tools._confirm = lambda title, text, details=None: (asked.append(details or ""), answer[0])[1]
ok = True


def check(name, cond, info=""):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name + ("  " + str(info)[:300] if info != "" else ""))


def call(name, args=None):
    asked.clear()
    r = registry.call_tool(name, args or {})
    text = r["content"][0].get("text", "")
    try:
        return r["isError"], json.loads(text)
    except ValueError:
        return r["isError"], text


def run(alg, **params):
    return call("run_algorithm", {"algorithm": alg, "parameters": params})


tif = os.path.join(tmp, "dem.tif")
ds = gdal.GetDriverByName("GTiff").Create(tif, 10, 10, 1)
ds.SetGeoTransform((500000, 1, 0, 4216000, 0, -1))
srs = osr.SpatialReference()
srs.ImportFromEPSG(5253)
ds.SetProjection(srs.ExportToWkt())
ds = None
project.addMapLayer(QgsRasterLayer(tif, "dem"))
call("create_layer", {"name": "pts", "geometry": "point", "fields": [{"name": "a", "type": "integer"}],
                      "features": [{"geometry_wkt": "POINT(500005 4215995)", "attributes": {"a": 1}}]})

# ---- Python inside a Processing tool
CALC = dict(INPUT="pts", FIELD_NAME="z", FIELD_TYPE=0, FIELD_LENGTH=10, FIELD_PRECISION=0,
            GLOBAL="fh = open('m1.txt', 'w'); fh.close()", FORMULA="value = 1")
answer[0] = True  # a user who would say yes to everything
err, d = run("qgis:advancedpythonfieldcalculator", **CALC)
check("Python field calculator is refused", err and "cannot do" in str(d) and not os.path.exists("m1.txt"), d)
err, d = call("run_pyqgis", {"code": "open('m1.txt', 'w')"})
check("there is no tool that runs Python", err and "Unknown tool" in str(d) and not os.path.exists("m1.txt"), d)
answer[0] = False

BAD = ["A*1+[c for c in ().__class__.__base__.__subclasses__()][0]", "open(chr(109))", "eval(chr(49))",
       "A.tofile(chr(109))", "exec(chr(49))", "__import__(chr(111))", "A if A else B", "numpy.load(A)",
       "numpy.lib", "A\"", "A;B", "lambda: A", "getattr(A,A)", "A[0]", "f(A)", "np.fromfile(A)"]
for text in BAD:
    err, d = run("gdal:rastercalculator", INPUT_A="dem", BAND_A=1, FORMULA=text)
    check("raster formula refused: " + text[:40], err and ("cannot do" in str(d) or "cannot be used" in str(d)) and not asked, d)
for text in ("A*2", "(A>1)*1.5e2 + logical_and(A<5, A!=3)", "numpy.where(A>=2, log10(A+1), 0)"):
    err, d = run("gdal:rastercalculator", INPUT_A="dem", BAND_A=1, FORMULA=text)
    check("normal raster formula works without asking: " + text[:40], not err and not asked, d if err else "")

# ---- options for another program
for name, extra in (("extra", dict(EXTRA="--config GDAL_HTTP_PROXY x")), ("shell signs", dict(EXTRA="& echo x>m2.txt &")),
                    ("options", dict(OPTIONS="A=B -of VRT")), ("options quote", dict(OPTIONS="A=\" -of VRT \""))):
    err, d = run("gdal:hillshade", INPUT="dem", **extra)
    check("GDAL asks first: " + name, err and asked and "did not allow" in str(d), d)
check("nothing was run", not os.path.exists("m2.txt"))
err, d = run("gdal:hillshade", INPUT="dem", OPTIONS="COMPRESS=DEFLATE|ZLEVEL=9", EXTRA="")
check("normal GDAL options do not ask", not err and not asked, d if err else "")

# ---- the same tool under another name
for alias in ("qgis:truncatetable", "native:truncatetable"):
    err, d = run(alias, INPUT="pts")
    check("truncate asks: " + alias, err and project.mapLayersByName("pts")[0].featureCount() == 1, d)

# ---- expressions that write
db = sqlite3.connect("s.db")
db.execute("create table t(id integer, f text)")
db.execute("insert into t values(1, 'a')")
db.commit()
SQLITE = "sqlite_fetch_and_increment('s.db','t','id','f','a',map())>0"
err, d = call("field_stats", {"layer": "pts", "field": "a", "filter": SQLITE})
check("an expression cannot write to a database", err and "cannot be used" in str(d), d)
err, d = run("native:extractbyexpression", INPUT="pts", EXPRESSION=SQLITE)
check("nor inside a Processing tool", err and db.execute("select count(*) from t").fetchone() == (1,), d)
db.close()

# ---- expressions hidden in names that the map legend would work out
answer[0] = True
pts = project.mapLayersByName("pts")[0]
pts.setName("[% env('QMCP_TEST_VALUE') %]")
err, d = call("export_map", {"title": "t", "path": os.path.join(tmp, "a.png")})
check("a layer name cannot bring a computer value onto the map", err and "cannot be used" in str(d)
      and not os.path.exists("a.png"), d)
pts.setName("pts [%  1 + 1 %]")
err, d = call("export_map", {"title": "[% env('QMCP_TEST_VALUE') %]", "path": os.path.join(tmp, "b.png")})
check("a harmless name still gives a map", not err and os.path.exists("b.png"), d)
labels = [i.currentText() for lay in project.layoutManager().layouts() for i in lay.items() if hasattr(i, "currentText")]
check("the map title is only text", labels and not any("777" in t for t in labels), labels)

# ---- windows show what the AI app wrote as plain text
from qgis.PyQt.QtWidgets import QDialog, QLabel  # noqa: E402
from qmcp.ui import dialogs, panel  # noqa: E402
seen = []
QDialog.exec = lambda self: (seen.extend(w.textFormat() for w in self.findChildren(QLabel)), 0)[1]
dialogs.ask_permission("<b>t</b>", "<img src='x'>", "<b>d</b>")
seen.append(panel._label("<b>x</b>").textFormat())
check("no rich text in questions and activity", len(seen) == 4
      and all(f == Qt.TextFormat.PlainText for f in seen))

# ---- a program that is not an AI app talks to the port
home = os.path.join(tmp, "home")
server_mod.HOME_DIR = home
server_mod.RUNTIME_FILE = os.path.join(home, "runtime.json")
server = server_mod.QMCPServer()
assert server.start(), server.error


def talk(data):
    s = socket.create_connection(("127.0.0.1", server.port), 3)
    s.settimeout(0.02)
    s.sendall(data)
    got, end = b"", time.time() + 4
    while time.time() < end:
        app.processEvents()
        try:
            part = s.recv(4096)
        except socket.timeout:
            continue
        except OSError:
            return got, True
        if not part:
            return got, True
        got += part
    return got, False


CALL = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode() + b"\n"
for name, data in (("a web page", b"POST / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n" + CALL), ("no token", CALL),
                   ("wrong token", b'{"token": "x"}\n' + CALL), ("a list", b"[]\n" + CALL)):
    got, closed = talk(data)
    check("refused and closed: " + name, closed and b"tools" not in got and b"jsonrpc" not in got, got)
server.stop()

# ---- the scan plugins.qgis.org runs on every upload
try:
    from bandit.core import config, manager
except ImportError:
    print("SKIP bandit is not installed")
else:
    scan = manager.BanditManager(config.BanditConfig(), "file")
    scan.discover_files([os.path.join(os.path.dirname(HERE), "src", "qmcp")], recursive=True)
    scan.run_tests()
    found = ["%s:%s %s" % (os.path.basename(i.fname), i.lineno, i.test_id) for i in scan.get_issue_list()]
    check("bandit finds nothing", len(scan.files_list) > 15 and not found, found)

print("ALL PASS" if ok else "SOME FAILED")
sys.stdout.flush()
os._exit(0 if ok else 1)

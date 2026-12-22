# -*- coding: utf-8 -*-
"""The activity log: every step an AI app made, for the user's own report.

It lives in memory and is lost when QGIS closes. A file is written only when
the user presses "Save report" in the Activity tab. Nothing is sent anywhere.
"""

import html
import json
import time

from qgis.core import Qgis, QgsProject

from . import protect

MAX_ROWS = 2000
_rows = []


def add(client, tool, args, ok, message, ms, changes):
    project = QgsProject.instance()
    _rows.append({
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "project": protect.clean(project.fileName()) or "(not saved)",
        "client": client or "",
        "tool": tool,
        "args": protect.clean(json.dumps(args or {}, ensure_ascii=False, indent=1, default=str))[:6000],
        "ok": bool(ok),
        "message": "" if ok else protect.clean(message)[:1000],
        "ms": int(ms),
        "changes": bool(changes),
    })
    del _rows[:-MAX_ROWS]


def rows():
    return list(_rows)


def clear():
    del _rows[:]


def report_html(version, client_names=None):
    """The log as one self-contained HTML page (no scripts, nothing loaded from the web)."""
    esc = html.escape
    names = client_names or {}
    project = QgsProject.instance()
    body = []
    for i, r in enumerate(_rows, 1):
        state = "Done" if r["ok"] else "Not done"
        body.append(
            "<tr class='%s'><td>%d</td><td>%s</td><td>%s</td><td><b>%s</b><br><small>%s</small></td>"
            "<td><pre>%s</pre></td><td>%s%s</td><td>%.2f s</td></tr>" % (
                "change" if r["changes"] else "read", i, esc(r["time"]),
                esc(names.get(r["client"], r["client"] or "AI app")), esc(r["tool"]),
                "changes the project or data" if r["changes"] else "reads only",
                esc(r["args"]), state,
                "<br><small>%s</small>" % esc(r["message"]) if r["message"] else "", r["ms"] / 1000.0))
    facts = [("Report made", time.strftime("%Y-%m-%d %H:%M:%S")),
             ("Project", protect.clean(project.fileName()) or "(not saved)"),
             ("Project CRS", project.crs().authid() or "(none)"),
             ("QGIS", Qgis.QGIS_VERSION), ("QMCP", version),
             ("Steps", "%d, of which %d change the project or data" % (
                 len(_rows), sum(1 for r in _rows if r["changes"])))]
    return """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>QMCP activity report</title>
<style>
body{font:14px/1.5 "Segoe UI",sans-serif;color:#1f2621;margin:32px;max-width:1200px}
h1{font-size:22px;margin:0 0 12px} dl{display:grid;grid-template-columns:120px 1fr;margin:0 0 20px}
dt{color:#5c675e} dd{margin:0} table{border-collapse:collapse;width:100%%}
th,td{border:1px solid #d5dad3;padding:6px 8px;text-align:left;vertical-align:top}
th{background:#eef1ec} pre{margin:0;white-space:pre-wrap;word-break:break-word;font-size:12px}
small{color:#5c675e} tr.read{color:#5c675e} p{max-width:760px}
</style></head><body>
<h1>QMCP activity report</h1>
<dl>%s</dl>
<table><thead><tr><th>#</th><th>Time</th><th>AI app</th><th>Tool</th><th>Parameters</th><th>Result</th>
<th>Duration</th></tr></thead><tbody>
%s
</tbody></table>
<p><small>Every step an AI app asked for in this QGIS session, in order, with the exact parameters. Undo made
with the button in QGIS is not listed. Keys and the home folder are hidden. The parameters can name layers and
attribute values: read the report before you share it.</small></p>
</body></html>
""" % ("".join("<dt>%s</dt><dd>%s</dd>" % (esc(k), esc(str(v))) for k, v in facts), "\n".join(body))

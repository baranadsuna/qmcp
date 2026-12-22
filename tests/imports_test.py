# -*- coding: utf-8 -*-
"""Every module imports on its own, no import circles, and an honest minimum QGIS version.

Run:  python-qgis-ltr.bat tests/imports_test.py
"""
import ast
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
PKG = os.path.join(SRC, "qmcp")
ok = True


def check(name, cond, info=""):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name + ("  " + str(info)[:400] if info else ""))


modules = {}
for folder, _dirs, files in os.walk(PKG):
    for f in files:
        if f.endswith(".py"):
            path = os.path.join(folder, f)
            name = os.path.relpath(path, SRC)[:-3].replace(os.sep, ".")
            is_pkg = name.endswith(".__init__")
            modules[name[:-9] if is_pkg else name] = (path, is_pkg)


def imports_of(name):
    """QMCP modules that ``name`` imports, also those imported inside functions."""
    path, is_pkg = modules[name]
    with open(path, encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names if a.name in modules}
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = name.split(".")
                parts = parts[:len(parts) - node.level + (1 if is_pkg else 0)]
                base = ".".join(parts + ([node.module] if node.module else []))
            for a in node.names:
                full = base + "." + a.name
                if full in modules:
                    found.add(full)
                elif base in modules:
                    found.add(base)
    return found - {name}


graph = {m: imports_of(m) for m in modules}


def circle(start):
    """The path from ``start`` back to itself, or None."""
    stack = [(start, [start])]
    seen = set()
    while stack:
        node, path = stack.pop()
        for nxt in graph[node]:
            if nxt == start:
                return path + [start]
            if nxt not in seen:
                seen.add(nxt)
                stack.append((nxt, path + [nxt]))
    return None


circles = [" -> ".join(c) for c in map(circle, sorted(graph)) if c]
check("the import graph was read", "qmcp.core.tools" in graph["qmcp.core.editing"])
check("no import circles", not circles, circles)


def alone(name):
    code = "import sys, importlib; sys.path.insert(0, sys.argv[1]); importlib.import_module(sys.argv[2])"
    p = subprocess.run([sys.executable, "-c", code, SRC, name], capture_output=True, text=True)
    return name, p.returncode, p.stderr.strip()[-300:]


with ThreadPoolExecutor(4) as pool:
    for name, code, err in pool.map(alone, sorted(modules)):
        check("imports alone: " + name, code == 0, err)

with open(os.path.join(PKG, "metadata.txt"), encoding="utf-8") as fh:
    minimum = re.search(r"^qgisMinimumVersion=(\d+)\.(\d+)", fh.read(), re.M)
# Qgis.ProcessingAlgorithmFlag and Qgis.FeatureRequestFlag came with 3.36, QMetaType fields with 3.38.
check("minimum QGIS version is 3.40 or newer", minimum and tuple(map(int, minimum.groups())) >= (3, 40))

print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)

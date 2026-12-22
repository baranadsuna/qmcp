# -*- coding: utf-8 -*-
"""The full list of tools, and the one door through which AI apps call them.

Imports go one way only: registry -> editing, extras -> tools. Nothing below
imports this module, so every module can be imported on its own.
"""

import json
import traceback

from . import editing, extras, protect, settings, tools
from .tools import ToolError, ToolResult

TOOLS = tools.TOOLS + editing.TOOLS + extras.TOOLS
BY_NAME = {t["name"]: t for t in TOOLS}


def mcp_tool_list():
    out = []
    for t in TOOLS:
        if t["name"] == "run_pyqgis" and not settings.allow_python():
            continue
        item = {"name": t["name"], "title": t["title"], "description": t["description"],
                "inputSchema": t["inputSchema"]}
        item["annotations"] = {
            "title": t["title"],
            "readOnlyHint": bool(t.get("read_only")),
            "destructiveHint": bool(t.get("destructive")),
            "openWorldHint": t["name"] in ("add_layer", "run_algorithm", "run_pyqgis"),
        }
        out.append(item)
    return out


def call_tool(name, arguments):
    """Run a tool and return an MCP CallToolResult dict, without keys or the home folder."""
    result = _call_tool(name, protect.expand_home(arguments or {}))
    for block in result["content"]:
        if block.get("type") == "text":
            block["text"] = protect.clean(block["text"])
    return result


def _call_tool(name, arguments):
    tool = BY_NAME.get(name)
    if tool is None:
        return {"content": [{"type": "text", "text": "Unknown tool '%s'." % name}], "isError": True}
    try:
        value = tool["handler"](arguments or {})
    except ToolError as err:
        return {"content": [{"type": "text", "text": str(err)}], "isError": True}
    except Exception as err:  # keep QGIS alive whatever happens
        return {"content": [{"type": "text", "text": "%s: %s\n%s" % (
            err.__class__.__name__, err, traceback.format_exc(limit=4))}], "isError": True}
    if isinstance(value, ToolResult):
        return {"content": value.content, "isError": value.is_error}
    text = json.dumps(value, ensure_ascii=False, indent=1, default=str)
    return {"content": [{"type": "text", "text": text}], "isError": False}

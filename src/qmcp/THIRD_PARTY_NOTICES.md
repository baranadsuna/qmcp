# Third-party notices

QMCP contains no code copied from other projects. It was written from scratch.

It uses, at run time, only what QGIS already ships:

- **QGIS / PyQGIS** (GPL-2.0-or-later), including the Processing framework.
- **Qt** through `qgis.PyQt` (LGPL/GPL, as bundled with QGIS).
- **Python standard library** (PSF License). The bridge that AI apps start (`bridge/qmcp_bridge.py`) uses the standard library only.

The protocol it speaks is the open **Model Context Protocol** (MCP) specification, <https://modelcontextprotocol.io>.

App names shown in the panel (Claude, Antigravity, Cursor, VS Code, Windsurf, Gemini CLI, Codex, LM Studio) are trademarks of their owners. QMCP ships none of their logos. Next to each installed app it shows the icon that the app itself installed on the user's computer (read at run time from the app's own program or Windows Store package, the same icon the Start menu shows), only to identify that app. Apps without an installed icon get a letter badge.

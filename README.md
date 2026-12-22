# QMCP

**Use QGIS from your AI app.** Type *"buffer the buildings by 5 m"* in Claude, Antigravity, Cursor, VS Code or Codex, and it happens on your QGIS map. One-click setup, no API key.

![QMCP panel](docs/screenshots/panel_apps.png)

## Three steps

1. Install QMCP in QGIS 3.40 or newer (Plugins › Manage and Install Plugins). It is marked experimental, so first switch on *Show also Experimental Plugins* in the Settings tab there. A ZIP file works too: *Install from ZIP*.
2. Click the green **Q** on the toolbar. The panel opens in the middle of QGIS. Drag it to the left or right edge to dock it there.
3. Press **Connect** next to your AI app, restart that app once, and ask it for something.

Things you can ask for:
- *"Which layers are open, and how many features does each have?"*
- *"Put a 5 m buffer around the buildings layer."*
- *"Select the parcels larger than 1000 m² and zoom to them."*
- *"Clip the roads to the district boundary and colour them orange."*

## How it works

```
AI app (Claude, Antigravity, Cursor, VS Code, Codex ...)
   │  starts it over stdio (MCP)
   ▼
~/.qmcp/bin/qmcp_bridge.py            standard-library Python (the one that ships with QGIS)
   │  127.0.0.1:<port> + session token from ~/.qmcp/runtime.json
   ▼
QMCP server inside QGIS                QTcpServer on the Qt main thread
   │
   ▼
PyQGIS / Processing                    results appear as new layers
```

## Tools the AI gets

`qgis_info`, `list_layers`, `layer_details`, `get_features`, `select_features`, `buffer`, `find_algorithms`, `algorithm_help`, `run_algorithm` (the whole Processing Toolbox), `add_layer`, `zoom_to`, `set_style`, `style_by_field`, `set_labels`, `export_map`, `create_layer`, `add_features`, `update_features`, `delete_features`, `join_table`, `style_raster`, `arrange_layers`, `check_job`, `cancel_job`, `calculate_field`, `field_stats`, `undo`, `set_visibility`, `rename_layer`, `map_image`, `remove_layer`\*, `save_project`\*, `run_pyqgis`\*\*.

\* QGIS asks you first (Settings › Ask before removing or saving).
\*\* Off by default. When you switch it on, QGIS shows you every piece of code and runs it only if you press Allow.

## Safety

- The server listens on 127.0.0.1 only. Each QGIS start makes a new random session token, and connections without it are closed.
- **Connect** writes one `qmcp` entry into the app's MCP config. A backup of that file is kept as `*.qmcp-<time>.bak`, and the three newest backups are kept.
- **Keys and files stay on your computer.** AI apps cannot use expressions that read environment variables, files or layer addresses. Keys, passwords, web layer addresses and your home folder are removed from every answer. Files that usually hold keys (`.env`, `*.pem`, AI app settings ...) are never opened, and QGIS asks you before a file outside the project folder is opened. Python code, if you switch it on, is not limited this way: read it before you press Allow.
- Processing tools that would run Python code (Advanced Python field calculator, GDAL raster calculator with anything but plain arithmetic) follow the same Python switch, and QGIS asks you before an AI app passes extra command line options to GDAL or a similar program.
- **Save report** (Activity tab) writes every step with its parameters to a page on your computer. Nothing is written or sent unless you press it.
- No API keys are needed. QMCP itself sends nothing to the internet. What the AI app reads from your layers (attributes, coordinates, map pictures) goes to that app's AI service, as with anything you share with it. Keep sensitive layers out of the project while you use an AI app.
- QGIS asks you first whenever an AI app wants to load data from a web, database or network-share address, run a tool that connects to the internet, write a file to disk, change a column of a layer stored in a file, or run a tool that changes existing data directly (Truncate table, SQL, PostgreSQL export and similar).
- **Private layers:** right-click a layer in the Layers panel and choose **Hide from AI apps**. A lock icon appears. AI apps can still run tools on it, but they cannot read its values, statistics or feature count and it is left out of map pictures; layers made from it are private too. While a project has private layers, AI apps cannot use expressions or SQL that read other layers (`aggregate`, `get_feature`, `overlay_*` ...). The mark is saved with the project.
- Every change an AI app makes can be undone, step by step: press **Undo** in the Activity tab or tell the AI "undo that". Saving the project and Python code cannot be undone.
- App icons in the panel are read from the apps installed on your computer. QMCP ships no third-party logos.

## Supported apps

| App | Config file QMCP edits |
|---|---|
| Claude (desktop) | `%APPDATA%\Claude\claude_desktop_config.json`, and the Microsoft Store copy under `%LOCALAPPDATA%\Packages\` if there is one |
| Claude Code | `~/.claude.json` |
| Antigravity | `~/.gemini/config/mcp_config.json` (or `~/.gemini/antigravity/mcp_config.json`) |
| Cursor | `~/.cursor/mcp.json` |
| VS Code | `%APPDATA%\Code\User\mcp.json` (`servers`) |
| Windsurf | `~/.codeium/windsurf/mcp_config.json` |
| Gemini CLI | `~/.gemini/settings.json` |
| Codex | `~/.codex/config.toml` |
| LM Studio | `~/.lmstudio/mcp.json` |

## Tests

```powershell
& "C:\Program Files\QGIS 3.44.14\bin\python-qgis-ltr.bat" tests\e2e_bridge_test.py
& "C:\Program Files\QGIS 3.44.14\bin\python-qgis-ltr.bat" tests\plugin_lifecycle_test.py
& "C:\Program Files\QGIS 3.44.14\apps\Python312\python.exe" tests\config_and_offline_test.py
```

The plugin itself is in `src/qmcp`; the other test files run the same way as the first.

## License

Copyright (C) 2026 Baran Adsuna. GNU General Public License, version 3 or (at your option) any later version. See [LICENSE](LICENSE).

# -*- coding: utf-8 -*-
"""Find the MCP-capable AI apps on this computer and register QMCP in them.

Registering means adding one entry named ``qmcp`` to the app's own MCP
configuration file. The entry starts the stdio bridge with a Python that
ships with QGIS. Nothing else in those files is changed; before the first
change QMCP keeps a backup copy next to the file.
"""

import glob
import json
import os
import re
import shutil
import sys
import time

SERVER_KEY = "qmcp"
HOME = os.path.expanduser("~")
QMCP_HOME = os.path.join(HOME, ".qmcp")
BRIDGE_TARGET = os.path.join(QMCP_HOME, "bin", "qmcp_bridge.py")
BRIDGE_SOURCE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "bridge", "qmcp_bridge.py")

IS_WIN = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"


def _appdata():
    return os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming")


def _user_config():
    if IS_WIN:
        return _appdata()
    if IS_MAC:
        return os.path.join(HOME, "Library", "Application Support")
    return os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config")


# ------------------------------------------------------------------ python

def bridge_python():
    """A Python 3 that can run the (standard library only) bridge."""
    candidates = []
    base = sys.exec_prefix or sys.prefix
    if IS_WIN:
        candidates += [os.path.join(base, "python.exe"), os.path.join(sys.prefix, "python.exe")]
    else:
        candidates += [os.path.join(base, "bin", "python3"), os.path.join(base, "bin", "python")]
    exe = sys.executable or ""
    if os.path.basename(exe).lower().startswith("python"):
        candidates.append(exe)
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    found = shutil.which("python3") or shutil.which("python")
    return found or "python3"


def install_bridge():
    """Copy the bridge to ~/.qmcp/bin so app configs survive plugin updates."""
    os.makedirs(os.path.dirname(BRIDGE_TARGET), exist_ok=True)
    try:
        with open(BRIDGE_SOURCE, "rb") as fh:
            new = fh.read()
        old = None
        if os.path.exists(BRIDGE_TARGET):
            with open(BRIDGE_TARGET, "rb") as fh:
                old = fh.read()
        if old != new:
            tmp = BRIDGE_TARGET + ".tmp"
            with open(tmp, "wb") as fh:
                fh.write(new)
            os.replace(tmp, BRIDGE_TARGET)
    except OSError:
        return False
    return True


def server_entry(client_key, vscode=False):
    entry = {"command": bridge_python(), "args": [BRIDGE_TARGET, "--client", client_key]}
    if vscode:
        entry = {"type": "stdio", **entry}
    return entry


# ----------------------------------------------------------------- clients

class Client:
    """One AI app. ``configs`` are candidate config files (first existing wins
    for reading; all existing ones are written so old and new app versions agree)."""

    def __init__(self, key, name, monogram, color, configs, detect, servers_key="mcpServers",
                 fmt="json", restart_hint="", cli=None, icons=()):
        self.key = key
        self.name = name
        self.monogram = monogram
        self.color = color
        self.configs = configs
        self.detect_paths = detect
        self.servers_key = servers_key
        self.fmt = fmt
        self.restart_hint = restart_hint
        self.cli = cli
        self.icons = icons

    # detection ---------------------------------------------------------
    def installed(self):
        for p in self.detect_paths:
            if "*" in p:
                if glob.glob(p):
                    return True
            elif os.path.exists(p):
                return True
        if self.cli and shutil.which(self.cli):
            return True
        return False

    def existing_configs(self):
        out = []
        for p in self.configs:
            out.extend(sorted(glob.glob(p)) if "*" in p else ([p] if os.path.exists(p) else []))
        return out

    def target_configs(self):
        existing = self.existing_configs()
        if existing:
            return existing
        first = self.configs[0]
        if "*" in first:
            matches = sorted(glob.glob(os.path.dirname(first)))
            return [os.path.join(m, os.path.basename(first)) for m in matches][:1]
        return [first]

    def icon_file(self):
        """The app's own icon file on this computer, or None."""
        for kind, value in self.icons:
            try:
                if kind == "msix":
                    found = _msix_logo(value)
                    if found:
                        return found
                elif kind == "file":
                    for path in (sorted(glob.glob(value)) if "*" in value else [value]):
                        if os.path.exists(path):
                            return path
            except Exception:  # an icon is never worth an error
                continue
        return None

    # status --------------------------------------------------------------
    def status(self):
        """'connected', 'outdated' (an entry points elsewhere, or one of the app's
        config files has none) or 'off'."""
        entries = [self._read_entry(path) for path in self.existing_configs()]

        def good(entry):
            return (entry is not None and BRIDGE_TARGET in (entry.get("args") or [])
                    and os.path.isfile(str(entry.get("command", ""))))
        if entries and all(good(e) for e in entries):
            return "connected"
        return "outdated" if any(e is not None for e in entries) else "off"

    def _read_entry(self, path):
        if self.fmt == "toml":
            text = _read_text(path)
            if text is None:
                return None
            m = re.search(r"^\[mcp_servers\.%s\]\s*$(.*?)(?=^\[|\Z)" % SERVER_KEY, text, re.M | re.S)
            if not m:
                return None
            body = m.group(1)
            cmd = re.search(r"^command\s*=\s*['\"](.*?)['\"]\s*$", body, re.M)
            args = re.findall(r"['\"](.*?)['\"]", (re.search(r"^args\s*=\s*\[(.*?)\]", body, re.M | re.S)
                                                   or re.match("()", "")).group(1))
            return {"command": cmd.group(1) if cmd else "", "args": args}
        data = _read_json(path)
        if not isinstance(data, dict):
            return None
        servers = data.get(self.servers_key) or {}
        entry = servers.get(SERVER_KEY) if isinstance(servers, dict) else None
        return entry if isinstance(entry, dict) else None

    # changes -------------------------------------------------------------
    def connect(self):
        install_bridge()
        entry = server_entry(self.key, vscode=(self.servers_key == "servers"))
        written = []
        for path in self.target_configs():
            if self.fmt == "toml":
                _write_toml_entry(path, entry)
            else:
                _write_json_entry(path, self.servers_key, entry)
            written.append(path)
        return written

    def disconnect(self):
        changed = []
        for path in self.existing_configs():
            if self.fmt == "toml":
                if _remove_toml_entry(path):
                    changed.append(path)
            elif _remove_json_entry(path, self.servers_key):
                changed.append(path)
        return changed


def all_clients():
    cfg = _user_config()
    local = os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local")
    progs = os.path.join(local, "Programs")
    apps = "/Applications"
    start_menu = os.path.join(_appdata(), "Microsoft", "Windows", "Start Menu", "Programs")
    claude_desktop_cfgs = [os.path.join(cfg, "Claude", "claude_desktop_config.json")]
    claude_detect = [os.path.join(cfg, "Claude")]
    if IS_WIN:
        # Claude from the Microsoft Store may keep its own copy of the file here
        claude_desktop_cfgs += [os.path.join(local, "Packages", family, "LocalCache", "Roaming", "Claude",
                                             "claude_desktop_config.json")
                                for family in ("AnthropicPBC.Claude_*", "Claude_*")]
        claude_detect += [os.path.join(local, "AnthropicClaude"),
                          os.path.join(local, "Packages", "AnthropicPBC.Claude_*"),
                          os.path.join(local, "Packages", "Claude_*")]
    vscode_user = os.path.join(cfg, "Code", "User")
    return [
        Client("claude_desktop", "Claude", "C", "#D97757", claude_desktop_cfgs, claude_detect,
               restart_hint="Quit Claude from the tray and open it again.",
               icons=[("msix", "AnthropicPBC.Claude"), ("msix", "Claude"),
                      ("file", os.path.join(local, "AnthropicClaude", "claude.exe")),
                      ("file", os.path.join(start_menu, "Anthropic", "Claude.lnk")),
                      ("file", os.path.join(apps, "Claude.app"))]),
        Client("claude_code", "Claude Code", "CC", "#C46A4A",
               [os.path.join(HOME, ".claude.json")],
               [os.path.join(HOME, ".claude.json"), os.path.join(HOME, ".claude")],
               restart_hint="Start a new Claude Code session.", cli="claude"),
        Client("antigravity", "Antigravity", "AG", "#4C8BF5",
               [os.path.join(HOME, ".gemini", "config", "mcp_config.json"),
                os.path.join(HOME, ".gemini", "antigravity", "mcp_config.json")],
               [os.path.join(HOME, ".gemini", "antigravity"), os.path.join(HOME, ".gemini", "config")],
               restart_hint="In Antigravity open MCP Servers and press Refresh, or restart it.",
               icons=[("file", os.path.join(progs, "Antigravity", "Antigravity.exe")),
                      ("file", os.path.join(start_menu, "Antigravity.lnk")),
                      ("file", os.path.join(apps, "Antigravity.app"))]),
        Client("cursor", "Cursor", "Cu", "#6B7280",
               [os.path.join(HOME, ".cursor", "mcp.json")], [os.path.join(HOME, ".cursor")],
               restart_hint="Cursor picks it up in Settings > MCP (toggle it on).",
               icons=[("file", os.path.join(progs, "cursor", "Cursor.exe")),
                      ("file", os.path.join(apps, "Cursor.app"))]),
        Client("vscode", "VS Code", "VS", "#2F80ED",
               [os.path.join(vscode_user, "mcp.json")], [vscode_user], servers_key="servers",
               restart_hint="In VS Code run 'MCP: List Servers' and start qmcp (Copilot agent mode uses it).",
               icons=[("file", os.path.join(progs, "Microsoft VS Code", "Code.exe")),
                      ("file", r"C:\Program Files\Microsoft VS Code\Code.exe"),
                      ("file", os.path.join(apps, "Visual Studio Code.app"))]),
        Client("windsurf", "Windsurf", "W", "#0F9F8F",
               [os.path.join(HOME, ".codeium", "windsurf", "mcp_config.json")],
               [os.path.join(HOME, ".codeium", "windsurf")],
               restart_hint="Press Refresh in Windsurf's MCP panel.",
               icons=[("file", os.path.join(progs, "Windsurf", "Windsurf.exe")),
                      ("file", os.path.join(apps, "Windsurf.app"))]),
        Client("gemini_cli", "Gemini CLI", "G", "#7B6CF6",
               [os.path.join(HOME, ".gemini", "settings.json")], [os.path.join(HOME, ".gemini", "settings.json")],
               restart_hint="Start a new gemini session.", cli="gemini"),
        Client("codex", "Codex", "Cx", "#10A37F",
               [os.path.join(HOME, ".codex", "config.toml")], [os.path.join(HOME, ".codex")],
               fmt="toml", restart_hint="Start a new Codex session.",
               icons=[("msix", "OpenAI.Codex"), ("file", os.path.join(apps, "Codex.app"))]),
        Client("lm_studio", "LM Studio", "LM", "#6E56CF",
               [os.path.join(HOME, ".lmstudio", "mcp.json")], [os.path.join(HOME, ".lmstudio")],
               restart_hint="LM Studio reloads mcp.json by itself.",
               icons=[("file", os.path.join(progs, "LM Studio", "LM Studio.exe")),
                      ("file", os.path.join(apps, "LM Studio.app"))]),
    ]


def _msix_logo(family_prefix):
    """Largest logo PNG of an installed Windows Store (MSIX) app, read from the
    app's own install folder through the per-user package registry."""
    if not IS_WIN:
        return None
    import winreg
    import xml.etree.ElementTree as ET
    base = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages"
    roots = []
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base) as key:
        i = 0
        while True:
            try:
                name = winreg.EnumKey(key, i)
            except OSError:
                break
            i += 1
            if name.startswith(family_prefix + "_"):
                try:
                    with winreg.OpenKey(key, name) as sub:
                        roots.append(winreg.QueryValueEx(sub, "PackageRootFolder")[0])
                except OSError:
                    pass
    for root in sorted(roots, reverse=True):
        manifest = os.path.join(root, "AppxManifest.xml")
        if not os.path.exists(manifest):
            continue
        # The package logo (Properties/Logo) is drawn on its own background;
        # tile logos are often white shapes meant for a coloured tile.
        tree = ET.parse(manifest)
        groups = [[], [], []]
        for el in tree.iter():
            if el.tag.endswith("}Logo") and el.text:
                groups[0].append(el.text)
            if el.attrib.get("Square44x44Logo"):
                groups[1].append(el.attrib["Square44x44Logo"])
            if el.attrib.get("Square150x150Logo"):
                groups[2].append(el.attrib["Square150x150Logo"])
        # Best of all: the icon Windows itself draws on light backgrounds.
        light = []
        for rel in groups[1]:
            stem, ext = os.path.splitext(os.path.join(root, rel.replace("/", os.sep)))
            light += glob.glob(glob.escape(stem) + "*altform-lightunplated" + ext)
        if light:
            return max(light, key=os.path.getsize)
        best = None
        for group in groups:
            best_size = -1
            for rel in group:
                stem, ext = os.path.splitext(os.path.join(root, rel.replace("/", os.sep)))
                for cand in glob.glob(glob.escape(stem) + "*" + ext):
                    if "contrast" in cand.lower():
                        continue
                    size = os.path.getsize(cand)
                    if size > best_size:
                        best, best_size = cand, size
            if best:
                break
        if best:
            return best
    return None


# ------------------------------------------------------------- file helpers

def _read_text(path):
    try:
        with open(path, encoding="utf-8-sig") as fh:
            return fh.read()
    except OSError:
        return None


def _read_json(path):
    text = _read_text(path)
    if text is None:
        return None
    if not text.strip():
        return {}
    try:
        return json.loads(text)
    except ValueError:
        # VS Code style files may hold comments / trailing commas.
        cleaned = re.sub(r"^\s*//.*$", "", text, flags=re.M)
        cleaned = re.sub(r",(\s*[}\]])", r"\1", cleaned)
        try:
            return json.loads(cleaned)
        except ValueError:
            raise ValueError("%s is not valid JSON; QMCP did not touch it." % path)


def _backup(path):
    if not os.path.exists(path):
        return
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dst = "%s.qmcp-%s.bak" % (path, stamp)
    try:
        shutil.copy2(path, dst)
    except OSError:
        pass
    # keep the three newest backups
    olds = sorted(glob.glob(glob.escape(path) + ".qmcp-*.bak"))
    for old in olds[:-3]:
        try:
            os.remove(old)
        except OSError:
            pass


def _atomic_write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".qmcp-tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    if os.path.exists(path):
        shutil.copymode(path, tmp)  # a file only its owner may read stays that way
    os.replace(tmp, path)


def _write_json_entry(path, servers_key, entry):
    data = _read_json(path)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ValueError("%s does not hold a JSON object; QMCP did not touch it." % path)
    servers = data.get(servers_key)
    if not isinstance(servers, dict):
        servers = {}
    if servers.get(SERVER_KEY) == entry:
        return
    _backup(path)
    servers[SERVER_KEY] = entry
    data[servers_key] = servers
    _atomic_write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def _remove_json_entry(path, servers_key):
    data = _read_json(path)
    if not isinstance(data, dict):
        return False
    servers = data.get(servers_key)
    if not isinstance(servers, dict) or SERVER_KEY not in servers:
        return False
    _backup(path)
    del servers[SERVER_KEY]
    _atomic_write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return True


def _toml_str(value):
    if "'" not in value and "\n" not in value:
        return "'%s'" % value  # literal string: backslashes stay as they are
    return json.dumps(value)


_TOML_BLOCK = re.compile(r"^\[mcp_servers\.%s(\.[^\]]+)?\]\s*$.*?(?=^\[(?!mcp_servers\.%s[\].])|\Z)"
                         % (SERVER_KEY, SERVER_KEY), re.M | re.S)


def _write_toml_entry(path, entry):
    text = _read_text(path) or ""
    block = "[mcp_servers.%s]\ncommand = %s\nargs = [%s]\n" % (
        SERVER_KEY, _toml_str(entry["command"]), ", ".join(_toml_str(a) for a in entry["args"]))
    if block in text:
        return
    _backup(path)
    text = _TOML_BLOCK.sub("", text).rstrip()
    text = (text + "\n\n" if text else "") + block
    _atomic_write(path, text)


def _remove_toml_entry(path):
    text = _read_text(path)
    if text is None or not _TOML_BLOCK.search(text):
        return False
    _backup(path)
    _atomic_write(path, _TOML_BLOCK.sub("", text).rstrip() + "\n")
    return True


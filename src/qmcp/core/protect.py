# -*- coding: utf-8 -*-
"""Keeps keys, passwords and personal files on this computer away from AI apps.

* ``clean`` removes keys and the user's home folder from every text QMCP
  gives to an AI app (and from the activity log).
* ``forbidden_in_expression`` / ``forbidden_in_text`` find QGIS expression
  functions that read environment variables, files or layer addresses.
* ``local_paths``, ``is_sensitive`` and ``in_project_folder`` decide which
  files need the user's permission and which are never opened.
"""

import os
import re

from qgis.core import QgsExpression, QgsExpressionContextUtils, QgsProject
from qgis.PyQt.QtCore import QStandardPaths

HOME = os.path.expanduser("~")

# ------------------------------------------------------------------- text

_EQ = r"(?:=|%(?:25)*3D)"
_AMP = r"(?:&|%(?:25)*26)"
_START = r"(?:(?<=%3F)|(?<=%26)|(?<![A-Za-z]))"
_VALUE = r"(?:'[^']*'|(?:(?!%(?:25)*26)[^\s&'\"|\\])+)"
_NAMES = (r"api[_-]?key|access[_-]?token|auth[_-]?token|refresh[_-]?token|token|client[_-]?secret|secret"
          r"|password|passwd|pwd|signature|sig|subscription[_-]?key|x-amz-[a-z-]+|authcfg")
_NAMED = re.compile(r"%s(%s)(\s*%s\s*)%s" % (_START, _NAMES, _EQ, _VALUE), re.I)
_URL_KEY = re.compile(r"((?:\?|%%(?:25)*3F|%s)(?:key|tk|k|hash|auth)%s)%s" % (_AMP, _EQ, _VALUE), re.I)
_JSON_KEY = re.compile(r"((?:%s)\\?[\"']\s*:\s*\\?[\"'])[^\"'\\]+" % _NAMES, re.I)
_USERINFO = re.compile(r"(://)[^/\s:@\"]+:[^/\s@\"]+@")
_SHAPES = re.compile(
    r"\b(?:sk-[\w-]{16,}|gh[pousr]_\w{20,}|github_pat_\w{20,}|AIza[\w-]{30,}|AKIA[A-Z0-9]{16}"
    r"|[ps]k\.eyJ[\w.-]{16,}|eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]+|xox[abprs]-[\w-]{10,}|hf_\w{20,}"
    r"|Bearer\s+[\w.~+/-]{12,}=*)")
HIDDEN = "[hidden]"


def _home_forms():
    back = HOME.replace("/", "\\")
    forms = {HOME, back, back.replace("\\", "\\\\"), HOME.replace("\\", "/")}
    return sorted((f for f in forms if len(f) > 3), key=len, reverse=True)


_HOME_RE = re.compile("(?:%s)(?![\\w.-])" % "|".join(re.escape(f) for f in _home_forms()),
                      re.I if os.name == "nt" else 0)


def clean(text):
    """``text`` without keys, passwords and the user's home folder (shown as ~)."""
    text = _USERINFO.sub(r"\1%s@" % HIDDEN, str(text))
    text = _NAMED.sub(lambda m: m.group(1) + m.group(2) + HIDDEN, text)
    text = _URL_KEY.sub(lambda m: m.group(1) + HIDDEN, text)
    text = _JSON_KEY.sub(lambda m: m.group(1) + HIDDEN, text)
    text = _SHAPES.sub(HIDDEN, text)
    return _HOME_RE.sub("~", text)


def expand_home(value):
    """AI apps see the home folder as ~, so accept ~ in what they send."""
    if isinstance(value, str):
        return HOME + value[1:] if value.startswith(("~/", "~\\")) else value
    if isinstance(value, dict):
        return {k: expand_home(v) for k, v in value.items()}
    if isinstance(value, list):
        return [expand_home(v) for v in value]
    return value


# ------------------------------------------------------------ expressions

# These read environment variables, files on disk or layer addresses (which
# can hold keys), write to a database file, or hide such a call inside a text.
_FUNCTIONS = ("env", "eval", "eval_template", "var", "load_layer", "decode_uri", "layer_property",
              "file_exists", "file_size", "is_file", "is_directory", "exif", "exif_geotag",
              "sqlite_fetch_and_increment")
_CALL = re.compile(r"\b(%s)\b[\"`\]]?\s*\(" % "|".join(_FUNCTIONS), re.I)
_COMMENT = re.compile(r"/\*.*?\*/|--[^\n]*(?:\n|$)", re.S)


def _personal_variables():
    names = QgsExpressionContextUtils.globalScope().variableNames()
    return {n.lower() for n in names if not n.startswith("qgis_")}


def forbidden_in_expression(text):
    exp = QgsExpression(text)
    found = {str(f).lower() for f in exp.referencedFunctions()} & set(_FUNCTIONS)
    found |= {"@" + str(v) for v in exp.referencedVariables() if str(v).lower() in _personal_variables()}
    return found


def forbidden_in_text(text):
    """The same for a text that may be an expression, SQL or something else."""
    found = set()
    for form in (text, _COMMENT.sub(" ", text)):
        found |= {m.lower() for m in _CALL.findall(form)}
        low = form.lower()
        found |= {"@" + v for v in _personal_variables() if "@" + v in low}
    if not QgsExpression(text).hasParserError():
        found |= forbidden_in_expression(text)
    return found


# ------------------------------------------------------------------ files

_DRIVE = re.compile(r"(?<![A-Za-z])[A-Za-z]:[\\/]")
_SENSITIVE = re.compile(
    r"^(?:\.env.*|.*\.env|\.ssh|\.aws|\.azure|\.gnupg|\.kube|\.docker|\.qmcp|\.netrc|_netrc|\.npmrc|\.pypirc"
    r"|\.pgpass|pgpass\.conf|pg_service\.conf|\.git-credentials|\.claude|\.claude\.json|\.codex|\.gemini"
    r"|\.cursor|claude_desktop_config\.json|mcp(?:_config)?\.json|id_(?:rsa|dsa|ecdsa|ed25519).*"
    r"|.*\.(?:pem|key|pfx|p12|ppk|kdbx|jks|keystore|ini|cfg|conf|qgs~?|qgz~?|qlr)|.*(?:credential|secret|password|passwd|parola|sifre|\u015fifre"
    r"|api[_-]?key).*|.*tokens?\.(?:json|txt|csv)|qgis-auth.*|qgis[34]\.ini|login data.*|cookies.*)$", re.I)


def is_sensitive(path):
    """True for files that usually hold keys or passwords."""
    parts = re.split(r"[\\/|:?]+", path.strip().strip("'\""))
    return any(_SENSITIVE.match(p.strip().rstrip(". ")) for p in parts if p.strip())


def local_paths(value):
    """Every string inside ``value`` that points to a file or folder."""
    if isinstance(value, dict):
        return [x for v in value.values() for x in local_paths(v)]
    if isinstance(value, (list, tuple)):
        return [x for v in value for x in local_paths(v)]
    if not isinstance(value, str) or not value.strip():
        return []
    s = value.strip().strip("'\"")
    if s.startswith("<") or _DRIVE.search(s) or s.startswith(("/", "\\", "~", "../", "..\\", "./", ".\\")):
        return [value]
    try:
        if any(os.path.exists(p.split("|")[0]) for p in s.split(";") if p.strip()):
            return [value]
    except (OSError, ValueError):
        pass
    return []


def plain_path(source):
    """The normalized file path in a layer source, or None if it is not a plain path."""
    s = source.strip().strip("'\"").split("|")[0]
    if s.lower().startswith("file:///"):
        s = s[8:] if os.name == "nt" else s[7:]
    s = re.sub(r"^(?:/vsi(?:zip|gzip|tar)/)+", "", s, flags=re.I)
    if s.startswith("<") or len(_DRIVE.findall(s)) > 1 or ";" in s or (_DRIVE.search(s) and not _DRIVE.match(s)):
        return None
    try:
        return os.path.normcase(os.path.realpath(s))
    except (OSError, ValueError):
        return None


def _wide_folders():
    where = QStandardPaths.StandardLocation
    out = {HOME}
    for loc in (where.DesktopLocation, where.DocumentsLocation, where.DownloadLocation):
        out.update(QStandardPaths.standardLocations(loc))
    return {os.path.normcase(os.path.realpath(p)) for p in out if p}


def in_project_folder(source):
    """True for a file in the saved project's own folder. A project saved right on
    the Desktop, in Documents and the like does not open that whole folder."""
    home = QgsProject.instance().absolutePath()
    path = plain_path(source)
    if not home or path is None:
        return False
    home = os.path.normcase(os.path.realpath(home))
    if home in _wide_folders() or os.path.dirname(home) == home:
        return False
    return path.startswith(home.rstrip(os.sep) + os.sep)

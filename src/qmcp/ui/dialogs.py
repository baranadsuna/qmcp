# -*- coding: utf-8 -*-
"""The question QGIS asks before an AI app removes, saves or runs code."""

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from . import theme


def _main_window():
    try:
        from qgis.utils import iface
        return iface.mainWindow() if iface else None
    except Exception:
        return None


def ask_permission(title, text, details=None):
    parent = _main_window()
    if parent is not None:
        parent.raise_()
        parent.activateWindow()
    dlg = QDialog(parent)
    dlg.setObjectName("QMCPRoot")
    dlg.setStyleSheet(theme.QSS)
    dlg.setWindowTitle("QMCP")
    dlg.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    lay = QVBoxLayout(dlg)
    lay.setContentsMargins(22, 20, 22, 18)
    lay.setSpacing(10)
    head = QLabel(title)
    head.setTextFormat(Qt.TextFormat.PlainText)  # parts of these texts come from the AI app
    head.setObjectName("Title")
    head.setStyleSheet("font-size: 12.5pt;")
    lay.addWidget(head)
    body = QLabel(text)
    body.setTextFormat(Qt.TextFormat.PlainText)
    body.setWordWrap(True)
    body.setObjectName("Muted")
    lay.addWidget(body)
    if details:
        if "\n" in details or len(details) > 80:
            box = QPlainTextEdit(details)
            box.setReadOnly(True)
            box.setMinimumSize(460, 160)
            box.setStyleSheet("background:%s; border:1px solid %s; border-radius:8px; "
                              "font-family: Consolas, 'Courier New', monospace;" % (theme.BG_2, theme.LINE))
            lay.addWidget(box)
        else:
            extra = QLabel(details)
            extra.setTextFormat(Qt.TextFormat.PlainText)
            extra.setObjectName("Faint")
            extra.setWordWrap(True)
            lay.addWidget(extra)
    row = QHBoxLayout()
    row.addStretch(1)
    no = QPushButton("Don't allow")
    no.setObjectName("Ghost")
    yes = QPushButton("Allow")
    yes.setObjectName("Primary")
    no.clicked.connect(dlg.reject)
    yes.clicked.connect(dlg.accept)
    row.addWidget(no)
    row.addWidget(yes)
    lay.addSpacing(6)
    lay.addLayout(row)
    no.setDefault(True)
    return dlg.exec() == QDialog.DialogCode.Accepted

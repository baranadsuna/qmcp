# -*- coding: utf-8 -*-
"""The QMCP panel: server status, AI apps, activity and settings."""

from qgis.PyQt.QtCore import QEasingCurve, QPropertyAnimation, Qt, QUrl
from qgis.PyQt.QtGui import QDesktopServices, QGuiApplication
from qgis.PyQt.QtWidgets import (
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..core import clients as clients_mod
from ..core import log, settings
from ..core.server import HOME_DIR
from . import theme
from ..core.history import history
from .widgets import AppBadge, Dot, LogoMark, Splash, Toggle

EXAMPLES = [
    "Put a 5 m buffer around the buildings layer",
    "Which layers are open, and how many features does each have?",
    "Select the parcels larger than 1000 m² and zoom to them",
    "Clip the roads to the district boundary and colour them orange",
]


def _label(text, name=None, wrap=False):
    lab = QLabel(text)
    lab.setTextFormat(Qt.TextFormat.PlainText)
    if name:
        lab.setObjectName(name)
    lab.setWordWrap(wrap)
    return lab


def _card(name="Card"):
    f = QFrame()
    f.setObjectName(name)
    return f


class ClientCard(QFrame):
    def __init__(self, client, panel):
        super().__init__()
        self.client = client
        self.panel = panel
        self.setObjectName("Card")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(12)
        lay.addWidget(AppBadge(client.monogram, client.color, client.icon_file()))
        text = QVBoxLayout()
        text.setSpacing(2)
        self.name = _label(client.name)
        self.name.setStyleSheet("font-weight: 600; font-size: 10pt;")
        row = QHBoxLayout()
        row.setSpacing(2)
        self.dot = Dot(size=7)
        self.state = _label("", "Muted")
        row.addWidget(self.dot)
        row.addWidget(self.state, 1)
        text.addWidget(self.name)
        text.addLayout(row)
        lay.addLayout(text, 1)
        self.button = QPushButton()
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.clicked.connect(self._clicked)
        lay.addWidget(self.button)
        self.refresh()

    def refresh(self, live=()):
        try:
            status = self.client.status()
        except ValueError as err:
            status = "error"
            self.setToolTip(str(err))
        if self.client.key in live:
            self.dot.set_state(theme.GREEN)
            self.state.setText("Live now — talking to QGIS")
        elif status == "connected":
            self.dot.set_state(theme.GREEN_LIGHT)
            self.state.setText("Connected · restart the app once")
            self.state.setToolTip(self.client.restart_hint)
        elif status == "outdated":
            self.dot.set_state(theme.AMBER)
            self.state.setText("Old entry — press Repair")
        elif status == "error":
            self.dot.set_state(theme.DANGER)
            self.state.setText("Its settings file could not be read")
        else:
            self.dot.set_state(theme.FAINT)
            self.state.setText("Not connected")
        if status == "connected" or self.client.key in live:
            self.button.setText("Disconnect")
            self.button.setObjectName("Ghost")
        elif status == "outdated":
            self.button.setText("Repair")
            self.button.setObjectName("Primary")
        else:
            self.button.setText("Connect")
            self.button.setObjectName("Soft")
        self.button.setEnabled(status != "error")
        self.button.style().unpolish(self.button)
        self.button.style().polish(self.button)

    def _clicked(self):
        try:
            if self.button.text() == "Disconnect":
                self.client.disconnect()
                self.panel.toast("%s disconnected." % self.client.name)
            else:
                paths = self.client.connect()
                self.panel.toast("%s connected. %s" % (self.client.name, self.client.restart_hint),
                                 detail="Written to: " + "; ".join(paths))
        except (OSError, ValueError) as err:
            QMessageBox.warning(self, "QMCP", str(err))
        self.panel.refresh_clients()


class ActivityRow(QFrame):
    def __init__(self, item, client_names):
        super().__init__()
        self.setObjectName("Card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 9)
        lay.setSpacing(2)
        top = QHBoxLayout()
        top.setSpacing(8)
        ok = item.get("ok")
        mark = _label("✓" if ok else "✕")
        mark.setStyleSheet("color:%s; font-weight:700;" % (theme.GREEN if ok else theme.DANGER))
        tool = _label(item.get("tool", ""))
        tool.setStyleSheet("font-weight:600;")
        who = _label(client_names.get(item.get("client"), item.get("client") or "AI app"), "Faint")
        when = _label("%s · %s" % (item.get("time", ""), _ms(item.get("ms", 0))), "Faint")
        top.addWidget(mark)
        top.addWidget(tool)
        top.addWidget(who)
        top.addStretch(1)
        top.addWidget(when)
        lay.addLayout(top)
        if item.get("summary"):
            lay.addWidget(_label(item["summary"], "Muted", wrap=True))
        if not ok and item.get("message"):
            msg = _label(item["message"], wrap=True)
            msg.setStyleSheet("color:%s;" % theme.DANGER)
            lay.addWidget(msg)


def _ms(ms):
    return "%d ms" % ms if ms < 1000 else "%.1f s" % (ms / 1000.0)


class QMCPPanel(QWidget):
    def __init__(self, server, parent=None):
        super().__init__(parent)
        self.server = server
        self.clients = clients_mod.all_clients()
        self.client_names = {c.key: c.name for c in self.clients}
        self.cards = []
        self.history = []
        self.setObjectName("QMCPRoot")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(theme.QSS)
        self.setMinimumWidth(330)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack)
        self.splash = Splash()
        self.splash.finished.connect(self._show_main)
        self.main = QWidget()
        self.stack.addWidget(self.splash)
        self.stack.addWidget(self.main)
        self._build_main()
        self.stack.setCurrentWidget(self.main)

        server.status_changed.connect(self.refresh_status)
        server.activity.connect(self.add_activity)
        self.refresh_status()

    # ------------------------------------------------------------ building
    def _build_main(self):
        lay = QVBoxLayout(self.main)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(14)

        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(LogoMark(42))
        titles = QVBoxLayout()
        titles.setSpacing(0)
        titles.addWidget(_label("QMCP", "Title"))
        titles.addWidget(_label("Connect your AI apps to QGIS", "Subtitle"))
        head.addLayout(titles, 1)
        lay.addLayout(head)

        # server strip
        strip = _card("Status")
        self.strip = strip
        s = QHBoxLayout(strip)
        s.setContentsMargins(12, 9, 10, 9)
        s.setSpacing(8)
        self.server_dot = Dot(size=9)
        self.server_text = _label("", None)
        self.server_text.setStyleSheet("font-weight:600;")
        self.server_sub = _label("", "Faint")
        col = QVBoxLayout()
        col.setSpacing(0)
        col.addWidget(self.server_text)
        col.addWidget(self.server_sub)
        self.server_btn = QPushButton()
        self.server_btn.setObjectName("Ghost")
        self.server_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.server_btn.clicked.connect(self._toggle_server)
        s.addWidget(self.server_dot)
        s.addLayout(col, 1)
        s.addWidget(self.server_btn)
        lay.addWidget(strip)

        # tabs
        bar = QFrame()
        bar.setObjectName("TabBar")
        b = QHBoxLayout(bar)
        b.setContentsMargins(0, 0, 0, 0)
        b.setSpacing(18)
        self.pages = QStackedWidget()
        self.tab_buttons = []
        for i, name in enumerate(("Apps", "Activity", "Settings")):
            btn = QPushButton(name)
            btn.setObjectName("Tab")
            btn.setCheckable(True)
            btn.setAutoExclusive(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, k=i: self.show_page(k))
            b.addWidget(btn)
            self.tab_buttons.append(btn)
        b.addStretch(1)
        lay.addWidget(bar)
        self.pages.addWidget(self._scroll(self._build_apps()))
        self.pages.addWidget(self._scroll(self._build_activity()))
        self.pages.addWidget(self._scroll(self._build_settings()))
        lay.addWidget(self.pages, 1)

        self.toast_label = _label("", wrap=True)
        self.toast_label.setStyleSheet(
            "background:#EEF5E7; color:#2F5A1B; border:1px solid #CFE2BF; border-radius:5px; padding:7px 10px;")
        self.toast_label.hide()
        lay.addWidget(self.toast_label)
        self.show_page(0)

    def _scroll(self, inner):
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setWidget(inner)
        return area

    def _build_apps(self):
        page = QWidget()
        self.apps_layout = QVBoxLayout(page)
        self.apps_layout.setContentsMargins(0, 2, 4, 2)
        self.apps_layout.setSpacing(8)
        self.apps_layout.addWidget(_label("AI apps on this computer", "Section"))
        self.found_box = QVBoxLayout()
        self.found_box.setSpacing(8)
        self.apps_layout.addLayout(self.found_box)
        self.more_btn = QPushButton()
        self.more_btn.setObjectName("Link")
        self.more_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.more_btn.clicked.connect(self._toggle_more)
        self.apps_layout.addWidget(self.more_btn)
        self.missing_box = QVBoxLayout()
        self.missing_box.setSpacing(8)
        self.missing_wrap = QWidget()
        self.missing_wrap.setLayout(self.missing_box)
        self.missing_box.setContentsMargins(0, 0, 0, 0)
        self.missing_wrap.hide()
        self.apps_layout.addWidget(self.missing_wrap)

        self.apps_layout.addSpacing(6)
        hint = _card("Hint")
        h = QVBoxLayout(hint)
        h.setContentsMargins(14, 12, 14, 12)
        h.setSpacing(6)
        h.addWidget(_label("Try it", "Section"))
        h.addWidget(_label("Connect an app, restart it once, then write to it:", "Muted", wrap=True))
        self.example = _label("", wrap=True)
        self.example.setStyleSheet("font-size:10.5pt; font-weight:600; color:%s;" % theme.GREEN_DARK)
        self.example.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        h.addWidget(self.example)
        row = QHBoxLayout()
        nxt = QPushButton("Another example")
        nxt.setObjectName("Link")
        nxt.setCursor(Qt.CursorShape.PointingHandCursor)
        nxt.clicked.connect(self._next_example)
        cp = QPushButton("Copy")
        cp.setObjectName("Link")
        cp.setCursor(Qt.CursorShape.PointingHandCursor)
        cp.clicked.connect(lambda: (QGuiApplication.clipboard().setText(self.example.text()),
                                    self.toast("Copied. Paste it into your AI app.")))
        row.addWidget(nxt)
        row.addStretch(1)
        row.addWidget(cp)
        h.addLayout(row)
        self._example_i = 0
        self.example.setText(EXAMPLES[0])
        self.apps_layout.addWidget(hint)
        note = _label("Connect adds one entry named “qmcp” to that app's MCP settings "
                      "(a backup of the file is kept). QMCP itself sends nothing to the internet; "
                      "what the AI app reads from your layers goes to that app's AI service. "
                      "To keep a layer's data away from AI apps, right-click it in the Layers "
                      "panel and choose “Hide from AI apps”.", "Faint", wrap=True)
        self.apps_layout.addWidget(note)
        self.apps_layout.addStretch(1)
        self._fill_clients()
        return page

    def _build_activity(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 2, 4, 2)
        lay.setSpacing(8)
        lay.addWidget(_label("What AI apps did in QGIS", "Section"))
        top = QHBoxLayout()
        self.undo_btn = QPushButton("↶  Undo")
        self.undo_btn.setObjectName("Soft")
        self.undo_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.undo_btn.clicked.connect(self._undo)
        top.addWidget(self.undo_btn)
        history().changed.connect(self._undo_state)
        self._undo_state()
        self.report_btn = QPushButton("Save report")
        self.report_btn.setObjectName("Soft")
        self.report_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.report_btn.setToolTip("Save every step with its parameters as a page on your computer")
        self.report_btn.clicked.connect(self._save_report)
        top.addWidget(self.report_btn)
        clear = QPushButton("Clear")
        clear.setObjectName("Link")
        clear.setCursor(Qt.CursorShape.PointingHandCursor)
        clear.clicked.connect(self._clear_activity)
        top.addStretch(1)
        top.addWidget(clear)
        lay.addLayout(top)
        self.empty = QWidget()
        e = QVBoxLayout(self.empty)
        e.setContentsMargins(0, 30, 0, 0)
        e.setSpacing(10)
        mark = LogoMark(46)
        eff = QGraphicsOpacityEffect(mark)
        eff.setOpacity(0.45)
        mark.setGraphicsEffect(eff)
        e.addWidget(mark, 0, Qt.AlignmentFlag.AlignHCenter)
        msg = _label("Nothing yet.\nAsk your AI app to do something in QGIS\nand every step shows up here.",
                     "Muted", wrap=True)
        msg.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        e.addWidget(msg)
        lay.addWidget(self.empty)
        self.activity_box = QVBoxLayout()
        self.activity_box.setSpacing(8)
        lay.addLayout(self.activity_box)
        lay.addStretch(1)
        return page

    def _setting(self, lay, title, text, toggle):
        card = _card()
        row = QHBoxLayout(card)
        row.setContentsMargins(12, 10, 12, 10)
        row.setSpacing(12)
        col = QVBoxLayout()
        col.setSpacing(2)
        t = _label(title)
        t.setStyleSheet("font-weight:600;")
        col.addWidget(t)
        col.addWidget(_label(text, "Muted", wrap=True))
        row.addLayout(col, 1)
        row.addWidget(toggle, 0, Qt.AlignmentFlag.AlignTop)
        lay.addWidget(card)

    def _build_settings(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 2, 4, 2)
        lay.setSpacing(8)
        lay.addWidget(_label("Server", "Section"))
        t_auto = Toggle(settings.autostart())
        t_auto.toggled.connect(settings.set_autostart)
        self._setting(lay, "Start with QGIS", "AI apps can reach QGIS as soon as QGIS is open.", t_auto)

        card = _card()
        row = QHBoxLayout(card)
        row.setContentsMargins(12, 10, 12, 10)
        col = QVBoxLayout()
        col.setSpacing(2)
        t = _label("Port")
        t.setStyleSheet("font-weight:600;")
        col.addWidget(t)
        col.addWidget(_label("Local port only (127.0.0.1). Used after the next start.", "Muted", wrap=True))
        row.addLayout(col, 1)
        spin = QSpinBox()
        spin.setRange(1024, 65535)
        spin.setValue(settings.port())
        spin.valueChanged.connect(settings.set_port)
        row.addWidget(spin, 0, Qt.AlignmentFlag.AlignTop)
        lay.addWidget(card)

        lay.addSpacing(6)
        lay.addWidget(_label("Safety", "Section"))
        t_ask = Toggle(settings.ask_before_changes())
        t_ask.toggled.connect(settings.set_ask_before_changes)
        self._setting(lay, "Ask before removing or saving",
                      "QGIS asks you before an AI app removes a layer, saves the project or "
                      "changes features in a file.", t_ask)
        t_py = Toggle(settings.allow_python())
        t_py.toggled.connect(self._python_toggled)
        self._setting(lay, "Let AI apps run Python code",
                      "Advanced. Adds the run_pyqgis tool; you approve every piece of code "
                      "before it runs. Restart the AI app after changing this.", t_py)

        lay.addWidget(_label("Always on: AI apps never get keys, passwords, environment variables or web "
                             "layer addresses from QMCP, and QGIS asks you before they open a file "
                             "outside the project folder.", "Muted", wrap=True))

        lay.addSpacing(6)
        lay.addWidget(_label("Look", "Section"))
        t_anim = Toggle(settings.animations())
        t_anim.toggled.connect(settings.set_animations)
        self._setting(lay, "Opening animation", "Play the short logo intro when the panel opens.", t_anim)

        lay.addSpacing(6)
        folder = QPushButton("Open QMCP's folder")
        folder.setObjectName("Link")
        folder.setCursor(Qt.CursorShape.PointingHandCursor)
        folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(HOME_DIR)))
        lay.addWidget(folder)
        lay.addWidget(_label("QMCP %s · bridge: %s" % (self.server.version, clients_mod.BRIDGE_TARGET),
                             "Faint", wrap=True))
        lay.addStretch(1)
        return page

    # ------------------------------------------------------------- actions
    def show_page(self, index):
        self.pages.setCurrentIndex(index)
        self.tab_buttons[index].setChecked(True)
        if index == 0:
            self.refresh_clients()

    def play_intro(self):
        if not settings.animations():
            self.stack.setCurrentWidget(self.main)
            return
        self.stack.setCurrentWidget(self.splash)
        self.splash.play()

    def _show_main(self):
        self.stack.setCurrentWidget(self.main)
        eff = QGraphicsOpacityEffect(self.main)
        self.main.setGraphicsEffect(eff)
        anim = QPropertyAnimation(eff, b"opacity", self)
        anim.setDuration(360)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve(QEasingCurve.Type.OutCubic))
        anim.finished.connect(lambda: self.main.setGraphicsEffect(None))
        anim.start()
        self._fade = anim

    def _toggle_server(self):
        if self.server.is_running():
            self.server.stop()
        else:
            self.server.start()

    def _python_toggled(self, on):
        if on:
            ans = QMessageBox.question(
                self, "QMCP",
                "AI apps will be able to ask QGIS to run Python code.\n\n"
                "QGIS shows you each piece of code and runs it only if you press Allow. "
                "Switch this on only if you can read the code you approve.")
            if ans != QMessageBox.StandardButton.Yes:
                self.sender().setChecked(False)
                return
        settings.set_allow_python(on)

    def _next_example(self):
        self._example_i = (self._example_i + 1) % len(EXAMPLES)
        self.example.setText(EXAMPLES[self._example_i])

    def _toggle_more(self):
        self.missing_wrap.setVisible(not self.missing_wrap.isVisible())
        self._update_more_text()

    def _update_more_text(self):
        n = self.missing_box.count()
        self.more_btn.setVisible(n > 0)
        if self.missing_wrap.isVisible():
            self.more_btn.setText("Hide apps not found")
        else:
            self.more_btn.setText("Show %d more app%s (not found)" % (n, "" if n == 1 else "s"))

    def _fill_clients(self):
        for c in self.clients:
            card = ClientCard(c, self)
            self.cards.append(card)
            if c.installed():
                self.found_box.addWidget(card)
            else:
                self.missing_box.addWidget(card)
        if self.found_box.count() == 0:
            self.found_box.addWidget(_label("No MCP-capable AI app was found. Install one "
                                            "(Claude, Antigravity, Cursor, VS Code ...) and press "
                                            "Refresh, or connect one from the list below.", "Muted", wrap=True))
        self._update_more_text()

    def refresh_clients(self):
        live = set(self.server.live_clients())
        for card in self.cards:
            card.refresh(live)

    def refresh_status(self):
        if self.server.is_running():
            live = self.server.live_clients()
            self.server_dot.set_state(theme.GREEN)
            if live:
                names = ", ".join(self.client_names.get(k, k) for k in live)
                self.server_text.setText("Running · %s connected" % names)
            else:
                self.server_text.setText("Running · waiting for an AI app")
            self.server_sub.setText("127.0.0.1:%s · only this computer" % self.server.port)
            self.server_btn.setText("Stop")
            self._strip_style("StatusOn")
        else:
            self.server_dot.set_state(theme.DANGER if self.server.error else theme.FAINT)
            self.server_text.setText("Stopped")
            self.server_sub.setText(self.server.error or "AI apps cannot reach QGIS now")
            self.server_btn.setText("Start")
            self._strip_style("Status")
        self.refresh_clients()

    def _strip_style(self, name):
        if self.strip.objectName() != name:
            self.strip.setObjectName(name)
            self.strip.style().unpolish(self.strip)
            self.strip.style().polish(self.strip)

    def add_activity(self, item):
        self.history.insert(0, item)
        del self.history[200:]
        self.empty.hide()
        row = ActivityRow(item, self.client_names)
        self.activity_box.insertWidget(0, row)
        while self.activity_box.count() > 200:
            w = self.activity_box.takeAt(self.activity_box.count() - 1).widget()
            if w:
                w.deleteLater()
        eff = QGraphicsOpacityEffect(row)
        row.setGraphicsEffect(eff)
        anim = QPropertyAnimation(eff, b"opacity", row)
        anim.setDuration(420)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.finished.connect(lambda r=row: r.setGraphicsEffect(None))
        anim.start()
        row._anim = anim
        self.tab_buttons[1].setText("Activity · %d" % len(self.history))

    def _undo_state(self):
        label = history().last_label()
        self.undo_btn.setEnabled(label is not None)
        self.undo_btn.setToolTip(("Undo the last change: " + label) if label else "Nothing to undo")

    def _undo(self):
        try:
            label = history().undo()
        except Exception as err:  # keep the panel alive
            self.toast("Could not undo", str(err))
            return
        if label:
            self.toast("Undone: " + label)

    def _save_report(self):
        if not log.rows():
            self.toast("Nothing to save yet.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save the activity report", "QMCP report.html",
                                              "Web page (*.html)")
        if path:
            self.write_report(path)

    def write_report(self, path):
        if not path.lower().endswith((".html", ".htm")):
            path += ".html"
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(log.report_html(self.server.version, self.client_names))
        except OSError as err:
            QMessageBox.warning(self, "QMCP", "The report could not be saved: %s" % err)
            return
        self.toast("Report saved.", path)

    def _clear_activity(self):
        log.clear()
        while self.activity_box.count():
            w = self.activity_box.takeAt(0).widget()
            if w:
                w.deleteLater()
        self.history = []
        self.empty.show()
        self.tab_buttons[1].setText("Activity")

    def toast(self, text, detail=None):
        self.toast_label.setText(text)
        self.toast_label.setToolTip(detail or "")
        self.toast_label.show()
        from qgis.PyQt.QtCore import QTimer
        QTimer.singleShot(6000, self.toast_label.hide)

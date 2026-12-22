# -*- coding: utf-8 -*-
"""Small painted widgets of the QMCP panel."""

from qgis.PyQt.QtCore import (
    QEasingCurve,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from qgis.PyQt.QtGui import QColor, QFont, QPainter, QPen
from qgis.PyQt.QtWidgets import QAbstractButton, QSizePolicy, QWidget

from . import theme
from .logo import paint_logo


class LogoMark(QWidget):
    def __init__(self, size=36, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)

    def paintEvent(self, _event):  # noqa: N802
        p = QPainter(self)
        paint_logo(p, QRectF(self.rect()))
        p.end()


class AppBadge(QWidget):
    """The app's own icon, read from the app installed on this computer
    (QMCP ships no third-party logos). Falls back to the app's initials."""

    def __init__(self, text, color, icon_path=None, size=34, parent=None):
        super().__init__(parent)
        self.text = text
        self.color = QColor(color)
        self.pixmap = None
        self.setFixedSize(size, size)
        if icon_path:
            self.pixmap = _load_icon(icon_path, size)

    def paintEvent(self, _event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if self.pixmap is not None:
            pm = self.pixmap
            x = (self.width() - pm.width() / pm.devicePixelRatio()) / 2.0
            y = (self.height() - pm.height() / pm.devicePixelRatio()) / 2.0
            p.drawPixmap(QPointF(x, y), pm)
            p.end()
            return
        fill = QColor(self.color)
        fill.setAlpha(28)
        p.setPen(QPen(QColor(theme.LINE), 1))
        p.setBrush(fill)
        p.drawRoundedRect(r, 7, 7)
        f = QFont(self.font())
        f.setBold(True)
        f.setPointSizeF(9.5 if len(self.text) < 2 else 8.5)
        p.setFont(f)
        p.setPen(self.color.darker(125))
        p.drawText(r, int(Qt.AlignmentFlag.AlignCenter), self.text)
        p.end()


def _load_icon(path, size):
    """A crisp pixmap from a .png or from an .exe/.lnk/.app icon."""
    from qgis.PyQt.QtCore import QFileInfo
    from qgis.PyQt.QtGui import QIcon, QPixmap
    from qgis.PyQt.QtWidgets import QApplication, QFileIconProvider
    try:
        ratio = QApplication.instance().devicePixelRatio()
    except Exception:
        ratio = 1.0
    px = int(round(size * ratio))
    if path.lower().endswith(".png"):
        pm = QPixmap(path)
        if pm.isNull():
            return None
    else:
        icon = QFileIconProvider().icon(QFileInfo(path))
        if icon.isNull():
            return None
        sizes = icon.availableSizes()
        best = max(sizes, key=lambda s: s.width()) if sizes else QSize(px, px)
        pm = icon.pixmap(best)
        if pm.isNull():
            return None
    pm = pm.scaled(px, px, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    pm.setDevicePixelRatio(ratio)
    return pm


class Dot(QWidget):
    """A status dot; ``pulse`` makes it breathe."""

    def __init__(self, color=theme.FAINT, size=10, parent=None):
        super().__init__(parent)
        self.color = QColor(color)
        self.setFixedSize(size + 8, size + 8)
        self._size = size
        self._phase = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setDuration(1800)
        self._anim.setLoopCount(-1)
        self._anim.valueChanged.connect(self._tick)

    def set_state(self, color, pulse=False):
        self.color = QColor(color)
        if pulse and self._anim.state() != QVariantAnimation.State.Running:
            self._anim.start()
        elif not pulse:
            self._anim.stop()
            self._phase = 0.0
        self.update()

    def _tick(self, v):
        self._phase = float(v)
        self.update()

    def paintEvent(self, _event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QPointF(self.width() / 2.0, self.height() / 2.0)
        if self._phase > 0:
            halo = QColor(self.color)
            halo.setAlpha(int(110 * (1 - self._phase)))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(halo)
            rr = self._size / 2.0 + 4 * self._phase
            p.drawEllipse(c, rr, rr)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self.color)
        p.drawEllipse(c, self._size / 2.0 - 1, self._size / 2.0 - 1)
        p.end()


class Toggle(QAbstractButton):
    """An on/off switch that slides."""

    def __init__(self, checked=False, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._pos = 1.0 if checked else 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(160)
        self._anim.setEasingCurve(QEasingCurve(QEasingCurve.Type.OutCubic))
        self._anim.valueChanged.connect(self._move)
        self.toggled.connect(self._animate)

    def sizeHint(self):  # noqa: N802
        return QSize(40, 22)

    def _animate(self, on):
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if on else 0.0)
        self._anim.start()

    def _move(self, v):
        self._pos = float(v)
        self.update()

    def setChecked(self, on):  # noqa: N802
        super().setChecked(on)
        self._pos = 1.0 if on else 0.0
        self.update()

    def paintEvent(self, _event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(1, 1, self.width() - 2, self.height() - 2)
        off, on = QColor("#C9D1C4"), QColor(theme.GREEN)
        mix = QColor(
            int(off.red() + (on.red() - off.red()) * self._pos),
            int(off.green() + (on.green() - off.green()) * self._pos),
            int(off.blue() + (on.blue() - off.blue()) * self._pos))
        if not self.isEnabled():
            mix.setAlpha(110)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(mix)
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        d = r.height() - 6
        x = r.x() + 3 + (r.width() - d - 6) * self._pos
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QRectF(x, r.y() + 3, d, d))
        p.end()


class Splash(QWidget):
    """The intro: the mark builds itself, the name fades in, then ``finished``."""

    finished = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._t = 0.0
        self._word = 0.0
        self._out = 0.0
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._logo = QVariantAnimation(self)
        self._logo.setStartValue(0.0)
        self._logo.setEndValue(1.0)
        self._logo.setDuration(720)
        self._logo.valueChanged.connect(self._set_t)
        self._name = QVariantAnimation(self)
        self._name.setStartValue(0.0)
        self._name.setEndValue(1.0)
        self._name.setDuration(300)
        self._name.setEasingCurve(QEasingCurve(QEasingCurve.Type.OutCubic))
        self._name.valueChanged.connect(self._set_word)
        self._leave = QVariantAnimation(self)
        self._leave.setStartValue(0.0)
        self._leave.setEndValue(1.0)
        self._leave.setDuration(220)
        self._leave.setEasingCurve(QEasingCurve(QEasingCurve.Type.InCubic))
        self._leave.valueChanged.connect(self._set_out)
        self._leave.finished.connect(self.finished.emit)
        self._logo.finished.connect(self._name.start)
        self._name.finished.connect(lambda: QTimer.singleShot(180, self._leave.start))

    def play(self):
        for a in (self._logo, self._name, self._leave):
            a.stop()
        self._t = self._word = self._out = 0.0
        self.update()
        self._logo.start()

    def skip(self):
        for a in (self._logo, self._name, self._leave):
            a.stop()
        self.finished.emit()

    def mousePressEvent(self, _event):  # noqa: N802
        self.skip()

    def _set_t(self, v):
        self._t = float(v)
        self.update()

    def _set_word(self, v):
        self._word = float(v)
        self.update()

    def _set_out(self, v):
        self._out = float(v)
        self.update()

    def paintEvent(self, _event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.fillRect(self.rect(), QColor(theme.BG))
        p.setOpacity(1.0 - self._out)
        size = 104
        cx, cy = self.width() / 2.0, self.height() / 2.0 - 30 * self._word
        paint_logo(p, QRectF(cx - size / 2, cy - size / 2, size, size), self._t)
        if self._word > 0:
            f = QFont(self.font())
            f.setPointSizeF(19)
            f.setBold(True)
            p.setFont(f)
            c = QColor(theme.TEXT)
            c.setAlphaF(self._word)
            p.setPen(c)
            top = cy + size / 2 + 14 + 6 * (1 - self._word)
            p.drawText(QRectF(0, top, self.width(), 36), int(Qt.AlignmentFlag.AlignHCenter), "QMCP")
            f2 = QFont(self.font())
            f2.setPointSizeF(9.5)
            p.setFont(f2)
            c2 = QColor(theme.MUTED)
            c2.setAlphaF(self._word)
            p.setPen(c2)
            p.drawText(QRectF(0, top + 36, self.width(), 22), int(Qt.AlignmentFlag.AlignHCenter),
                       "Connect your AI apps to QGIS")
        p.end()

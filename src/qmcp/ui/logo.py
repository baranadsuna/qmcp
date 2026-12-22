# -*- coding: utf-8 -*-
"""QMCP mark: a green Q whose tail is a link between two nodes.

Small touches: the ring shades from QGIS green to light green, a faint map
graticule sits inside the Q, the tail passes over the ring through a clean
cut, the nodes are softly lit, and a tiny spark marks the far node.

Drawn with QPainter in a 100 x 100 box so one drawing serves the toolbar
icon, the panel header and the intro (``progress`` < 1 draws it part way:
ring, graticule, inner node, tail with a travelling light, outer node,
a ripple and the spark).
"""

import math

from qgis.PyQt.QtCore import QPointF, QRectF, Qt
from qgis.PyQt.QtGui import (
    QBrush,
    QColor,
    QConicalGradient,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)

GREEN = "#589632"        # QGIS green
GREEN_DARK = "#3F7424"
GREEN_LIGHT = "#93B023"  # QGIS light green
YELLOW = "#F2C230"
YELLOW_LIGHT = "#FFE07A"
YELLOW_DEEP = "#E6AE22"
OUTLINE = "#356A1C"

CENTER = QPointF(45.0, 45.0)
RING_R = 30.0
RING_W = 12.0
INNER = QPointF(37.5, 37.5)
INNER_R = 9.5
OUTER = QPointF(82.0, 82.0)
OUTER_R = 8.5
TAIL_W = 8.5
SPARK = QPointF(91.5, 66.5)


def _stage(t, start, end, back=False):
    if t <= start:
        return 0.0
    if t >= end:
        return 1.0
    x = (t - start) / (end - start)
    if back:  # small overshoot, like a pop
        s = 1.70158
        x -= 1.0
        return x * x * ((s + 1) * x + s) + 1.0
    return 1.0 - (1.0 - x) ** 3


def _tail_points():
    dx, dy = OUTER.x() - INNER.x(), OUTER.y() - INNER.y()
    length = math.hypot(dx, dy)
    ux, uy = dx / length, dy / length
    start = QPointF(INNER.x() + ux * (INNER_R - 1.0), INNER.y() + uy * (INNER_R - 1.0))
    full = length - INNER_R - OUTER_R + 2.0
    return start, ux, uy, full


def _ring(p, sweep):
    box = QRectF(CENTER.x() - RING_R, CENTER.y() - RING_R, 2 * RING_R, 2 * RING_R)
    grad = QConicalGradient(CENTER, 225)
    grad.setColorAt(0.0, QColor(GREEN_LIGHT))
    grad.setColorAt(0.35, QColor(GREEN))
    grad.setColorAt(0.75, QColor(GREEN_DARK))
    grad.setColorAt(1.0, QColor(GREEN_LIGHT))
    pen = QPen(QBrush(grad), RING_W)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap if sweep < 1 else Qt.PenCapStyle.FlatCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    if sweep >= 1:
        p.drawEllipse(box)
        # a thin light along the inner rim, upper left: the ring feels round
        hi = QColor(255, 255, 255, 70)
        pen = QPen(hi, 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        r = RING_R - RING_W / 2 + 1.6
        p.drawArc(QRectF(CENTER.x() - r, CENTER.y() - r, 2 * r, 2 * r), 100 * 16, 80 * 16)
    else:
        p.drawArc(box, int(225 * 16), int(-360 * 16 * sweep))


def _graticule(p, k):
    """Faint map grid inside the Q: two meridians and two parallels."""
    if k <= 0:
        return
    inner_r = RING_R - RING_W / 2 - 0.5
    clip = QPainterPath()
    clip.addEllipse(CENTER, inner_r, inner_r)
    p.save()
    p.setClipPath(clip)
    c = QColor(GREEN)
    c.setAlpha(int(46 * k))
    pen = QPen(c, 1.1)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    # parallels
    for dy in (-8.0, 8.0):
        y = CENTER.y() + dy
        half = inner_r * k
        p.drawLine(QPointF(CENTER.x() - half, y), QPointF(CENTER.x() + half, y))
    # meridians as gentle ellipses
    for w in (9.0, 18.0):
        p.drawEllipse(QRectF(CENTER.x() - w * k, CENTER.y() - inner_r, 2 * w * k, 2 * inner_r))
    p.restore()


def _node(p, center, radius, k):
    if k <= 0:
        return
    r = radius * k
    grad = QRadialGradient(QPointF(center.x() - r * 0.35, center.y() - r * 0.4), r * 1.35)
    grad.setColorAt(0.0, QColor(YELLOW_LIGHT))
    grad.setColorAt(0.55, QColor(YELLOW))
    grad.setColorAt(1.0, QColor(YELLOW_DEEP))
    p.setPen(QPen(QColor(OUTLINE), 2.2))
    p.setBrush(QBrush(grad))
    p.drawEllipse(center, r, r)
    if k > 0.6:
        glint = QColor(255, 255, 255, int(165 * min(1.0, (k - 0.6) / 0.4)))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(glint)
        p.drawEllipse(QPointF(center.x() - r * 0.36, center.y() - r * 0.38), r * 0.16, r * 0.16)


def _spark(p, center, k, turn=0.0):
    """A tiny four-point star."""
    if k <= 0:
        return
    size = 5.2 * k
    waist = 1.25 * k
    path = QPainterPath()
    for i in range(8):
        ang = math.radians(turn + i * 45 - 90)
        rr = size if i % 2 == 0 else waist
        pt = QPointF(center.x() + math.cos(ang) * rr, center.y() + math.sin(ang) * rr)
        if i == 0:
            path.moveTo(pt)
        else:
            path.lineTo(pt)
    path.closeSubpath()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(YELLOW_DEEP))
    p.drawPath(path)


def _draw(p, t):
    """The mark in 100 x 100 units on a transparent layer."""
    ring = _stage(t, 0.0, 0.40)
    if ring > 0:
        _ring(p, ring)

    _graticule(p, _stage(t, 0.30, 0.55))

    inner_k = _stage(t, 0.34, 0.54, back=True)

    tail = _stage(t, 0.50, 0.80)
    if tail > 0:
        start, ux, uy, full = _tail_points()
        end = QPointF(start.x() + ux * full * tail, start.y() + uy * full * tail)
        # clean cut where the tail crosses the ring (true transparency)
        p.save()
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        cut = QPen(QColor(0, 0, 0), TAIL_W + 4.5)
        cut.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(cut)
        p.drawLine(start, end)
        p.restore()
        grad = QLinearGradient(start, QPointF(start.x() + ux * full, start.y() + uy * full))
        grad.setColorAt(0.0, QColor(GREEN))
        grad.setColorAt(1.0, QColor(GREEN_LIGHT))
        pen = QPen(QBrush(grad), TAIL_W)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLine(start, end)
        # a light travelling along the tail while it grows
        if tail < 1:
            glow = QRadialGradient(end, TAIL_W)
            glow.setColorAt(0.0, QColor(255, 250, 210, 230))
            glow.setColorAt(1.0, QColor(255, 250, 210, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(glow))
            p.drawEllipse(end, TAIL_W, TAIL_W)

    _node(p, INNER, INNER_R, inner_k)

    outer_k = _stage(t, 0.76, 0.94, back=True)
    # a ripple leaves the far node as it lands: the message arrived
    rip = _stage(t, 0.80, 1.0)
    if 0 < rip < 1:
        c = QColor(GREEN_LIGHT)
        c.setAlpha(int(170 * (1 - rip)))
        p.setPen(QPen(c, 1.6))
        p.setBrush(Qt.BrushStyle.NoBrush)
        rr = OUTER_R + 2 + 9 * rip
        p.drawEllipse(OUTER, rr, rr)
    _node(p, OUTER, OUTER_R, outer_k)

    spark = _stage(t, 0.86, 1.0, back=True)
    _spark(p, SPARK, spark, turn=(1.0 - min(1.0, spark)) * 90)


def paint_logo(painter, rect, progress=1.0, background=False):
    """Draw the mark into ``rect``; ``progress`` 0..1 builds it in stages.
    ``background`` adds a white rounded tile (for places with dark colors)."""
    t = max(0.0, min(1.0, float(progress)))
    side = min(rect.width(), rect.height())
    if side <= 0:
        return
    x0 = rect.x() + (rect.width() - side) / 2.0
    y0 = rect.y() + (rect.height() - side) / 2.0

    # Draw on a private layer so the cut under the tail is truly transparent.
    try:
        ratio = painter.device().devicePixelRatioF()
    except Exception:
        ratio = 1.0
    px = max(1, int(math.ceil(side * ratio)))
    layer = QImage(px, px, QImage.Format.Format_ARGB32_Premultiplied)
    layer.fill(Qt.GlobalColor.transparent)
    lp = QPainter(layer)
    lp.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    lp.scale(px / 100.0, px / 100.0)
    _draw(lp, t)
    lp.end()
    layer.setDevicePixelRatio(ratio)

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    if background:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawRoundedRect(QRectF(x0, y0, side, side), side * 0.22, side * 0.22)
    painter.drawImage(QRectF(x0, y0, side, side), layer)
    painter.restore()

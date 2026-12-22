# -*- coding: utf-8 -*-
"""QMCP panel colors (QGIS greens on white) and style sheet."""

BG = "#FFFFFF"
BG_2 = "#F4F6F2"
CARD = "#FFFFFF"
CARD_HOVER = "#F8FAF6"
LINE = "#DCE2D7"
TEXT = "#1F2621"
MUTED = "#5C675E"
FAINT = "#8A938A"
GREEN = "#589632"
GREEN_DARK = "#457A27"
GREEN_LIGHT = "#93B023"
GREEN_TINT = "#EEF5E7"
DANGER = "#C2413A"
AMBER = "#B9800F"

QSS = """
#QMCPRoot { background: %(BG)s; }
#QMCPRoot QWidget { color: %(TEXT)s; font-size: 9.5pt; }
#QMCPRoot QLabel { background: transparent; }
#QMCPRoot QScrollArea, #QMCPRoot QScrollArea > QWidget > QWidget { background: transparent; border: none; }
#QMCPRoot QScrollBar:vertical { background: transparent; width: 8px; margin: 2px; }
#QMCPRoot QScrollBar::handle:vertical { background: %(LINE)s; border-radius: 3px; min-height: 30px; }
#QMCPRoot QScrollBar::add-line, #QMCPRoot QScrollBar::sub-line { height: 0; }
#QMCPRoot QScrollBar::add-page, #QMCPRoot QScrollBar::sub-page { background: transparent; }

QLabel#Title { font-size: 14pt; font-weight: 700; }
QLabel#Subtitle { color: %(MUTED)s; }
QLabel#Section { color: %(MUTED)s; font-weight: 700; }
QLabel#Muted { color: %(MUTED)s; }
QLabel#Faint { color: %(FAINT)s; font-size: 8.5pt; }

QFrame#Card { background: %(CARD)s; border: 1px solid %(LINE)s; border-radius: 6px; }
QFrame#Card:hover { background: %(CARD_HOVER)s; }
QFrame#Hint { background: %(GREEN_TINT)s; border: none; border-left: 3px solid %(GREEN)s; border-radius: 0; }
QFrame#Status { background: %(BG_2)s; border: 1px solid %(LINE)s; border-radius: 6px; }
QFrame#StatusOn { background: %(GREEN_TINT)s; border: 1px solid #CFE2BF; border-radius: 6px; }

QFrame#TabBar { background: transparent; border: none; border-bottom: 1px solid %(LINE)s; }
QPushButton#Tab { background: transparent; border: none; border-bottom: 2px solid transparent;
                  color: %(MUTED)s; padding: 7px 4px 6px 4px; font-weight: 600; }
QPushButton#Tab:hover { color: %(TEXT)s; }
QPushButton#Tab:checked { color: %(GREEN_DARK)s; border-bottom: 2px solid %(GREEN)s; }

QPushButton#Primary { background: %(GREEN)s; color: #FFFFFF; border: 1px solid %(GREEN_DARK)s;
                      border-radius: 5px; padding: 5px 14px; font-weight: 600; }
QPushButton#Primary:hover { background: %(GREEN_DARK)s; }
QPushButton#Primary:disabled { background: %(LINE)s; border-color: %(LINE)s; color: %(FAINT)s; }
QPushButton#Soft { background: #FFFFFF; color: %(GREEN_DARK)s; border: 1px solid %(GREEN)s;
                   border-radius: 5px; padding: 5px 14px; font-weight: 600; }
QPushButton#Soft:hover { background: %(GREEN_TINT)s; }
QPushButton#Ghost { background: #FFFFFF; color: %(TEXT)s; border: 1px solid %(LINE)s;
                    border-radius: 5px; padding: 5px 12px; font-weight: 600; }
QPushButton#Ghost:hover { border-color: %(FAINT)s; background: %(BG_2)s; }
QPushButton#Link { background: transparent; border: none; color: %(GREEN_DARK)s; padding: 2px 0;
                   font-weight: 600; text-align: left; }
QPushButton#Link:hover { text-decoration: underline; }

QSpinBox { background: #FFFFFF; border: 1px solid %(LINE)s; border-radius: 5px; padding: 3px 6px; color: %(TEXT)s; }
QPlainTextEdit { background: %(BG_2)s; border: 1px solid %(LINE)s; border-radius: 5px; color: %(TEXT)s; }
QToolTip { background: #FFFFFF; color: %(TEXT)s; border: 1px solid %(LINE)s; padding: 4px; }
""" % dict(BG=BG, BG_2=BG_2, CARD=CARD, CARD_HOVER=CARD_HOVER, LINE=LINE, TEXT=TEXT, MUTED=MUTED,
           FAINT=FAINT, GREEN=GREEN, GREEN_DARK=GREEN_DARK, GREEN_TINT=GREEN_TINT)

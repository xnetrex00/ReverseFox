# ruff: noqa: E501  (one style rule per line reads better)
"""Colors, fonts and style sheet.

Neutral greys carry the interface. Color is reserved for match outcomes, so a colored mark always
means the same thing in the progress bar, the filter tabs, the table and the review panel.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QStyleFactory

BG = "#15171A"
SURFACE = "#1C1F23"
RAISED = "#262A2F"
HOVER = "#2F343A"
LINE = "#2B3035"
LINE_STRONG = "#3D444B"
TEXT = "#ECEDEE"
MUTED = "#A3AAB1"
FAINT = "#838B93"
DISABLED = "#5C636A"
INVERSE = "#15171A"
FOCUS = "#8AB4E8"
SELECTION = "#2A3440"

GOOD = "#54B88A"
WARN = "#E2AE48"
NONE = "#6B737B"
BAD = "#E8736A"

_FAMILIES = ("Segoe UI Variable Text", "Segoe UI", "Inter", "Noto Sans", "DejaVu Sans")


def font(px: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    result = QFont(QApplication.font())
    result.setPixelSize(px)
    result.setWeight(weight)
    result.setFeature(QFont.Tag("tnum"), 1)
    return result


def _app_font() -> QFont:
    available = set(QFontDatabase.families())
    families = [name for name in _FAMILIES if name in available] or [QApplication.font().family()]
    result = QFont(families)
    result.setPixelSize(13)
    result.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return result


def _palette() -> QPalette:
    palette = QPalette()
    roles = QPalette.ColorRole
    for role, value in (
        (roles.Window, BG),
        (roles.WindowText, TEXT),
        (roles.Base, SURFACE),
        (roles.AlternateBase, SURFACE),
        (roles.Text, TEXT),
        (roles.Button, RAISED),
        (roles.ButtonText, TEXT),
        (roles.ToolTipBase, RAISED),
        (roles.ToolTipText, TEXT),
        (roles.PlaceholderText, FAINT),
        (roles.Highlight, "#3B5674"),
        (roles.HighlightedText, TEXT),
        (roles.Link, FOCUS),
    ):
        palette.setColor(role, QColor(value))
    for role in (roles.WindowText, roles.Text, roles.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(DISABLED))
    return palette


STYLE = f"""
QWidget {{ color: {TEXT}; }}
QMainWindow, QDialog, QMessageBox {{ background: {BG}; }}
QLabel {{ background: transparent; }}
QLabel[tone="muted"] {{ color: {MUTED}; }}
QLabel[tone="faint"] {{ color: {FAINT}; }}
QLabel[tone="good"] {{ color: {GOOD}; }}
QLabel[tone="warn"] {{ color: {WARN}; }}
QLabel[tone="bad"] {{ color: {BAD}; }}

QPushButton, QToolButton {{
    background: {RAISED}; border: 1px solid transparent; border-radius: 7px;
    padding: 0 14px; min-height: 32px; font-weight: 500;
}}
QPushButton:hover, QToolButton:hover {{ background: {HOVER}; }}
QPushButton:pressed, QToolButton:pressed {{ background: {LINE}; }}
QPushButton:focus, QToolButton:focus {{ border-color: {FOCUS}; }}
QPushButton:disabled, QToolButton:disabled {{ color: {DISABLED}; background: {SURFACE}; }}
QPushButton[kind="primary"], QToolButton[kind="primary"] {{ background: {TEXT}; color: {INVERSE}; font-weight: 600; }}
QPushButton[kind="primary"]:hover, QToolButton[kind="primary"]:hover {{ background: #FFFFFF; }}
QPushButton[kind="primary"]:pressed, QToolButton[kind="primary"]:pressed {{ background: #CFD2D5; }}
QPushButton[kind="primary"]:disabled, QToolButton[kind="primary"]:disabled {{ background: {RAISED}; color: {DISABLED}; }}
QPushButton[kind="quiet"], QToolButton[kind="quiet"] {{ background: transparent; color: {MUTED}; }}
QPushButton[kind="quiet"]:hover, QToolButton[kind="quiet"]:hover {{ background: {RAISED}; color: {TEXT}; }}
QPushButton[kind="quiet"]:disabled {{ color: {DISABLED}; }}
QPushButton[kind="link"] {{
    background: transparent; border: none; padding: 0; min-height: 20px; color: {FOCUS}; text-align: left;
}}
QPushButton[kind="link"]:hover, QPushButton[kind="link"]:focus {{ text-decoration: underline; }}
QToolButton[kind="icon"] {{ background: transparent; padding: 0; min-width: 34px; max-width: 34px; min-height: 34px; }}
QToolButton[kind="icon"]:hover {{ background: {RAISED}; }}
#choice {{ background: {SURFACE}; border: 1px solid {LINE_STRONG}; border-radius: 7px; }}
QPushButton[kind="option"] {{ background: transparent; color: {MUTED}; border-radius: 5px; padding: 0 12px; }}
QPushButton[kind="option"]:hover {{ color: {TEXT}; }}
QPushButton[kind="option"]:checked {{ background: #3A4047; color: {TEXT}; }}
QToolButton::menu-indicator {{ image: none; width: 0; }}
QToolButton[split="left"], QPushButton[split="left"] {{ border-top-right-radius: 0; border-bottom-right-radius: 0; }}
QToolButton[split="right"] {{
    border-top-left-radius: 0; border-bottom-left-radius: 0; padding: 0; min-width: 28px; max-width: 28px;
}}

QProgressBar {{ background: {RAISED}; border: none; border-radius: 3px; }}
QProgressBar::chunk {{ background: {MUTED}; border-radius: 3px; }}

QLineEdit, QPlainTextEdit, QSpinBox {{
    background: {SURFACE}; border: 1px solid {LINE_STRONG}; border-radius: 7px; padding: 0 10px;
    selection-background-color: #3B5674;
}}
QLineEdit, QSpinBox {{ min-height: 32px; }}
QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus {{ border-color: {FOCUS}; }}
QLineEdit:disabled, QSpinBox:disabled {{ color: {DISABLED}; border-color: {LINE}; }}
QPlainTextEdit[invalid="true"] {{ border-color: {BAD}; }}

QMenu {{ background: {RAISED}; border: 1px solid {LINE_STRONG}; border-radius: 8px; padding: 5px; }}
QMenu::item {{ padding: 7px 26px 7px 12px; border-radius: 5px; }}
QMenu::item:selected {{ background: #3A4047; }}
QMenu::item:disabled {{ color: {DISABLED}; }}
QMenu::separator {{ height: 1px; background: {LINE_STRONG}; margin: 5px 8px; }}
QMenu::indicator {{ width: 0; }}
QToolTip {{ background: {RAISED}; color: {TEXT}; border: 1px solid {LINE_STRONG}; padding: 5px 7px; }}

QTableView {{ background: {BG}; border: none; outline: none; gridline-color: transparent; }}
QHeaderView {{ background: {BG}; border: none; }}
QHeaderView::section {{
    background: {BG}; color: {MUTED}; border: none; border-bottom: 1px solid {LINE};
    padding: 0 10px; font-weight: 500; text-align: left;
}}
QTableCornerButton::section {{ background: {BG}; border: none; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 12px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {LINE_STRONG}; border-radius: 3px; min-height: 40px; margin: 3px; }}
QScrollBar::handle:vertical:hover {{ background: #56606A; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{
    background: transparent; border: none; height: 0; width: 0;
}}
QSplitter::handle {{ background: {LINE}; }}

QTabWidget::pane {{ border: none; border-top: 1px solid {LINE}; }}
QTabBar {{ background: transparent; }}
QTabBar::tab {{
    background: transparent; color: {MUTED}; padding: 9px 2px; margin-right: 22px;
    border: none; border-bottom: 2px solid transparent; font-weight: 500;
}}
QTabBar::tab:hover {{ color: {TEXT}; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom-color: {TEXT}; }}
QTabBar::tab:focus {{ color: {FOCUS}; }}

QFrame[role="notice"] {{ background: {SURFACE}; border: 1px solid {LINE_STRONG}; border-radius: 8px; }}
QFrame[role="store"] {{ background: {SURFACE}; border: 1px solid {LINE}; border-radius: 8px; }}
QFrame[role="store"]:hover {{ border-color: {LINE_STRONG}; background: {RAISED}; }}
QFrame[role="store"]:focus {{ border-color: {FOCUS}; }}
QFrame[role="inspector"] {{ background: {SURFACE}; border: none; }}
QFrame[role="hairline"] {{ background: {LINE}; border: none; }}
"""


def apply_theme(app: QApplication) -> None:
    app.setStyle(QStyleFactory.create("Fusion"))
    app.styleHints().setColorScheme(Qt.ColorScheme.Dark)  # also darkens the Windows title bar
    app.setPalette(_palette())
    app.setFont(_app_font())
    app.setStyleSheet(STYLE)


def refresh_style(widget) -> None:
    """Re-evaluate the style sheet after a dynamic property changed."""
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def _draw(name: str, painter: QPainter, color: QColor) -> None:
    """Icons on a 16x16 grid, drawn in code so that packaging has no asset files to carry."""
    painter.setPen(
        QPen(color, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    )
    if name == "chevron":
        painter.drawPolyline([QPointF(4.5, 6.5), QPointF(8, 10), QPointF(11.5, 6.5)])
    elif name == "close":
        painter.drawLine(QPointF(4.5, 4.5), QPointF(11.5, 11.5))
        painter.drawLine(QPointF(11.5, 4.5), QPointF(4.5, 11.5))
    elif name == "check":
        painter.drawPolyline([QPointF(3.8, 8.4), QPointF(6.8, 11.2), QPointF(12.2, 5)])
    elif name == "more":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        for x in (3.2, 8.0, 12.8):
            painter.drawEllipse(QPointF(x, 8), 1.35, 1.35)
    elif name == "settings":  # three sliders: clearer than a gear at this size
        for y, knob in ((3.6, 10.6), (8.0, 5.2), (12.4, 9.2)):
            painter.drawLine(QPointF(2, y), QPointF(knob - 2, y))
            painter.drawLine(QPointF(knob + 2, y), QPointF(14, y))
            painter.drawEllipse(QPointF(knob, y), 1.7, 1.7)


def icon_pixmap(name: str, color: str, size: int = 16, ratio: float = 2.0) -> QPixmap:
    pixmap = QPixmap(int(size * ratio), int(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 16, size / 16)
    _draw(name, painter, QColor(color))
    painter.end()
    return pixmap


def icon(name: str, color: str = MUTED, size: int = 16) -> QIcon:
    result = QIcon(icon_pixmap(name, color, size))
    result.addPixmap(icon_pixmap(name, DISABLED, size), QIcon.Mode.Disabled)
    return result


def app_icon() -> QIcon:
    return QIcon(str(Path(__file__).with_name("app.ico")))

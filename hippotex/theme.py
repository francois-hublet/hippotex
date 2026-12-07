"""Colours, fonts, palette and stylesheet — light and dark.

Call :func:`init` once (after the QApplication exists, before any widget is
built).  Everything else reads the module attributes at runtime, so every
colour used anywhere in hippotex comes from here.
"""
import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QIcon, QPalette

HERE = os.path.dirname(os.path.abspath(__file__))
LOGO = os.path.join(HERE, "resources", "logo.svg")

LIGHT = {
    "BG": "#fbfaf7", "PANEL": "#f4f2ee", "BORDER": "#e4e0d8", "TEXT": "#2b2833",
    "MUTED": "#8c8794", "FAINT": "#c3bfc9", "ACCENT": "#7d6fd0", "ACCENT_HOVER": "#6c5ec2",
    "ACCENT_SOFT": "#ebe7fa", "SELECTION": "#d9d2f7", "INPUT": "#ffffff", "ROW_LINE": "#efece6",
    "PDF_BG": "#ecebe8", "SCROLL": "#d6d2cb", "CURLINE": "#00000008",
    "OK": "#4f9c7f", "ERR": "#c9564d", "WARN": "#b07d2b",
    "HUMAN": "#5aa88b", "LLM": "#8b6fe0", "AGENT": "#d39a3c", "NEUTRAL": "#b9b4c0",
    "HUMAN_BG": "#5aa88b1a", "LLM_BG": "#8b6fe026",
    "DIFF_INS_LLM": "#e7e1fb", "DIFF_INS_HUMAN": "#dcefe6", "DIFF_DEL_BG": "#fbe1de",
    "DIFF_DEL_FG": "#a0473f",
    "SYN_COMMAND": "#4b5fc0", "SYN_ENV": "#b0518a", "SYN_MATH": "#2e8a6e", "SYN_REF": "#c0782b",
    "SYN_COMMENT": "#a19dab", "SYN_PUNCT": "#a39eac",
    "TERM_BG": "#1f1d26", "TERM_FG": "#e6e3ee", "TERM_SEL": "#4a4366",
    "AI": "#d0607e",
}
DARK = {
    "BG": "#1d1c22", "PANEL": "#24222a", "BORDER": "#36333e", "TEXT": "#e6e3ec",
    "MUTED": "#9a95a6", "FAINT": "#55515f", "ACCENT": "#a597f5", "ACCENT_HOVER": "#b7abff",
    "ACCENT_SOFT": "#373152", "SELECTION": "#4a4170", "INPUT": "#2a2831", "ROW_LINE": "#2b2931",
    "PDF_BG": "#2a2830", "SCROLL": "#4a4654", "CURLINE": "#ffffff0b",
    "OK": "#6cc7a1", "ERR": "#f0857c", "WARN": "#e3b45e",
    "HUMAN": "#62c29d", "LLM": "#a68dff", "AGENT": "#e6ad52", "NEUTRAL": "#6f6a7a",
    "HUMAN_BG": "#62c29d24", "LLM_BG": "#a68dff38",
    "DIFF_INS_LLM": "#3f3666", "DIFF_INS_HUMAN": "#24463a", "DIFF_DEL_BG": "#4d2a2a",
    "DIFF_DEL_FG": "#f3a39b",
    "SYN_COMMAND": "#8fa5ff", "SYN_ENV": "#e486bd", "SYN_MATH": "#72d2a9", "SYN_REF": "#e9a764",
    "SYN_COMMENT": "#7b7689", "SYN_PUNCT": "#787384",
    "TERM_BG": "#16151b", "TERM_FG": "#e6e3ee", "TERM_SEL": "#4a4366",
    "AI": "#f08ca5",
}

IS_DARK = False
# populated by init(); defaults so that importing never fails
globals().update(LIGHT)
PROV = {}
PROV_BG = {}
KIND_COLOR = {}


def qc(hex_rgba: str) -> QColor:
    """#rrggbb or #rrggbbaa -> QColor (Qt reads 8 digits as #aarrggbb)."""
    h = hex_rgba.lstrip("#")
    c = QColor("#" + h[:6])
    if len(h) == 8:
        c.setAlpha(int(h[6:], 16))
    return c


def system_is_dark() -> bool:
    hints = QGuiApplication.styleHints()
    try:
        scheme = hints.colorScheme()
        if scheme == Qt.ColorScheme.Dark:
            return True
        if scheme == Qt.ColorScheme.Light:
            return False
    except AttributeError:
        pass
    return QGuiApplication.palette().color(QPalette.Window).lightness() < 128


def init(mode: str = "auto"):
    """mode: auto | light | dark"""
    global IS_DARK, PROV, PROV_BG, KIND_COLOR
    IS_DARK = system_is_dark() if mode == "auto" else mode == "dark"
    colors = DARK if IS_DARK else LIGHT
    globals().update(colors)
    PROV = {"human": qc(colors["HUMAN"]), "llm": qc(colors["LLM"]), "neutral": QColor(0, 0, 0, 0)}
    PROV_BG = {"human": qc(colors["HUMAN_BG"]), "llm": qc(colors["LLM_BG"])}
    KIND_COLOR = {
        "baseline": colors["NEUTRAL"], "human": colors["HUMAN"], "llm": colors["LLM"],
        "agent": colors["AGENT"], "external": colors["MUTED"], "revert": colors["ERR"],
        "unknown": colors["NEUTRAL"], "overleaf": "#6fa8f0" if IS_DARK else "#4f8fd6",
    }


def palette() -> QPalette:
    p = QPalette()
    c = qc
    roles = {
        QPalette.Window: BG, QPalette.WindowText: TEXT, QPalette.Base: INPUT,
        QPalette.AlternateBase: PANEL, QPalette.ToolTipBase: INPUT, QPalette.ToolTipText: TEXT,
        QPalette.PlaceholderText: MUTED, QPalette.Text: TEXT, QPalette.Button: PANEL,
        QPalette.ButtonText: TEXT, QPalette.BrightText: ERR, QPalette.Highlight: SELECTION,
        QPalette.HighlightedText: TEXT, QPalette.Link: ACCENT, QPalette.LinkVisited: ACCENT,
        QPalette.Light: PANEL, QPalette.Midlight: BORDER, QPalette.Mid: BORDER,
        QPalette.Dark: BORDER, QPalette.Shadow: "#000000",
    }
    for role, col in roles.items():
        p.setColor(role, c(col))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, c(MUTED))
    return p


def apply(app):
    app.setStyle("Fusion")
    app.setPalette(palette())
    app.setStyleSheet(stylesheet())


def mono_font(size=11):
    fams = set(QFontDatabase.families())
    for name in ("JetBrains Mono", "Fira Code", "Iosevka", "Go Mono", "DejaVu Sans Mono",
                 "Ubuntu Mono", "Liberation Mono", "Monospace"):
        if name in fams:
            f = QFont(name, size)
            break
    else:
        f = QFont("Monospace", size)
    f.setStyleHint(QFont.TypeWriter)
    f.setFixedPitch(True)
    return f


def ui_font(size=10):
    fams = set(QFontDatabase.families())
    for name in ("Inter", "Cantarell", "Noto Sans", "DejaVu Sans"):
        if name in fams:
            return QFont(name, size)
    return QFont()


def logo_icon():
    return QIcon(LOGO)


def stylesheet() -> str:
    return f"""
QWidget {{ color: {TEXT}; }}
QMainWindow, QWidget#root, QDialog, QMessageBox {{ background: {BG}; }}
QSplitter::handle {{ background: {BORDER}; }}
QSplitter::handle:horizontal {{ width: 1px; }}
QSplitter::handle:vertical {{ height: 1px; }}
QWidget#header {{ background: {BG}; border-bottom: 1px solid {BORDER}; }}
QLabel {{ background: transparent; }}
QLabel#brand {{ font-weight: 600; font-size: 14px; color: {TEXT}; }}
QLabel#project {{ color: {MUTED}; }}
QWidget#panelbar {{ background: {PANEL}; border-bottom: 1px solid {BORDER}; }}
QLabel#paneltitle {{ color: {MUTED}; font-size: 11px; font-weight: 600; letter-spacing: 1px; }}
QToolButton {{ border: none; padding: 3px 7px; border-radius: 5px; color: {TEXT}; background: transparent; }}
QToolButton:hover {{ background: {ACCENT_SOFT}; }}
QToolButton:checked {{ background: {ACCENT_SOFT}; color: {ACCENT}; }}
QToolButton:disabled {{ color: {FAINT}; }}
QToolButton#primary {{ background: {ACCENT}; color: {BG}; font-weight: 600; }}
QToolButton#primary:hover {{ background: {ACCENT_HOVER}; }}
QPlainTextEdit#editor {{ background: {BG}; color: {TEXT}; border: none;
    selection-background-color: {SELECTION}; selection-color: {TEXT}; }}
QWidget#modeline {{ background: {PANEL}; border-top: 1px solid {BORDER}; }}
QLabel#modeline {{ color: {TEXT}; }}
QLabel#modedim {{ color: {MUTED}; }}
QWidget#minibuffer {{ background: {BG}; }}
QLineEdit#minibuffer {{ background: {BG}; color: {TEXT}; border: none; padding: 2px 4px; }}
QLabel#miniprompt {{ color: {ACCENT}; font-weight: 600; padding-left: 6px; }}
QListWidget, QListView {{ background: {BG}; color: {TEXT}; border: none; outline: none; }}
QListWidget::item {{ padding: 0px; border-bottom: 1px solid {ROW_LINE}; }}
QListWidget::item:selected, QListView::item:selected {{ background: {ACCENT_SOFT}; color: {TEXT}; }}
QPdfView {{ background: {PDF_BG}; border: none; }}
QComboBox {{ border: 1px solid {BORDER}; border-radius: 5px; padding: 2px 6px; background: {INPUT};
    color: {TEXT}; }}
QComboBox QAbstractItemView {{ background: {INPUT}; color: {TEXT}; border: 1px solid {BORDER};
    selection-background-color: {ACCENT_SOFT}; selection-color: {TEXT}; }}
QLineEdit, QSpinBox {{ border: 1px solid {BORDER}; border-radius: 5px; padding: 3px 6px;
    background: {INPUT}; color: {TEXT}; }}
QCheckBox {{ color: {TEXT}; }}
QListWidget#log {{ background: {PANEL}; border-top: 1px solid {BORDER}; }}
QTextBrowser {{ border: 1px solid {BORDER}; background: {INPUT}; color: {TEXT}; }}
QPushButton {{ border: 1px solid {BORDER}; border-radius: 6px; padding: 5px 14px;
    background: {INPUT}; color: {TEXT}; }}
QPushButton:hover {{ border-color: {ACCENT}; }}
QPushButton:default {{ background: {ACCENT}; color: {BG}; border-color: {ACCENT}; }}
QMenu {{ background: {INPUT}; color: {TEXT}; border: 1px solid {BORDER}; }}
QMenu::item:selected {{ background: {ACCENT_SOFT}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {SCROLL}; border-radius: 4px; min-height: 30px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; }}
QScrollBar::handle:horizontal {{ background: {SCROLL}; border-radius: 4px; min-width: 30px; margin: 2px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}
QToolTip {{ background: {INPUT}; color: {TEXT}; border: 1px solid {BORDER}; padding: 4px; }}
"""

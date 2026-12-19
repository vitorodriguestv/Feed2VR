import os
import sys
import ctypes
from Feed2VR.core.paths import ASSETS_DIR
from Feed2VR.core import errlog

def apply_dark_titlebar(widget):
    if sys.platform != "win32":
        return
    try:
        hwnd = int(widget.winId())
        DWMWA_USE_IMMERSIVE_DARK_MODE = 20
        val = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(val), ctypes.sizeof(val)
        )
    except Exception as _e:
        errlog.log("ui/styles.py:apply_dark_titlebar", _e)

def get_stylesheet() -> str:
    tick = os.path.join(ASSETS_DIR, "tick_black.png").replace("\\", "/")
    up = os.path.join(ASSETS_DIR, "arrow_up.png").replace("\\", "/")
    down = os.path.join(ASSETS_DIR, "arrow_down.png").replace("\\", "/")
    chev = os.path.join(ASSETS_DIR, "chevron_down.png").replace("\\", "/")

    return f"""
    QMainWindow, QDialog, QWidget {{
        background-color: #141414;
        color: #E8E8E8;
        font-family: "Segoe UI", sans-serif;
        font-size: 13px;
    }}
    QSplitter::handle {{
        background-color: #242424;
        width: 1px;
        height: 1px;
    }}
    QSplitter::handle:hover {{
        background-color: #2BB24C;
    }}
    QScrollArea {{
        border: none;
        background-color: #141414;
    }}
    QScrollBar:vertical {{
        background: #141414;
        width: 10px;
        margin: 0px;
    }}
    QScrollBar::handle:vertical {{
        background: #333333;
        min-height: 28px;
        border-radius: 5px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: #4A4A4A;
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
    }}
    QScrollBar:horizontal {{
        background: #141414;
        height: 10px;
        margin: 0px;
    }}
    QScrollBar::handle:horizontal {{
        background: #333333;
        min-width: 28px;
        border-radius: 5px;
    }}
    QPushButton {{
        background-color: #222222;
        color: #E8E8E8;
        border: 1px solid #353535;
        border-radius: 6px;
        padding: 6px 12px;
    }}
    QPushButton:hover {{
        background-color: #2C2C2C;
        border-color: #4A4A4A;
    }}
    QPushButton:pressed {{
        background-color: #1A1A1A;
    }}
    QPushButton:disabled {{
        color: #666666;
        background-color: #1A1A1A;
        border-color: #262626;
    }}
    QPushButton#GreenBtn {{
        background-color: #2BB24C;
        color: #0E1510;
        font-weight: 600;
        border: none;
    }}
    QPushButton#GreenBtn:hover {{
        background-color: #36C759;
    }}
    QPushButton#QueueActiveBtn {{
        background-color: #1D3324;
        color: #4CE074;
        border: 1px solid #2BB24C;
        font-weight: 600;
    }}
    QPushButton#QueueActiveBtn:hover {{
        background-color: #25442E;
    }}
    QPushButton#MarkAllBottomBtn {{
        background-color: #181818;
        color: #DCDCDC;
        border: 1px solid #3A3A3A;
        border-radius: 6px;
        padding: 10px 20px;
        font-size: 13px;
        font-weight: 500;
    }}
    QPushButton#MarkAllBottomBtn:hover {{
        background-color: #232323;
        border-color: #555555;
    }}
    QLineEdit, QTextEdit, QPlainTextEdit {{
        background-color: #1C1C1C;
        color: #EDEDED;
        border: 1px solid #333333;
        border-radius: 6px;
        padding: 6px 10px;
    }}
    QLineEdit:focus, QTextEdit:focus {{
        border-color: #2BB24C;
    }}
    QComboBox {{
        background-color: #1C1C1C;
        color: #EDEDED;
        border: 1px solid #333333;
        border-radius: 6px;
        padding: 5px 10px;
    }}
    QComboBox::drop-down {{
        border: none;
        width: 22px;
    }}
    QComboBox::down-arrow {{
        image: url({chev});
        width: 10px;
        height: 6px;
    }}
    QComboBox QAbstractItemView {{
        background-color: #1E1E1E;
        color: #E8E8E8;
        border: 1px solid #3A3A3A;
        selection-background-color: #2BB24C;
        selection-color: #0E1510;
    }}
    QSpinBox {{
        background-color: #1C1C1C;
        color: #EDEDED;
        border: 1px solid #333333;
        border-radius: 6px;
        padding: 4px 8px;
    }}
    QSpinBox::up-button, QSpinBox::down-button {{
        width: 18px;
        background-color: #262626;
        border-left: 1px solid #333333;
    }}
    QSpinBox::up-arrow {{
        image: url({up});
        width: 8px;
        height: 5px;
    }}
    QSpinBox::down-arrow {{
        image: url({down});
        width: 8px;
        height: 5px;
    }}
    QCheckBox {{
        spacing: 8px;
        color: #E4E4E4;
    }}
    QCheckBox::indicator {{
        width: 16px;
        height: 16px;
        border-radius: 4px;
        border: 1px solid #4A4A4A;
        background-color: #1C1C1C;
    }}
    QCheckBox::indicator:checked {{
        background-color: #2BB24C;
        border-color: #2BB24C;
        image: url({tick});
    }}
    QTreeWidget {{
        background-color: #181818;
        border: none;
        color: #CCCCCC;
        outline: 0;
    }}
    QTreeWidget::item {{
        height: 30px;
        padding-left: 6px;
        border-radius: 5px;
    }}
    QTreeWidget::item:hover {{
        background-color: #232323;
    }}
    QTreeWidget::item:selected {{
        background-color: #262B27;
        color: #FFFFFF;
    }}
    QTableWidget {{
        background-color: #181818;
        color: #E4E4E4;
        gridline-color: #282828;
        border: 1px solid #2A2A2A;
        border-radius: 6px;
    }}
    QHeaderView::section {{
        background-color: #1F1F1F;
        color: #CCCCCC;
        padding: 6px 8px;
        border: none;
        border-bottom: 1px solid #303030;
        border-right: 1px solid #282828;
        font-weight: 600;
    }}
    QMenu {{
        background-color: #1E1E1E;
        color: #EAEAEA;
        border: 1px solid #363636;
        border-radius: 8px;
        padding: 6px;
    }}
    QMenu::item {{
        padding: 7px 22px 7px 14px;
        border-radius: 5px;
    }}
    QMenu::item:selected {{
        background-color: #2B2B2B;
    }}
    QMenu::separator {{
        height: 1px;
        background: #303030;
        margin: 5px 8px;
    }}
    QTabWidget::pane {{
        border: 1px solid #2C2C2C;
        border-radius: 6px;
        background: #161616;
    }}
    QTabBar::tab {{
        background: #1C1C1C;
        color: #AAAAAA;
        padding: 8px 14px;
        border-top-left-radius: 6px;
        border-top-right-radius: 6px;
        margin-right: 2px;
    }}
    QTabBar::tab:selected {{
        background: #252525;
        color: #FFFFFF;
        border-bottom: 2px solid #2BB24C;
    }}
    QGroupBox {{
        border: 1px solid #2C2C2C;
        border-radius: 6px;
        margin-top: 10px;
        padding-top: 12px;
        font-weight: 600;
        color: #CCCCCC;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        left: 10px;
        padding: 0 6px;
    }}
    """

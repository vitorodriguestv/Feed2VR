"""What Hub2VR needs from Feed2VR. Not used when Feed2VR runs on its own."""
import os

from Feed2VR.core import APP_NAME
from Feed2VR.core.db import AppDatabase
from Feed2VR.core.paths import ASSETS_DIR
from Feed2VR.ui.main_window import MainWindow

NAME = APP_NAME
ICON = os.path.join(ASSETS_DIR, "app_icon.png")


def create_widget() -> MainWindow:
    """Build the page. The startup refresh and the timer start by themselves."""
    return MainWindow(AppDatabase(), standalone=False)


def is_busy(widget: MainWindow) -> bool:
    return widget.is_busy()


def show_settings(widget: MainWindow) -> None:
    widget.show_settings()


def shutdown(widget: MainWindow, confirm: bool = True) -> bool:
    return widget.shutdown(confirm)

"""Feed2VR portable desktop entry point."""
import ctypes
import datetime
import os
import sys
import traceback

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# The apps are packages inside "My Apps" (Feed2VR.core, Feed2VR.ui), so that folder
# goes on the path. Needed for Hub2VR, where all apps run in one process.
APPS_DIR = os.path.dirname(BASE_DIR)
if APPS_DIR not in sys.path:
    sys.path.insert(0, APPS_DIR)

from Feed2VR.core import errlog  # noqa: E402  (needs APPS_DIR on sys.path)

CRASH_LOG = os.path.join(BASE_DIR, "logs", "crash.log")


def _write_crash(text: str):
    try:
        os.makedirs(os.path.dirname(CRASH_LOG), exist_ok=True)
        with open(CRASH_LOG, "a", encoding="utf-8") as f:
            f.write(f"--- {datetime.datetime.now():%d-%m-%y %H:%M:%S}\n{text}\n")
    except OSError as _e:
        errlog.log("app.py:_write_crash", _e)


def _log_unhandled(exc_type, exc, tb):
    """Errors inside running Qt code: logged to logs\\crash.log; the app keeps running as before."""
    _write_crash("".join(traceback.format_exception(exc_type, exc, tb)))


def _startup_failed():
    """Errors that stop the app: logged and shown, instead of closing silently."""
    text = traceback.format_exc()
    _write_crash(text)
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
        _app = QApplication.instance() or QApplication(sys.argv)
        QMessageBox.critical(None, "Feed2VR", f"Feed2VR could not start:\n\n{text[-1500:]}\n\nSaved to:\n{CRASH_LOG}")
    except Exception:
        print(text, file=sys.stderr)


def main():
    sys.excepthook = _log_unhandled
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("vr.feed2vr.app")
        except Exception as _e:
            errlog.log("app.py:main", _e)

    from PySide6.QtWidgets import QApplication

    from Feed2VR.core import APP_NAME
    from Feed2VR.core.db import AppDatabase
    from Feed2VR.ui.main_window import MainWindow
    from Feed2VR.ui.widgets import NoWheelComboFilter

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")

    wheel_filter = NoWheelComboFilter()
    app.installEventFilter(wheel_filter)

    db = AppDatabase()
    win = MainWindow(db)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        _startup_failed()
        sys.exit(1)

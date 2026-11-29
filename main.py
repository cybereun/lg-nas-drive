"""Application entry point with single-instance IPC and --minimized support."""

from __future__ import annotations

import argparse
import ctypes
import subprocess
import sys

from PySide6.QtCore import Qt
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication

from lgnas.config import load_settings
from lgnas.constants import APP_DISPLAY_NAME, SINGLE_INSTANCE_KEY
from lgnas.ui.main_window import MainWindow
from lgnas.ui.theme import APP_STYLESHEET


def _relaunch_non_elevated_if_needed() -> bool:
    """If launched elevated (e.g. after UAC installer), delegate to standard Explorer shell.

    Windows isolates UAC-elevated network drive letters from standard explorer.exe,
    so running non-elevated ensures mounted drives (e.g. W:\\) are always visible.
    """
    if not getattr(sys, "frozen", False):
        return False
    if "--allow-admin" in sys.argv:
        return False
    try:
        is_admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False
    if not is_admin:
        return False
    try:
        subprocess.Popen(["explorer.exe", sys.executable])
        return True
    except Exception:
        return False


def _notify_running_instance() -> bool:
    """If another instance is already running, tell it to show its window and return True."""
    sock = QLocalSocket()
    sock.connectToServer(SINGLE_INSTANCE_KEY)
    if sock.waitForConnected(400):
        sock.write(b"SHOW")
        sock.flush()
        sock.waitForBytesWritten(400)
        sock.disconnectFromServer()
        return True
    return False


def main() -> int:
    if _relaunch_non_elevated_if_needed():
        return 0

    parser = argparse.ArgumentParser(description=APP_DISPLAY_NAME)
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="Start quietly in the Windows system tray",
    )
    args, qt_args = parser.parse_known_args()

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication([sys.argv[0], *qt_args])
    app.setApplicationName(APP_DISPLAY_NAME)
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(APP_STYLESHEET)

    if _notify_running_instance():
        return 0

    # Start local IPC server for single-instance focus handoff
    QLocalServer.removeServer(SINGLE_INSTANCE_KEY)
    server = QLocalServer()
    server.listen(SINGLE_INSTANCE_KEY)

    settings = load_settings()
    start_min = args.minimized or settings.start_minimized
    window = MainWindow(settings=settings, start_minimized=start_min)

    def _on_new_connection() -> None:
        conn = server.nextPendingConnection()
        if conn:
            conn.readyRead.connect(lambda: window.bring_to_front())
            conn.disconnected.connect(conn.deleteLater)
        window.bring_to_front()

    server.newConnection.connect(_on_new_connection)

    if not start_min:
        window.show()

    exit_code = app.exec()
    server.close()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())

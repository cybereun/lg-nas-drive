"""System tray controller with dynamic drive menu and status icon updates."""

from __future__ import annotations

import os
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from ..assets import make_qicon
from ..constants import APP_DISPLAY_NAME
from ..mount_engine import MountManager


class TrayController:
    """Manages the Windows system tray icon and context menu."""

    def __init__(
        self,
        manager: MountManager,
        on_show_window,
        on_connect_all,
        on_disconnect_all,
        on_reconnect_all,
        on_refresh_cache,
        on_open_admin,
        on_send_wol,
        on_check_update,
        on_quit,
    ) -> None:
        self.manager = manager
        self._on_show_window = on_show_window
        self._on_connect_all = on_connect_all
        self._on_disconnect_all = on_disconnect_all
        self._on_reconnect_all = on_reconnect_all
        self._on_refresh_cache = on_refresh_cache
        self._on_open_admin = on_open_admin
        self._on_send_wol = on_send_wol
        self._on_check_update = on_check_update
        self._on_quit = on_quit

        self.tray = QSystemTrayIcon()
        self.tray.setIcon(make_qicon("offline"))
        self.tray.setToolTip(APP_DISPLAY_NAME)

        self.menu = QMenu()
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._on_activated)

        self.refresh()
        self.tray.show()

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.DoubleClick,
            QSystemTrayIcon.ActivationReason.Trigger,
        ):
            self._on_show_window()

    def notify(self, title: str, message: str) -> None:
        if self.tray.isVisible():
            self.tray.showMessage(title, message, self.tray.icon(), 3500)

    def refresh(self) -> None:
        states = self.manager.get_all_states()
        connected = [s for s in states if s.status == "connected"]
        connecting = [s for s in states if s.status == "connecting"]
        errored = [s for s in states if s.status == "error"]

        if connected:
            modes = {s.active_mode for s in connected}
            if "lan" in modes:
                icon_state = "lan"
                status_text = f"● 내부망 연결됨 ({len(connected)}개 드라이브)"
            else:
                icon_state = "wan"
                status_text = f"● 외부망 연결됨 ({len(connected)}개 드라이브)"
        elif connecting:
            icon_state = "connecting"
            status_text = "◐ NAS 연결 중..."
        elif errored:
            icon_state = "error"
            status_text = "▲ 연결 오류 발생"
        else:
            icon_state = "offline"
            status_text = "○ 연결 대기 중"

        self.tray.setIcon(make_qicon(icon_state))
        self.tray.setToolTip(f"{APP_DISPLAY_NAME}\n{status_text}")

        self.menu.clear()

        header = QAction(f"{APP_DISPLAY_NAME}  |  {status_text}", self.menu)
        header.setEnabled(False)
        self.menu.addAction(header)
        self.menu.addSeparator()

        if connected:
            for st in connected:
                letter = st.drive_letter
                act = QAction(f"📂  {letter}: {st.volume_name} 열기", self.menu)
                act.triggered.connect(lambda _=False, l=letter: self._open_drive(l))
                self.menu.addAction(act)
            self.menu.addSeparator()

        act_connect = QAction("▶  전체 드라이브 연결", self.menu)
        act_connect.triggered.connect(self._on_connect_all)
        self.menu.addAction(act_connect)

        act_reconnect = QAction("↻  네트워크 재감지 및 재연결", self.menu)
        act_reconnect.triggered.connect(self._on_reconnect_all)
        self.menu.addAction(act_reconnect)

        act_refresh = QAction("🔄  폴더 목록 캐시 새로고침", self.menu)
        act_refresh.triggered.connect(self._on_refresh_cache)
        self.menu.addAction(act_refresh)

        act_disconnect = QAction("■  전체 드라이브 해제", self.menu)
        act_disconnect.triggered.connect(self._on_disconnect_all)
        self.menu.addAction(act_disconnect)

        self.menu.addSeparator()

        act_admin = QAction("🌐  LG NAS 관리자 웹 열기 (8000)", self.menu)
        act_admin.triggered.connect(self._on_open_admin)
        self.menu.addAction(act_admin)

        act_wol = QAction("⚡  WOL 원격 전원 켜기", self.menu)
        act_wol.triggered.connect(self._on_send_wol)
        self.menu.addAction(act_wol)

        self.menu.addSeparator()

        act_update = QAction("⬆  업데이트 확인", self.menu)
        act_update.triggered.connect(self._on_check_update)
        self.menu.addAction(act_update)

        act_open = QAction("⚙  설정 창 열기", self.menu)
        act_open.triggered.connect(self._on_show_window)
        self.menu.addAction(act_open)

        act_quit = QAction("✕  완전 종료 (드라이브 안전 해제)", self.menu)
        act_quit.triggered.connect(self._on_quit)
        self.menu.addAction(act_quit)

    @staticmethod
    def _open_drive(letter: str) -> None:
        try:
            os.startfile(f"{letter}:\\")
        except Exception:
            pass

    def hide(self) -> None:
        self.tray.hide()

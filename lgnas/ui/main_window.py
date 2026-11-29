"""Main PySide6 window for LG NAS Drive (NC5 / N2R5DD2)."""

from __future__ import annotations

import ctypes
import os
import subprocess
import threading
import webbrowser

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QColor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..assets import make_qicon
from ..autostart import is_autostart_enabled, set_autostart
from ..config import DriveMapping, NasSettings, save_settings
from ..constants import (
    APP_DISPLAY_NAME,
    APP_VERSION,
    PROTOCOL_FTP,
)
from ..mount_engine import (
    MountManager,
    MountState,
    find_rclone_binary,
    find_winfsp_installer,
)
from ..network import (
    DiagnosticItem,
    detect_network_route,
    get_admin_web_url,
    is_winfsp_installed,
    run_full_diagnostics,
    send_wol,
    test_ftp_login,
)
from ..updater import (
    RELEASES_PAGE_URL,
    ReleaseInfo,
    check_for_update,
    clear_update_attempt,
    download_installer,
    has_recent_update_attempt,
    launch_silent_upgrade,
    record_update_attempt,
)
from .console_tab import NasConsoleTab
from .drive_dialog import DriveMappingDialog
from .tray import TrayController


class _UpdateCheckWorker(QThread):
    finished = Signal(bool, object, str, bool)  # has_update, ReleaseInfo|None, msg, manual

    def __init__(self, manual: bool = False) -> None:
        super().__init__()
        self.manual = manual

    def run(self) -> None:
        has_update, info, msg = check_for_update(APP_VERSION)
        self.finished.emit(has_update, info, msg, self.manual)


class _UpdateDownloadWorker(QThread):
    progress = Signal(int, int)
    finished = Signal(bool, str, str)  # ok, installer_path, error_msg

    def __init__(self, release: ReleaseInfo) -> None:
        super().__init__()
        self.release = release
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        try:
            path = download_installer(
                self.release,
                progress_cb=lambda done, total: self.progress.emit(done, total),
                cancel_check=lambda: self._cancelled,
            )
            self.finished.emit(True, str(path), "")
        except Exception as exc:
            self.finished.emit(False, "", str(exc))


class _PreUpgradeWorker(QThread):
    """Safely unmounts drives off the UI thread so the window never freezes."""

    finished = Signal(str)  # installer_path

    def __init__(self, manager: MountManager, installer_path: str) -> None:
        super().__init__()
        self.manager = manager
        self.installer_path = installer_path

    def run(self) -> None:
        self.manager.shutdown()
        self.finished.emit(self.installer_path)


class _UpdateProgressDialog(QDialog):
    """Visible, crisp 3-stage update progress dialog so users always see what is happening."""

    def __init__(self, version: str, on_cancel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._on_cancel = on_cancel
        self._allow_close = False
        self.setWindowTitle(f"LG NAS Drive v{version} 업데이트")
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setFixedWidth(440)
        self.setWindowFlags(
            self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)

        self.lbl_title = QLabel(f"⬇ 새 버전 v{version} 업데이트 진행 중")
        self.lbl_title.setStyleSheet("font-size: 15px; font-weight: 800; color: #0F172A;")
        layout.addWidget(self.lbl_title)

        self.lbl_stage = QLabel("1 / 3 단계 · 설치 파일 다운로드 준비 중...")
        self.lbl_stage.setStyleSheet("font-size: 13px; font-weight: 700; color: #A50034;")
        layout.addWidget(self.lbl_stage)

        self.lbl_detail = QLabel("GitHub Releases에서 최신 설치 파일을 내려받고 있습니다.")
        self.lbl_detail.setStyleSheet("font-size: 12px; color: #475569;")
        self.lbl_detail.setWordWrap(True)
        layout.addWidget(self.lbl_detail)

        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.bar.setFixedHeight(14)
        layout.addWidget(self.bar)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.btn_cancel = QPushButton("취소")
        self.btn_cancel.clicked.connect(self._handle_cancel)
        btn_row.addWidget(self.btn_cancel)
        layout.addLayout(btn_row)

    def _handle_cancel(self) -> None:
        self.btn_cancel.setEnabled(False)
        self.lbl_detail.setText("업데이트를 취소하고 있습니다...")
        if callable(self._on_cancel):
            self._on_cancel()

    def set_download_progress(self, done: int, total: int) -> None:
        if total > 0:
            pct = min(100, int(done * 100 / total))
            self.bar.setRange(0, 100)
            self.bar.setValue(pct)
            self.lbl_stage.setText(f"1 / 3 단계 · 설치 파일 다운로드 중 ({pct}%)")
            self.lbl_detail.setText(
                f"{done / (1024 * 1024):.1f} MB / {total / (1024 * 1024):.1f} MB 다운로드 완료"
            )

    def set_stage_unmounting(self) -> None:
        self.btn_cancel.setEnabled(False)
        self.bar.setRange(0, 0)  # smooth indeterminate busy bar
        self.lbl_stage.setText("2 / 3 단계 · 드라이브 및 탐색기 안전 정리 중...")
        self.lbl_detail.setText(
            "연결된 가상 드라이브의 캐시를 저장하고 열려 있는 탐색기 창을 [내 PC]로 이동하고 있습니다."
        )

    def set_stage_launching(self) -> None:
        self.btn_cancel.setEnabled(False)
        self.bar.setRange(0, 0)
        self.lbl_stage.setText("3 / 3 단계 · 설치 프로그램 실행 및 관리자 권한 대기 중...")
        self.lbl_detail.setText(
            "Windows 관리자 권한(UAC) 창이 나타나면 [예]를 눌러 주세요.\n"
            "잠시 후 설치 진행 막대 창이 표시되며, 설치가 끝나면 새 버전이 자동으로 실행됩니다."
        )

    def force_close(self) -> None:
        self._allow_close = True
        self.accept()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._allow_close:
            event.accept()
        elif self.btn_cancel.isEnabled():
            self._handle_cancel()
            event.ignore()
        else:
            event.ignore()


class _DiagnosticWorker(QThread):
    progress = Signal(str)
    finished = Signal(list)

    def __init__(self, settings: NasSettings) -> None:
        super().__init__()
        self.settings = settings

    def run(self) -> None:
        rclone = find_rclone_binary()
        items = run_full_diagnostics(
            self.settings,
            rclone_path=str(rclone) if rclone else None,
            progress_cb=lambda msg: self.progress.emit(msg),
        )
        self.finished.emit(items)


class _LoginTestWorker(QThread):
    finished = Signal(bool, str)

    def __init__(self, settings: NasSettings) -> None:
        super().__init__()
        self.settings = settings

    def run(self) -> None:
        route = detect_network_route(self.settings, PROTOCOL_FTP)
        if route.mode == "offline":
            self.finished.emit(False, route.reason)
            return
        ok, msg = test_ftp_login(
            host=route.host,
            port=route.port,
            username=self.settings.username,
            password=self.settings.get_password(),
        )
        prefix = f"[{route.mode_label}] "
        self.finished.emit(ok, prefix + msg)


class DriveCardWidget(QFrame):
    """Card displaying one configured drive mapping with instant actions."""

    def __init__(
        self,
        mapping: DriveMapping,
        state: MountState,
        on_toggle,
        on_open,
        on_edit,
        on_delete,
    ) -> None:
        super().__init__()
        self.setObjectName("DriveCard")
        self.mapping = mapping
        self.state = state

        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(14)

        # Drive letter badge
        badge = QLabel(f"{mapping.normalized_letter()}:")
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setFixedSize(54, 54)
        bg, fg = self._badge_colors(state.status, state.active_mode)
        badge.setStyleSheet(
            f"background-color: {bg}; color: {fg}; border-radius: 12px; "
            f"font-size: 20px; font-weight: 800;"
        )
        layout.addWidget(badge)

        # Middle info stack
        info = QVBoxLayout()
        info.setSpacing(4)

        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        name_lbl = QLabel(mapping.volume_name or "LG NAS")
        name_lbl.setStyleSheet("font-size: 15px; font-weight: 700; color: #0F172A;")
        top_row.addWidget(name_lbl)

        proto_pill = QLabel(mapping.protocol.upper())
        proto_pill.setStyleSheet(
            "background-color: #F1F5F9; color: #334155; padding: 2px 8px; "
            "border-radius: 6px; font-size: 11px; font-weight: 700;"
        )
        top_row.addWidget(proto_pill)

        if mapping.auto_mount:
            auto_pill = QLabel("자동연결")
            auto_pill.setStyleSheet(
                "background-color: #ECFDF5; color: #047857; padding: 2px 8px; "
                "border-radius: 6px; font-size: 11px; font-weight: 600;"
            )
            top_row.addWidget(auto_pill)

        top_row.addStretch()
        info.addLayout(top_row)

        path_lbl = QLabel(f"원격 폴더: {mapping.normalized_remote_path()}")
        path_lbl.setStyleSheet("font-size: 12px; color: #475569;")
        info.addWidget(path_lbl)

        status_lbl = QLabel(state.message or "대기 중")
        status_color = {
            "connected": "#059669",
            "connecting": "#D97706",
            "error": "#DC2626",
        }.get(state.status, "#64748B")
        status_lbl.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {status_color};")
        status_lbl.setWordWrap(True)
        info.addWidget(status_lbl)

        layout.addLayout(info, 1)

        # Right action buttons
        actions = QHBoxLayout()
        actions.setSpacing(8)

        open_btn = QPushButton("탐색기 열기")
        open_btn.setEnabled(state.status == "connected")
        open_btn.clicked.connect(lambda: on_open(mapping.normalized_letter()))
        actions.addWidget(open_btn)

        if state.status == "connected":
            toggle_btn = QPushButton("해제")
            toggle_btn.setObjectName("DangerBtn")
        elif state.status == "connecting":
            toggle_btn = QPushButton("연결 중...")
            toggle_btn.setEnabled(False)
        else:
            toggle_btn = QPushButton("연결")
            toggle_btn.setObjectName("SuccessBtn")
        toggle_btn.setMinimumWidth(78)
        toggle_btn.clicked.connect(lambda: on_toggle(mapping.id))
        actions.addWidget(toggle_btn)

        edit_btn = QPushButton("편집")
        edit_btn.setEnabled(state.status != "connected")
        edit_btn.setToolTip("연결을 해제한 상태에서 편집할 수 있습니다." if state.status == "connected" else "드라이브 설정 편집")
        edit_btn.clicked.connect(lambda: on_edit(mapping.id))
        actions.addWidget(edit_btn)

        del_btn = QPushButton("삭제")
        del_btn.setEnabled(state.status != "connected")
        del_btn.clicked.connect(lambda: on_delete(mapping.id))
        actions.addWidget(del_btn)

        layout.addLayout(actions)

    @staticmethod
    def _badge_colors(status: str, mode: str) -> tuple[str, str]:
        if status == "connected":
            if mode == "wan":
                return "#DBEAFE", "#1D4ED8"
            return "#D1FAE5", "#047857"
        if status == "connecting":
            return "#FEF3C7", "#B45309"
        if status == "error":
            return "#FEE2E2", "#B91C1C"
        return "#F1F5F9", "#475569"


class MainWindow(QMainWindow):
    """Main desktop dashboard for LG NAS Drive (NC5)."""

    sig_state_changed = Signal()
    sig_log_line = Signal(str)
    sig_notify = Signal(str, str)

    def __init__(self, settings: NasSettings, start_minimized: bool = False) -> None:
        super().__init__()
        self.settings = settings
        self._quitting = False
        self._diag_worker: _DiagnosticWorker | None = None
        self._login_worker: _LoginTestWorker | None = None
        self._update_check_worker: _UpdateCheckWorker | None = None
        self._update_dl_worker: _UpdateDownloadWorker | None = None
        self._pre_upgrade_worker: _PreUpgradeWorker | None = None
        self._update_dialog: _UpdateProgressDialog | None = None
        self._pending_release: ReleaseInfo | None = None

        self.setWindowTitle(f"{APP_DISPLAY_NAME} v{APP_VERSION}")
        self.setWindowIcon(make_qicon())
        self.resize(880, 650)
        self.setMinimumSize(780, 560)

        self.manager = MountManager(
            settings=self.settings,
            on_state_changed=lambda: self.sig_state_changed.emit(),
            on_log=lambda line: self.sig_log_line.emit(line),
            on_notify=lambda t, m: self.sig_notify.emit(t, m),
        )

        self.sig_state_changed.connect(self._refresh_ui)
        self.sig_log_line.connect(self._append_log_line)
        self.sig_notify.connect(self._show_tray_notification)

        self._build_ui()
        self._load_settings_to_form()

        self.tray = TrayController(
            manager=self.manager,
            on_show_window=self.bring_to_front,
            on_connect_all=self._on_connect_all,
            on_disconnect_all=self._on_disconnect_all,
            on_reconnect_all=self._on_reconnect_all,
            on_refresh_cache=self._on_refresh_dir_caches,
            on_open_admin=self._on_open_admin_web,
            on_send_wol=self._on_send_wol,
            on_check_update=lambda: self._start_update_check(manual=True),
            on_quit=self.quit_application,
        )

        self._refresh_ui()
        self.manager.start_watchdog()
        self.manager.log(f"{APP_DISPLAY_NAME} v{APP_VERSION} 시작됨 (내부 주소: {self.settings.lan_host})")

        # Periodic GitHub Release auto-update checker (4s after launch + every 6h)
        self._update_timer = QTimer(self)
        self._update_timer.setInterval(6 * 60 * 60 * 1000)
        self._update_timer.timeout.connect(lambda: self._start_update_check(manual=False))
        self._update_timer.start()
        if self.settings.auto_check_updates:
            QTimer.singleShot(4000, lambda: self._start_update_check(manual=False))

        # If credentials exist and auto-connect enabled, connect right away
        if self.settings.auto_connect_on_start and self.settings.username:
            self._on_connect_all()
        elif not self.settings.username and not start_minimized:
            self.tabs.setCurrentIndex(2)  # Jump straight to Settings on first launch

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Top header banner
        header = QFrame()
        header.setObjectName("HeaderBanner")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(22, 16, 22, 16)
        header_layout.setSpacing(14)

        icon_lbl = QLabel()
        icon_lbl.setPixmap(make_qicon().pixmap(42, 42))
        header_layout.addWidget(icon_lbl)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_lbl = QLabel(APP_DISPLAY_NAME)
        title_lbl.setObjectName("AppTitle")
        sub_lbl = QLabel(f"N2R5DD2 탐색기 드라이브 · {self.settings.lan_host}")
        sub_lbl.setObjectName("AppSubtitle")
        self.header_subtitle = sub_lbl
        title_col.addWidget(title_lbl)
        title_col.addWidget(sub_lbl)
        header_layout.addLayout(title_col)

        self.route_pill = QLabel("○ 연결 대기 중")
        self.route_pill.setObjectName("RoutePill")
        header_layout.addWidget(self.route_pill)

        header_layout.addStretch()

        self.btn_connect_all = QPushButton("▶ 전체 연결")
        self.btn_connect_all.setObjectName("PrimaryBtn")
        self.btn_connect_all.clicked.connect(self._on_connect_all)
        header_layout.addWidget(self.btn_connect_all)

        self.btn_disconnect_all = QPushButton("■ 전체 해제")
        self.btn_disconnect_all.clicked.connect(self._on_disconnect_all)
        header_layout.addWidget(self.btn_disconnect_all)

        btn_admin = QPushButton("🌐 관리자 웹")
        btn_admin.clicked.connect(self._on_open_admin_web)
        header_layout.addWidget(btn_admin)

        main_layout.addWidget(header)

        # Tabs
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        main_layout.addWidget(self.tabs, 1)

        self.console_tab = NasConsoleTab(
            settings=self.settings,
            on_log=self.manager.log,
            on_send_wol=self._on_send_wol,
            is_drive_connected_fn=self.manager.is_any_connected,
            get_mounted_root_fn=self._get_first_mounted_root,
        )

        self.tabs.addTab(self._build_drives_tab(), "  드라이브 관리  ")
        self.tabs.addTab(self.console_tab, "  📊 NAS 관리 콘솔  ")
        self.tabs.addTab(self._build_settings_tab(), "  연결 및 계정 설정  ")
        self.tabs.addTab(self._build_diagnostics_tab(), "  상태 진단 및 도구  ")
        self.tabs.addTab(self._build_logs_tab(), "  실시간 로그  ")
        self.tabs.currentChanged.connect(self._on_tab_changed)

    # ------------------------------------------------------------------
    # Tab 1: Drives
    # ------------------------------------------------------------------
    def _build_drives_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(14)

        # Optional auto-update banner (shown when a newer GitHub Release is available)
        self.update_banner = QFrame()
        self.update_banner.setStyleSheet(
            "QFrame { background-color: #ECFDF5; border: 1px solid #10B981; border-radius: 10px; }"
        )
        ub_vbox = QVBoxLayout(self.update_banner)
        ub_vbox.setContentsMargins(14, 10, 14, 10)
        ub_vbox.setSpacing(6)
        ub_top = QHBoxLayout()
        self.lbl_update_banner = QLabel("🎉 새 버전이 출시되었습니다!")
        self.lbl_update_banner.setStyleSheet("color: #065F46; font-weight: 700; border: none;")
        self.lbl_update_banner.setWordWrap(True)
        ub_top.addWidget(self.lbl_update_banner, 1)
        self.btn_install_update = QPushButton("⬇ 지금 업데이트 및 재실행")
        self.btn_install_update.setObjectName("SuccessBtn")
        self.btn_install_update.clicked.connect(self._on_start_update_download)
        ub_top.addWidget(self.btn_install_update)
        ub_vbox.addLayout(ub_top)
        self.update_progress = QProgressBar()
        self.update_progress.setRange(0, 100)
        self.update_progress.setVisible(False)
        self.update_progress.setFixedHeight(16)
        ub_vbox.addWidget(self.update_progress)
        self.update_banner.setVisible(False)
        layout.addWidget(self.update_banner)

        # Optional WinFsp warning banner (hidden if installed)
        self.winfsp_banner = QFrame()
        self.winfsp_banner.setObjectName("WarnBanner")
        wb_layout = QHBoxLayout(self.winfsp_banner)
        wb_layout.setContentsMargins(14, 10, 14, 10)
        wb_lbl = QLabel(
            "⚠ 가상 드라이브 드라이버(WinFsp)가 아직 설치되지 않았습니다. "
            "탐색기에 드라이브를 연결하려면 WinFsp를 먼저 설치해 주세요."
        )
        wb_lbl.setWordWrap(True)
        wb_lbl.setStyleSheet("color: #92400E; font-weight: 600;")
        wb_layout.addWidget(wb_lbl, 1)
        self.btn_install_winfsp = QPushButton("WinFsp 지금 설치")
        self.btn_install_winfsp.setObjectName("PrimaryBtn")
        self.btn_install_winfsp.clicked.connect(self._on_install_winfsp)
        wb_layout.addWidget(self.btn_install_winfsp)
        layout.addWidget(self.winfsp_banner)

        # Optional account missing banner
        self.account_banner = QFrame()
        self.account_banner.setObjectName("WarnBanner")
        ab_layout = QHBoxLayout(self.account_banner)
        ab_layout.setContentsMargins(14, 10, 14, 10)
        ab_lbl = QLabel("🔑 LG NAS 아이디와 비밀번호가 아직 설정되지 않았습니다. [연결 및 계정 설정]에서 입력해 주세요.")
        ab_lbl.setStyleSheet("color: #92400E; font-weight: 600;")
        ab_layout.addWidget(ab_lbl, 1)
        ab_btn = QPushButton("계정 설정으로 이동")
        ab_btn.clicked.connect(lambda: self.tabs.setCurrentIndex(2))
        ab_layout.addWidget(ab_btn)
        layout.addWidget(self.account_banner)

        # Action bar
        bar = QHBoxLayout()
        sec_lbl = QLabel("연결할 탐색기 드라이브 목록")
        sec_lbl.setObjectName("SectionTitle")
        bar.addWidget(sec_lbl)
        bar.addStretch()

        btn_refresh_dir = QPushButton("🔄 폴더 새로고침")
        btn_refresh_dir.setToolTip("다른 기기에서 추가한 파일이 바로 보이도록 폴더 목록 캐시를 갱신합니다.")
        btn_refresh_dir.clicked.connect(self._on_refresh_dir_caches)
        bar.addWidget(btn_refresh_dir)

        btn_reconnect = QPushButton("↻ 네트워크 재감지")
        btn_reconnect.clicked.connect(self._on_reconnect_all)
        bar.addWidget(btn_reconnect)

        btn_add = QPushButton("+ 새 드라이브 추가")
        btn_add.setObjectName("PrimaryBtn")
        btn_add.clicked.connect(self._on_add_drive)
        bar.addWidget(btn_add)
        layout.addLayout(bar)

        # Scrollable cards area
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self.drives_container = QWidget()
        self.drives_vbox = QVBoxLayout(self.drives_container)
        self.drives_vbox.setContentsMargins(0, 0, 4, 0)
        self.drives_vbox.setSpacing(10)
        self.drives_vbox.addStretch()
        scroll.setWidget(self.drives_container)
        layout.addWidget(scroll, 1)

        tip = QLabel(
            "💡 연결된 드라이브는 윈도우 탐색기(내 PC)에 일반 디스크처럼 바로 표시되며, "
            "복사 · 이동 · 삭제 · 이름 변경 · 문서 직접 편집을 모두 지원합니다."
        )
        tip.setObjectName("MutedText")
        tip.setWordWrap(True)
        layout.addWidget(tip)
        return page

    # ------------------------------------------------------------------
    # Tab 2: Settings
    # ------------------------------------------------------------------
    def _build_settings_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(16)

        # Card 1: Account & Network
        card1 = QFrame()
        card1.setObjectName("Card")
        c1 = QVBoxLayout(card1)
        c1.setContentsMargins(18, 16, 18, 16)
        c1.setSpacing(12)

        t1 = QLabel("LG NAS 접속 주소 및 계정")
        t1.setObjectName("SectionTitle")
        c1.addWidget(t1)

        form1 = QFormLayout()
        form1.setSpacing(10)

        self.in_lan_host = QLineEdit()
        self.in_lan_host.setPlaceholderText("예: 192.168.0.100")
        form1.addRow("내부 고정 IP (집/공유기)", self.in_lan_host)

        self.in_wan_host = QLineEdit()
        self.in_wan_host.setPlaceholderText("외부 접속용 DDNS 또는 공인 IP (예: mynas.iptime.org · 선택)")
        form1.addRow("외부 주소 (원격지용)", self.in_wan_host)

        self.in_mac = QLineEdit()
        self.in_mac.setPlaceholderText("예: AA:BB:CC:DD:EE:FF (선택 · WOL 사용 시 입력)")
        form1.addRow("NAS MAC 주소 (WOL용)", self.in_mac)

        ports_row = QHBoxLayout()
        self.in_ftp_port = QSpinBox()
        self.in_ftp_port.setRange(1, 65535)
        self.in_sftp_port = QSpinBox()
        self.in_sftp_port.setRange(1, 65535)
        self.in_admin_port = QSpinBox()
        self.in_admin_port.setRange(1, 65535)
        ports_row.addWidget(QLabel("FTP:"))
        ports_row.addWidget(self.in_ftp_port)
        ports_row.addSpacing(10)
        ports_row.addWidget(QLabel("SFTP:"))
        ports_row.addWidget(self.in_sftp_port)
        ports_row.addSpacing(10)
        ports_row.addWidget(QLabel("관리자 웹:"))
        ports_row.addWidget(self.in_admin_port)
        ports_row.addStretch()
        form1.addRow("포트 설정", ports_row)

        self.in_username = QLineEdit()
        self.in_username.setPlaceholderText("LG NAS 로그인 아이디 (예: admin 또는 사용자 계정)")
        form1.addRow("NAS 아이디", self.in_username)

        pw_row = QHBoxLayout()
        self.in_password = QLineEdit()
        self.in_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.in_password.setPlaceholderText("Windows DPAPI로 안전하게 암호화되어 저장됩니다")
        self.btn_toggle_pw = QPushButton("표시")
        self.btn_toggle_pw.setCheckable(True)
        self.btn_toggle_pw.setFixedWidth(64)
        self.btn_toggle_pw.toggled.connect(
            lambda checked: self.in_password.setEchoMode(
                QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
            )
        )
        pw_row.addWidget(self.in_password, 1)
        pw_row.addWidget(self.btn_toggle_pw)
        form1.addRow("NAS 비밀번호", pw_row)

        test_row = QHBoxLayout()
        self.btn_test_login = QPushButton("🔍 연결 및 로그인 테스트")
        self.btn_test_login.clicked.connect(self._on_test_login)
        self.lbl_test_result = QLabel("")
        self.lbl_test_result.setWordWrap(True)
        test_row.addWidget(self.btn_test_login)
        test_row.addWidget(self.lbl_test_result, 1)
        form1.addRow("", test_row)

        c1.addLayout(form1)
        layout.addWidget(card1)

        # Card 2: Network switching & startup options
        card2 = QFrame()
        card2.setObjectName("Card")
        c2 = QVBoxLayout(card2)
        c2.setContentsMargins(18, 16, 18, 16)
        c2.setSpacing(10)

        t2 = QLabel("자동 전환 · 시작프로그램 · 성능 설정")
        t2.setObjectName("SectionTitle")
        c2.addWidget(t2)

        form2 = QFormLayout()
        form2.setSpacing(10)

        self.in_prefer_mode = QComboBox()
        self.in_prefer_mode.addItem("자동 전환 (집에서는 내부망 고속 연결, 밖에서는 외부망 자동 전환)", "auto")
        self.in_prefer_mode.addItem("내부망 고정 (로컬 IP 전용)", "lan")
        self.in_prefer_mode.addItem("외부망 고정 (DDNS/공인 IP 전용)", "wan")
        form2.addRow("네트워크 선택 방식", self.in_prefer_mode)

        self.in_vfs_mode = QComboBox()
        self.in_vfs_mode.addItem("full (추천 · 동영상 즉시 재생 & 사진 미리보기 고속화)", "full")
        self.in_vfs_mode.addItem("writes (쓰기 전용 캐시 · 최소 디스크 사용)", "writes")
        form2.addRow("VFS 캐시 모드", self.in_vfs_mode)

        perf_row = QHBoxLayout()
        self.in_cache_gb = QSpinBox()
        self.in_cache_gb.setRange(1, 50)
        self.in_cache_gb.setSuffix(" GB")
        self.in_ftp_conc = QSpinBox()
        self.in_ftp_conc.setRange(0, 16)
        self.in_ftp_conc.setSpecialValueText("무제한 (권장)")
        self.in_ftp_conc.setSuffix(" 세션")
        perf_row.addWidget(QLabel("최대 임시 캐시:"))
        perf_row.addWidget(self.in_cache_gb)
        perf_row.addSpacing(12)
        perf_row.addWidget(QLabel("FTP 동시 연결:"))
        perf_row.addWidget(self.in_ftp_conc)
        perf_row.addStretch()
        form2.addRow("VFS 성능 튜닝", perf_row)
        c2.addLayout(form2)

        self.chk_startup = QCheckBox("윈도우 시작 시 자동 실행 (시스템 트레이로 조용히 시작)")
        self.chk_auto_connect = QCheckBox("앱 실행 시 활성화된 드라이브 자동 연결")
        self.chk_auto_switch = QCheckBox("네트워크 변경 감지 시 내부망 ↔ 외부망 자동 전환 및 끊김 자동 재연결")
        self.chk_min_tray = QCheckBox("창 닫기(X) 버튼 클릭 시 종료하지 않고 시스템 트레이에 상주")
        self.chk_disable_epsv = QCheckBox("외부망 FTP 접속 시 PASV 호환 모드 사용 (공유기 패시브 포트포워딩 환경 권장)")

        for chk in (
            self.chk_startup,
            self.chk_auto_connect,
            self.chk_auto_switch,
            self.chk_min_tray,
            self.chk_disable_epsv,
        ):
            c2.addWidget(chk)

        layout.addWidget(card2)

        # Card 3: App Info & Software Update
        card3 = QFrame()
        card3.setObjectName("Card")
        c3 = QVBoxLayout(card3)
        c3.setContentsMargins(18, 16, 18, 16)
        c3.setSpacing(10)

        t3 = QLabel("앱 정보 및 소프트웨어 업데이트")
        t3.setObjectName("SectionTitle")
        c3.addWidget(t3)

        ver_row = QHBoxLayout()
        ver_badge = QLabel(f"현재 버전: v{APP_VERSION}")
        ver_badge.setStyleSheet(
            "background-color: #F1F5F9; color: #0F172A; padding: 4px 10px; "
            "border-radius: 8px; font-weight: 700;"
        )
        ver_row.addWidget(ver_badge)

        self.lbl_settings_update_status = QLabel("GitHub 최신 릴리즈를 확인해 자동 업데이트할 수 있습니다.")
        self.lbl_settings_update_status.setObjectName("MutedText")
        self.lbl_settings_update_status.setWordWrap(True)
        ver_row.addWidget(self.lbl_settings_update_status, 1)
        c3.addLayout(ver_row)

        self.chk_auto_update = QCheckBox("GitHub 새 릴리즈 자동 감지 및 자동 다운로드·설치 후 재실행")
        c3.addWidget(self.chk_auto_update)

        upd_btn_row = QHBoxLayout()
        self.btn_settings_check_update = QPushButton("⬆ 지금 업데이트 확인")
        self.btn_settings_check_update.setObjectName("PrimaryBtn")
        self.btn_settings_check_update.clicked.connect(lambda: self._start_update_check(manual=True))
        upd_btn_row.addWidget(self.btn_settings_check_update)

        btn_open_releases = QPushButton("🌐 GitHub 릴리즈 페이지 열기")
        btn_open_releases.clicked.connect(lambda: webbrowser.open(RELEASES_PAGE_URL))
        upd_btn_row.addWidget(btn_open_releases)
        upd_btn_row.addStretch()
        c3.addLayout(upd_btn_row)

        layout.addWidget(card3)

        # Save bar
        save_row = QHBoxLayout()
        save_row.addStretch()
        btn_save = QPushButton("💾 설정 저장")
        btn_save.setObjectName("PrimaryBtn")
        btn_save.setMinimumWidth(140)
        btn_save.clicked.connect(self._on_save_settings)
        save_row.addWidget(btn_save)
        layout.addLayout(save_row)
        layout.addStretch()

        scroll.setWidget(page)
        return scroll

    # ------------------------------------------------------------------
    # Tab 3: Diagnostics & Tools
    # ------------------------------------------------------------------
    def _build_diagnostics_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(14)

        top_bar = QHBoxLayout()
        lbl = QLabel("LG NAS 연결 상태 및 시스템 실시간 진단")
        lbl.setObjectName("SectionTitle")
        top_bar.addWidget(lbl)
        top_bar.addStretch()

        self.lbl_diag_progress = QLabel("")
        self.lbl_diag_progress.setObjectName("MutedText")
        top_bar.addWidget(self.lbl_diag_progress)

        self.btn_run_diag = QPushButton("🩺 지금 전체 진단 실행")
        self.btn_run_diag.setObjectName("PrimaryBtn")
        self.btn_run_diag.clicked.connect(self._on_run_diagnostics)
        top_bar.addWidget(self.btn_run_diag)
        layout.addLayout(top_bar)

        self.diag_table = QTableWidget(0, 4)
        self.diag_table.setHorizontalHeaderLabels(["구분", "점검 항목", "상태", "상세 내용"])
        self.diag_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.diag_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.diag_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.diag_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.diag_table.verticalHeader().setVisible(False)
        self.diag_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.diag_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        layout.addWidget(self.diag_table, 1)

        # Utility tools card
        tools_card = QFrame()
        tools_card.setObjectName("Card")
        grid = QGridLayout(tools_card)
        grid.setContentsMargins(16, 14, 16, 14)
        grid.setSpacing(10)

        btn_web = QPushButton("🌐 LG NAS 관리자 웹 열기 (8000포트)")
        btn_web.clicked.connect(self._on_open_admin_web)
        grid.addWidget(btn_web, 0, 0)

        btn_wol = QPushButton("⚡ WOL 원격 전원 켜기")
        btn_wol.clicked.connect(self._on_send_wol)
        grid.addWidget(btn_wol, 0, 1)

        btn_cache = QPushButton("🧹 로컬 VFS 임시 캐시 비우기")
        btn_cache.clicked.connect(self._on_clear_cache)
        grid.addWidget(btn_cache, 1, 0)

        btn_smb1 = QPushButton("🛠 구형 SMB 1.0 활성화 도우미 (선택 · 관리자 권한)")
        btn_smb1.clicked.connect(self._on_enable_smb1)
        grid.addWidget(btn_smb1, 1, 1)

        btn_check_upd = QPushButton(f"⬆ 최신 릴리즈 업데이트 확인 (현재 v{APP_VERSION})")
        btn_check_upd.clicked.connect(lambda: self._start_update_check(manual=True))
        grid.addWidget(btn_check_upd, 2, 0, 1, 2)

        layout.addWidget(tools_card)
        return page

    # ------------------------------------------------------------------
    # Tab 4: Logs
    # ------------------------------------------------------------------
    def _build_logs_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(10)

        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("LogView")
        self.log_view.setReadOnly(True)

        bar = QHBoxLayout()
        lbl = QLabel("마운트 및 자동 전환 로그")
        lbl.setObjectName("SectionTitle")
        bar.addWidget(lbl)
        bar.addStretch()

        btn_copy = QPushButton("로그 복사")
        btn_copy.clicked.connect(lambda: QApplication.clipboard().setText(self.log_view.toPlainText()))
        bar.addWidget(btn_copy)

        btn_clear = QPushButton("화면 지우기")
        btn_clear.clicked.connect(self.log_view.clear)
        bar.addWidget(btn_clear)
        layout.addLayout(bar)
        layout.addWidget(self.log_view, 1)
        return page

    # ------------------------------------------------------------------
    # State Sync & UI Refresh
    # ------------------------------------------------------------------
    def _load_settings_to_form(self) -> None:
        s = self.settings
        self.in_lan_host.setText(s.lan_host)
        self.in_wan_host.setText(s.wan_host)
        self.in_mac.setText(s.mac_address)
        self.in_ftp_port.setValue(int(s.ftp_port))
        self.in_sftp_port.setValue(int(s.sftp_port))
        self.in_admin_port.setValue(int(s.admin_port))
        self.in_username.setText(s.username)
        self.in_password.setText(s.get_password())

        for idx in range(self.in_prefer_mode.count()):
            if self.in_prefer_mode.itemData(idx) == s.prefer_mode:
                self.in_prefer_mode.setCurrentIndex(idx)
                break

        for idx in range(self.in_vfs_mode.count()):
            if self.in_vfs_mode.itemData(idx) == (s.vfs_cache_mode or "full"):
                self.in_vfs_mode.setCurrentIndex(idx)
                break

        self.in_cache_gb.setValue(int(s.vfs_cache_max_size_gb))
        self.in_ftp_conc.setValue(max(0, int(s.ftp_concurrency)))
        self.chk_startup.setChecked(is_autostart_enabled() or s.start_with_windows)
        self.chk_auto_connect.setChecked(s.auto_connect_on_start)
        self.chk_auto_switch.setChecked(s.auto_switch_network)
        self.chk_min_tray.setChecked(s.minimize_to_tray)
        self.chk_disable_epsv.setChecked(s.ftp_disable_epsv_on_wan)
        self.chk_auto_update.setChecked(s.auto_check_updates and s.auto_install_updates)

    def _collect_settings_from_form(self) -> NasSettings:
        s = self.settings
        s.lan_host = self.in_lan_host.text().strip() or "192.168.0.100"
        s.wan_host = self.in_wan_host.text().strip()
        s.mac_address = self.in_mac.text().strip()
        s.ftp_port = self.in_ftp_port.value()
        s.sftp_port = self.in_sftp_port.value()
        s.admin_port = self.in_admin_port.value()
        s.username = self.in_username.text().strip()
        s.set_password(self.in_password.text())
        s.prefer_mode = str(self.in_prefer_mode.currentData() or "auto")
        s.vfs_cache_mode = str(self.in_vfs_mode.currentData() or "full")
        s.vfs_cache_max_size_gb = self.in_cache_gb.value()
        s.ftp_concurrency = max(0, self.in_ftp_conc.value())
        s.config_version = 3
        s.start_with_windows = self.chk_startup.isChecked()
        s.auto_connect_on_start = self.chk_auto_connect.isChecked()
        s.auto_switch_network = self.chk_auto_switch.isChecked()
        s.auto_reconnect = self.chk_auto_switch.isChecked()
        self.settings.minimize_to_tray = self.chk_min_tray.isChecked()
        self.settings.ftp_disable_epsv_on_wan = self.chk_disable_epsv.isChecked()
        self.settings.auto_check_updates = self.chk_auto_update.isChecked()
        self.settings.auto_install_updates = self.chk_auto_update.isChecked()
        return s

    def _refresh_ui(self) -> None:
        winfsp_ok, _ = is_winfsp_installed()
        self.winfsp_banner.setVisible(not winfsp_ok)
        self.account_banner.setVisible(not bool(self.settings.username))
        self.header_subtitle.setText(
            f"N2R5DD2 탐색기 드라이브 · {self.settings.lan_host}"
        )

        # Rebuild drive cards cleanly
        while self.drives_vbox.count() > 1:
            item = self.drives_vbox.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()

        states = self.manager.get_all_states()
        state_map = {st.drive_id: st for st in states}

        for mapping in self.settings.drives:
            st = state_map.get(mapping.id)
            if not st:
                continue
            card = DriveCardWidget(
                mapping=mapping,
                state=st,
                on_toggle=self._on_toggle_drive,
                on_open=self._on_open_drive,
                on_edit=self._on_edit_drive,
                on_delete=self._on_delete_drive,
            )
            self.drives_vbox.insertWidget(self.drives_vbox.count() - 1, card)

        # Update top status pill
        connected = [s for s in states if s.status == "connected"]
        connecting = [s for s in states if s.status == "connecting"]
        errored = [s for s in states if s.status == "error"]

        if connected:
            modes = {s.active_mode for s in connected}
            if "lan" in modes:
                self.route_pill.setText(f"● 내부망 연결됨 ({self.settings.lan_host})")
                self.route_pill.setStyleSheet(
                    "background-color: #D1FAE5; color: #065F46; padding: 5px 12px; border-radius: 13px; font-weight: 700;"
                )
            else:
                host = connected[0].active_host or self.settings.wan_host
                self.route_pill.setText(f"● 외부망 원격 연결 ({host})")
                self.route_pill.setStyleSheet(
                    "background-color: #DBEAFE; color: #1E40AF; padding: 5px 12px; border-radius: 13px; font-weight: 700;"
                )
        elif connecting:
            self.route_pill.setText("◐ 연결 중...")
            self.route_pill.setStyleSheet(
                "background-color: #FEF3C7; color: #92400E; padding: 5px 12px; border-radius: 13px; font-weight: 700;"
            )
        elif errored:
            self.route_pill.setText("▲ 연결 확인 필요")
            self.route_pill.setStyleSheet(
                "background-color: #FEE2E2; color: #991B1B; padding: 5px 12px; border-radius: 13px; font-weight: 700;"
            )
        else:
            self.route_pill.setText("○ 연결 대기 중")
            self.route_pill.setStyleSheet(
                "background-color: #F1F5F9; color: #475569; padding: 5px 12px; border-radius: 13px; font-weight: 600;"
            )

        if hasattr(self, "tray"):
            self.tray.refresh()

    def _append_log_line(self, line: str) -> None:
        self.log_view.appendPlainText(line)

    def _show_tray_notification(self, title: str, message: str) -> None:
        if hasattr(self, "tray"):
            self.tray.notify(title, message)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _run_bg(self, fn) -> None:
        threading.Thread(target=fn, daemon=True).start()

    def _on_tab_changed(self, index: int) -> None:
        self.console_tab.set_tab_active(self.tabs.widget(index) is self.console_tab)

    def _get_first_mounted_root(self) -> str:
        for st in self.manager.get_all_states():
            if st.status == "connected" and st.drive_letter:
                return f"{st.drive_letter.rstrip(':')}:\\"
        return ""

    def _on_connect_all(self) -> None:
        if not self.settings.username:
            QMessageBox.information(
                self,
                "계정 정보 입력 필요",
                "먼저 [연결 및 계정 설정] 탭에서 LG NAS 아이디와 비밀번호를 저장해 주세요.",
            )
            self.tabs.setCurrentIndex(2)
            return
        self._run_bg(self.manager.mount_all_enabled)

    def _on_disconnect_all(self) -> None:
        self._run_bg(self.manager.unmount_all)

    def _on_reconnect_all(self) -> None:
        self._run_bg(self.manager.reconnect_all)

    def _on_refresh_dir_caches(self) -> None:
        self._run_bg(self.manager.refresh_dir_caches)

    # ------------------------------------------------------------------
    # Auto-Update Flow (GitHub Releases)
    # ------------------------------------------------------------------
    def _start_update_check(self, manual: bool = False) -> None:
        if self._update_check_worker and self._update_check_worker.isRunning():
            return
        if self._update_dl_worker and self._update_dl_worker.isRunning():
            return
        if manual:
            self.manager.log("GitHub 최신 릴리즈 업데이트를 확인하고 있습니다...")
            if hasattr(self, "lbl_settings_update_status"):
                self.lbl_settings_update_status.setText("GitHub 최신 릴리즈 확인 중...")
            if hasattr(self, "btn_settings_check_update"):
                self.btn_settings_check_update.setEnabled(False)
        self._update_check_worker = _UpdateCheckWorker(manual=manual)
        self._update_check_worker.finished.connect(self._on_update_check_done)
        self._update_check_worker.start()

    def _on_update_check_done(
        self, has_update: bool, release: ReleaseInfo | None, msg: str, manual: bool
    ) -> None:
        self.manager.log(msg)
        if hasattr(self, "btn_settings_check_update"):
            self.btn_settings_check_update.setEnabled(True)
        if hasattr(self, "lbl_settings_update_status"):
            self.lbl_settings_update_status.setText(msg)
            self.lbl_settings_update_status.setStyleSheet(
                "color: #059669; font-weight: 700;" if has_update else "color: #475569; font-weight: 600;"
            )
        if not has_update or release is None:
            clear_update_attempt()
            if manual:
                QMessageBox.information(self, "업데이트 확인", msg)
            return

        self._pending_release = release
        size_mb = release.asset_size / (1024 * 1024) if release.asset_size else 0
        size_txt = f" ({size_mb:.1f} MB)" if size_mb > 0 else ""

        # Anti-loop guard: never auto-launch the same failed upgrade twice within 10 minutes
        if not manual and has_recent_update_attempt(release.version):
            self.lbl_update_banner.setText(
                f"⚠ v{release.version} 자동 설치가 완료되지 않았습니다. "
                "잠긴 프로세스 정리(또는 재부팅) 후 오른쪽 버튼으로 수동 업데이트해 주세요."
            )
            self.update_banner.setVisible(True)
            self.manager.log(f"v{release.version} 자동 업데이트 반복 방지 가드 작동 (수동 버튼 대기)")
            return

        self.lbl_update_banner.setText(
            f"🎉 새 버전 v{release.version} 출시!{size_txt} — 다운로드 후 자동 설치 및 재실행됩니다."
        )
        self.update_banner.setVisible(True)
        self.tray.notify(
            f"LG NAS Drive v{release.version} 업데이트 감지",
            "새 릴리즈를 자동으로 다운로드하여 설치합니다."
            if self.settings.auto_install_updates
            else "앱을 열어 지금 바로 업데이트할 수 있습니다.",
        )

        if self.settings.auto_install_updates or manual:
            self._on_start_update_download()

    def _close_update_dialog(self) -> None:
        if self._update_dialog is not None:
            self._update_dialog.force_close()
            self._update_dialog = None

    def _on_start_update_download(self) -> None:
        if not self._pending_release:
            return
        if self._update_dl_worker and self._update_dl_worker.isRunning():
            return
        rel = self._pending_release
        self.btn_install_update.setEnabled(False)
        self.btn_install_update.setText("다운로드 중...")
        self.update_progress.setValue(0)
        self.update_progress.setVisible(True)
        self.manager.log(f"v{rel.version} 설치 파일 다운로드 시작: {rel.asset_name}")

        self._update_dl_worker = _UpdateDownloadWorker(rel)
        self._update_dl_worker.progress.connect(self._on_update_dl_progress)
        self._update_dl_worker.finished.connect(self._on_update_dl_finished)

        self._close_update_dialog()
        self._update_dialog = _UpdateProgressDialog(
            version=rel.version,
            on_cancel=self._update_dl_worker.cancel,
            parent=self,
        )
        self._update_dialog.show()
        self._update_dl_worker.start()

    def _on_update_dl_progress(self, done: int, total: int) -> None:
        if total > 0:
            pct = min(100, int(done * 100 / total))
            self.update_progress.setValue(pct)
            self.lbl_update_banner.setText(
                f"⬇ v{self._pending_release.version} 다운로드 중... {pct}% "
                f"({done / (1024 * 1024):.1f} / {total / (1024 * 1024):.1f} MB)"
            )
            if self._update_dialog is not None:
                self._update_dialog.set_download_progress(done, total)

    def _on_update_dl_finished(self, ok: bool, installer_path: str, err_msg: str) -> None:
        self.update_progress.setVisible(False)
        self.btn_install_update.setEnabled(True)
        self.btn_install_update.setText("⬇ 지금 업데이트 및 재실행")

        if not ok:
            self._close_update_dialog()
            self.manager.log(f"업데이트 다운로드 실패: {err_msg}")
            self.lbl_update_banner.setText(f"⚠ 업데이트 다운로드 실패: {err_msg}")
            if "취소" not in (err_msg or ""):
                QMessageBox.warning(self, "업데이트 다운로드 실패", err_msg)
            return

        self.btn_install_update.setEnabled(False)
        self.btn_install_update.setText("설치 준비 중...")
        self.manager.log("업데이트 다운로드 완료 -> 연결된 드라이브를 백그라운드에서 안전 해제 중...")
        self.lbl_update_banner.setText("⚙ 열려 있는 탐색기와 드라이브를 안전하게 정리한 뒤 업데이트를 설치합니다...")
        if self._update_dialog is not None:
            self._update_dialog.set_stage_unmounting()

        self._pre_upgrade_worker = _PreUpgradeWorker(self.manager, installer_path)
        self._pre_upgrade_worker.finished.connect(self._on_pre_upgrade_ready)
        self._pre_upgrade_worker.start()

    def _on_pre_upgrade_ready(self, installer_path: str) -> None:
        from pathlib import Path

        if self._update_dialog is not None:
            self._update_dialog.set_stage_launching()
            QApplication.processEvents()

        if self._pending_release:
            record_update_attempt(self._pending_release.version)

        launched, launch_msg = launch_silent_upgrade(
            Path(installer_path),
            wait_pid=os.getpid(),
            hwnd=int(self.winId()),
        )
        if not launched:
            self._close_update_dialog()
            self.btn_install_update.setEnabled(True)
            self.btn_install_update.setText("⬇ 지금 업데이트 및 재실행")
            self.manager.log(launch_msg)
            self.lbl_update_banner.setText(f"⚠ {launch_msg}")
            self.manager.start_watchdog()
            QMessageBox.warning(self, "업데이트 실행 중단", launch_msg)
            return

        self._close_update_dialog()
        self._quitting = True
        self.tray.hide()
        os._exit(0)

    def _on_toggle_drive(self, drive_id: str) -> None:
        st = self.manager.get_drive_state(drive_id)
        if not st:
            return
        if st.status == "connected":
            self._run_bg(lambda: self.manager.unmount_drive(drive_id))
        else:
            if not self.settings.username:
                QMessageBox.information(
                    self,
                    "계정 정보 입력 필요",
                    "먼저 [연결 및 계정 설정] 탭에서 LG NAS 아이디와 비밀번호를 저장해 주세요.",
                )
                self.tabs.setCurrentIndex(2)
                return
            self._run_bg(lambda: self.manager.mount_drive(drive_id))

    @staticmethod
    def _on_open_drive(letter: str) -> None:
        try:
            os.startfile(f"{letter}:\\")
        except Exception:
            pass

    def _on_add_drive(self) -> None:
        used_letters = {d.normalized_letter() for d in self.settings.drives}
        dlg = DriveMappingDialog(
            settings=self.settings,
            existing=None,
            used_by_other_mappings=used_letters,
            parent=self,
        )
        if dlg.exec() == DriveMappingDialog.DialogCode.Accepted:
            mapping = dlg.build_mapping()
            self.settings.drives.append(mapping)
            save_settings(self.settings)
            self.manager.update_settings(self.settings)

    def _on_edit_drive(self, drive_id: str) -> None:
        target = next((d for d in self.settings.drives if d.id == drive_id), None)
        if not target:
            return
        used_other = {d.normalized_letter() for d in self.settings.drives if d.id != drive_id}
        dlg = DriveMappingDialog(
            settings=self.settings,
            existing=target,
            used_by_other_mappings=used_other,
            parent=self,
        )
        if dlg.exec() == DriveMappingDialog.DialogCode.Accepted:
            updated = dlg.build_mapping()
            for idx, d in enumerate(self.settings.drives):
                if d.id == drive_id:
                    self.settings.drives[idx] = updated
                    break
            save_settings(self.settings)
            self.manager.update_settings(self.settings)

    def _on_delete_drive(self, drive_id: str) -> None:
        if len(self.settings.drives) <= 1:
            QMessageBox.warning(self, "삭제 불가", "최소 1개 이상의 드라이브 항목은 유지되어야 합니다.")
            return
        reply = QMessageBox.question(
            self,
            "드라이브 삭제",
            "선택한 드라이브 매핑을 목록에서 삭제하시겠습니까?\n(NAS에 저장된 실제 파일은 삭제되지 않습니다.)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.settings.drives = [d for d in self.settings.drives if d.id != drive_id]
            save_settings(self.settings)
            self.manager.update_settings(self.settings)

    def _on_save_settings(self) -> None:
        self._collect_settings_from_form()
        save_settings(self.settings)
        ok_auto, msg_auto = set_autostart(self.settings.start_with_windows, minimized=True)
        self.manager.update_settings(self.settings)
        self.console_tab.update_settings(self.settings)
        self.manager.log(f"설정을 저장했습니다. ({msg_auto})")
        if not ok_auto:
            QMessageBox.warning(self, "시작프로그램 경고", msg_auto)
        else:
            QMessageBox.information(
                self,
                "저장 완료",
                "LG NAS 설정이 안전하게 저장되었습니다.\n[드라이브 관리] 탭에서 바로 연결해 보세요!",
            )

    def _on_test_login(self) -> None:
        # Build temporary settings snapshot from current form inputs
        snapshot = NasSettings.from_dict(self.settings.to_dict())
        snapshot.lan_host = self.in_lan_host.text().strip() or "192.168.0.100"
        snapshot.wan_host = self.in_wan_host.text().strip()
        snapshot.ftp_port = self.in_ftp_port.value()
        snapshot.username = self.in_username.text().strip()
        snapshot.set_password(self.in_password.text())
        snapshot.prefer_mode = str(self.in_prefer_mode.currentData() or "auto")

        self.btn_test_login.setEnabled(False)
        self.lbl_test_result.setText("LG NAS 연결 및 로그인 확인 중...")
        self.lbl_test_result.setStyleSheet("color: #64748B;")

        self._login_worker = _LoginTestWorker(snapshot)
        self._login_worker.finished.connect(self._on_test_login_done)
        self._login_worker.start()

    def _on_test_login_done(self, ok: bool, msg: str) -> None:
        self.btn_test_login.setEnabled(True)
        self.lbl_test_result.setText(msg)
        self.lbl_test_result.setStyleSheet(
            "color: #059669; font-weight: 600;" if ok else "color: #DC2626; font-weight: 600;"
        )

    def _on_run_diagnostics(self) -> None:
        self.btn_run_diag.setEnabled(False)
        self.lbl_diag_progress.setText("진단 시작 중...")
        self._diag_worker = _DiagnosticWorker(self.settings)
        self._diag_worker.progress.connect(self.lbl_diag_progress.setText)
        self._diag_worker.finished.connect(self._on_diagnostics_done)
        self._diag_worker.start()

    def _on_diagnostics_done(self, items: list[DiagnosticItem]) -> None:
        self.btn_run_diag.setEnabled(True)
        self.lbl_diag_progress.setText(f"총 {len(items)}개 항목 점검 완료")
        self.diag_table.setRowCount(len(items))

        badge_text = {
            "ok": "✔ 정상",
            "warn": "⚠ 주의",
            "error": "✖ 오류",
            "info": "ℹ 참고",
        }
        badge_color = {
            "ok": QColor("#059669"),
            "warn": QColor("#D97706"),
            "error": QColor("#DC2626"),
            "info": QColor("#475569"),
        }

        for row, item in enumerate(items):
            self.diag_table.setItem(row, 0, QTableWidgetItem(item.category))
            self.diag_table.setItem(row, 1, QTableWidgetItem(item.name))
            st_item = QTableWidgetItem(badge_text.get(item.status, item.status))
            st_item.setForeground(badge_color.get(item.status, QColor("#0F172A")))
            self.diag_table.setItem(row, 2, st_item)
            self.diag_table.setItem(row, 3, QTableWidgetItem(item.detail))

    def _on_open_admin_web(self) -> None:
        if hasattr(self, "console_tab"):
            self.console_tab.pause_live_for_web()
        url = get_admin_web_url(self.settings)
        self.manager.log(f"LG NAS 관리자 웹 열기 (콘솔 세션 양보): {url}")
        webbrowser.open(url)

    def _on_send_wol(self) -> None:
        ok, msg = send_wol(self.settings.mac_address, self.settings.lan_host)
        self.manager.log(msg)
        if ok:
            QMessageBox.information(self, "WOL 전송 완료", msg)
        else:
            QMessageBox.warning(self, "WOL 전송 실패", msg)

    def _on_clear_cache(self) -> None:
        ok, msg = self.manager.clear_vfs_cache()
        if ok:
            QMessageBox.information(self, "캐시 정리 완료", msg)
        else:
            QMessageBox.warning(self, "캐시 정리 불가", msg)

    def _on_install_winfsp(self) -> None:
        msi = find_winfsp_installer()
        if msi and msi.is_file():
            try:
                subprocess.Popen(["msiexec", "/i", str(msi)])
                QMessageBox.information(
                    self,
                    "WinFsp 설치 시작",
                    "WinFsp 설치 마법사를 실행했습니다.\n설치가 끝나면 바로 드라이브를 연결할 수 있습니다.",
                )
            except Exception as exc:
                QMessageBox.warning(self, "설치 실행 실패", str(exc))
        else:
            webbrowser.open("https://winfsp.dev/rel/")
            QMessageBox.information(
                self,
                "WinFsp 다운로드 안내",
                "WinFsp 공식 다운로드 페이지를 열었습니다. 설치 후 앱에서 바로 연결해 주세요.",
            )

    def _on_enable_smb1(self) -> None:
        reply = QMessageBox.question(
            self,
            "구형 SMB 1.0 활성화 안내",
            "기본 FTP 가상 드라이브 모드에서는 SMB 1.0을 켜지 않아도 완벽하게 동작합니다.\n\n"
            "그래도 윈도우 탐색기에서 \\\\<NAS_IP> 직접 접속(SMB 모드)을 사용하시려면 "
            "관리자 권한으로 Windows SMB 1.0 클라이언트 기능을 활성화해야 합니다.\n\n"
            "지금 관리자 권한 PowerShell로 활성화를 진행할까요?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        cmd = (
            '-NoExit -Command "Enable-WindowsOptionalFeature -Online '
            '-FeatureName SMB1Protocol-Client -NoRestart; '
            'Write-Host \'완료되었습니다. 적용을 위해 PC를 재부팅해 주세요.\' -ForegroundColor Green"'
        )
        ctypes.windll.shell32.ShellExecuteW(None, "runas", "powershell.exe", cmd, None, 1)

    # ------------------------------------------------------------------
    # Window / Tray Lifecycle
    # ------------------------------------------------------------------
    def bring_to_front(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def hideEvent(self, event) -> None:  # type: ignore[override]
        if hasattr(self, "console_tab"):
            self.console_tab.set_tab_active(False)
        super().hideEvent(event)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if hasattr(self, "console_tab") and hasattr(self, "tabs"):
            self.console_tab.set_tab_active(self.tabs.currentWidget() is self.console_tab)

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._quitting and self.settings.minimize_to_tray:
            event.ignore()
            self.hide()
            self.tray.notify(
                APP_DISPLAY_NAME,
                "백그라운드 트레이에서 실행 중입니다. 드라이브 연결은 그대로 유지됩니다.",
            )
            return
        self.manager.shutdown()
        self.tray.hide()
        event.accept()

    def quit_application(self) -> None:
        self._quitting = True
        self.manager.log("앱 종료 요청: 연결된 드라이브를 안전하게 해제합니다...")
        self.manager.shutdown()
        self.tray.hide()
        QApplication.quit()

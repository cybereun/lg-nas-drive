"""Integrated LG NAS Management Console Tab (Live Telemetry, Volumes, ODD, Services, Power)."""

from __future__ import annotations

import os
from pathlib import Path
import webbrowser

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..config import NasSettings
from ..nas_admin import (
    LgNasAdminClient,
    OddStatus,
    ResourceSample,
    ServicesSnapshot,
    SharedFolderInfo,
    SystemInfo,
    VolumeInfo,
    connect_windows_iscsi_odd,
    open_windows_iscsi_ui,
)
from .charts import RealTimeAreaChart, VolumeUsageBar
from .dvd_dialog import DvdBurnerDialog


class _FullSnapshotWorker(QThread):
    finished = Signal(bool, dict, str)

    def __init__(self, client: LgNasAdminClient, refresh_odd: bool = False) -> None:
        super().__init__()
        self.client = client
        self.refresh_odd = refresh_odd

    def run(self) -> None:
        ok, msg = self.client.ensure_login()
        if not ok:
            self.finished.emit(False, {}, msg)
            return

        payload: dict = {}
        ok_sys, sys_info, _ = self.client.get_system_info()
        if ok_sys:
            payload["sys"] = sys_info

        ok_res, res_sample, _ = self.client.get_resource_sample(auto_relogin=True)
        if ok_res:
            payload["res"] = res_sample

        ok_vol, vols, _ = self.client.get_volumes()
        if ok_vol:
            payload["vols"] = vols

        ok_svc, svcs, _ = self.client.get_services()
        if ok_svc:
            payload["svcs"] = svcs

        ok_odd, odd, _ = self.client.get_odd_status(refresh=self.refresh_odd)
        payload["odd"] = odd

        ok_fld, folders, _ = self.client.get_shared_folders()
        if ok_fld:
            payload["folders"] = folders

        self.finished.emit(True, payload, "실시간 데이터 갱신 완료")


class _ResourcePollWorker(QThread):
    finished = Signal(bool, object, str)

    def __init__(self, client: LgNasAdminClient) -> None:
        super().__init__()
        self.client = client

    def run(self) -> None:
        ok, sample, msg = self.client.get_resource_sample(auto_relogin=False)
        self.finished.emit(ok, sample, msg)


class _ActionWorker(QThread):
    finished = Signal(bool, str, bool)  # ok, msg, need_reload

    def __init__(self, fn, need_reload: bool = True) -> None:
        super().__init__()
        self._fn = fn
        self._need_reload = need_reload

    def run(self) -> None:
        ok, msg = self._fn()
        self.finished.emit(ok, msg, self._need_reload)


class NasConsoleTab(QWidget):
    """Full LG NAS NC5 control & real-time telemetry console inside LG NAS Drive."""

    def __init__(
        self,
        settings: NasSettings,
        on_log,
        on_send_wol,
        is_drive_connected_fn,
        get_mounted_root_fn=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self._on_log = on_log
        self._on_send_wol = on_send_wol
        self._is_drive_connected = is_drive_connected_fn
        self._get_mounted_root = get_mounted_root_fn

        self.client = LgNasAdminClient(settings)
        self._services = ServicesSnapshot()
        self._odd = OddStatus()
        self._snapshot_worker: _FullSnapshotWorker | None = None
        self._poll_worker: _ResourcePollWorker | None = None
        self._action_worker: _ActionWorker | None = None
        self._is_tab_active = False
        self._has_loaded_once = False

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(2500)
        self._poll_timer.timeout.connect(self._poll_resources)

        self._build_ui()

    def update_settings(self, settings: NasSettings) -> None:
        self.settings = settings
        self.client.update_settings(settings)

    def set_tab_active(self, active: bool) -> None:
        self._is_tab_active = active
        if active:
            if not self._has_loaded_once and self.settings.username:
                self.refresh_all()
            if self.btn_live_toggle.isChecked():
                self._poll_timer.start()
        else:
            self._poll_timer.stop()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(22, 18, 22, 22)
        layout.setSpacing(14)

        # Top Control Bar
        top_bar = QHBoxLayout()
        title = QLabel("LG NAS 통합 관리 콘솔 · 실시간 모니터링")
        title.setObjectName("SectionTitle")
        top_bar.addWidget(title)

        self.lbl_conn_badge = QLabel("● 연결 대기")
        self.lbl_conn_badge.setStyleSheet(
            "background-color: #F1F5F9; color: #475569; padding: 3px 10px; "
            "border-radius: 10px; font-size: 11px; font-weight: 700;"
        )
        top_bar.addWidget(self.lbl_conn_badge)
        top_bar.addStretch()

        self.btn_live_toggle = QPushButton("📈 실시간 그래프 ON")
        self.btn_live_toggle.setCheckable(True)
        self.btn_live_toggle.setChecked(True)
        self.btn_live_toggle.toggled.connect(self._on_live_toggled)
        top_bar.addWidget(self.btn_live_toggle)

        self.btn_refresh = QPushButton("🔄 전체 새로고침")
        self.btn_refresh.setObjectName("PrimaryBtn")
        self.btn_refresh.clicked.connect(lambda: self.refresh_all(refresh_odd=False))
        top_bar.addWidget(self.btn_refresh)
        layout.addLayout(top_bar)

        # Row 1: Hardware / System Summary Strip
        sys_card = QFrame()
        sys_card.setObjectName("Card")
        sys_grid = QGridLayout(sys_card)
        sys_grid.setContentsMargins(16, 12, 16, 12)
        sys_grid.setSpacing(10)

        self.sys_labels: dict[str, QLabel] = {}
        fields = [
            ("host", "호스트명", "-"),
            ("fw", "펌웨어 버전", "-"),
            ("fan", "쿨링 팬 상태", "-"),
            ("ddns", "DDNS / 타임존", "-"),
            ("time", "NAS 시스템 시각", "-"),
        ]
        for idx, (key, cap, init_val) in enumerate(fields):
            box = QVBoxLayout()
            box.setSpacing(2)
            c_lbl = QLabel(cap)
            c_lbl.setStyleSheet("font-size: 11px; color: #64748B; font-weight: 600;")
            v_lbl = QLabel(init_val)
            v_lbl.setStyleSheet("font-size: 13px; color: #0F172A; font-weight: 700;")
            box.addWidget(c_lbl)
            box.addWidget(v_lbl)
            sys_grid.addLayout(box, 0, idx)
            self.sys_labels[key] = v_lbl
        layout.addWidget(sys_card)

        # Row 2: 3 Real-Time Telemetry Area Charts
        charts_row = QHBoxLayout()
        charts_row.setSpacing(12)
        self.chart_cpu = RealTimeAreaChart("CPU 사용률", "%", "#A50034", fixed_max=100.0)
        self.chart_mem = RealTimeAreaChart("메모리 사용률", "%", "#7C3AED", fixed_max=100.0)
        self.chart_net = RealTimeAreaChart("LAN 네트워크 속도", "KB/s", "#059669", fixed_max=None)
        charts_row.addWidget(self.chart_cpu, 1)
        charts_row.addWidget(self.chart_mem, 1)
        charts_row.addWidget(self.chart_net, 1)
        layout.addLayout(charts_row)

        # Row 3: Storage Volumes Card
        vol_card = QFrame()
        vol_card.setObjectName("Card")
        vol_v = QVBoxLayout(vol_card)
        vol_v.setContentsMargins(16, 14, 16, 14)
        vol_v.setSpacing(8)
        vol_title = QLabel("💾 디스크 볼륨 실시간 용량 (2-Bay HDD)")
        vol_title.setObjectName("SectionTitle")
        vol_v.addWidget(vol_title)
        self.vol_container = QVBoxLayout()
        self.vol_container.setSpacing(8)
        vol_v.addLayout(self.vol_container)
        self.lbl_vol_empty = QLabel("상단의 [전체 새로고침]을 눌러 볼륨 용량을 불러오세요.")
        self.lbl_vol_empty.setObjectName("MutedText")
        self.vol_container.addWidget(self.lbl_vol_empty)
        layout.addWidget(vol_card)

        # Row 4: Optical Drive (CD / DVD / BD ODD) Panel
        odd_card = QFrame()
        odd_card.setObjectName("Card")
        odd_v = QVBoxLayout(odd_card)
        odd_v.setContentsMargins(16, 14, 16, 14)
        odd_v.setSpacing(10)

        odd_head = QHBoxLayout()
        odd_t = QLabel("💿 내장 DVD 드라이브 (ODD) 제어")
        odd_t.setObjectName("SectionTitle")
        odd_head.addWidget(odd_t)
        odd_head.addStretch()
        self.lbl_iscsi_pill = QLabel("ODD 상태 확인 중")
        self.lbl_iscsi_pill.setStyleSheet(
            "background-color: #F1F5F9; color: #475569; padding: 3px 10px; "
            "border-radius: 10px; font-size: 11px; font-weight: 700;"
        )
        odd_head.addWidget(self.lbl_iscsi_pill)
        odd_v.addLayout(odd_head)

        self.lbl_odd_status = QLabel("디스크 상태: 확인 대기 중")
        self.lbl_odd_status.setStyleSheet("font-size: 13px; font-weight: 600; color: #0F172A;")
        odd_v.addWidget(self.lbl_odd_status)

        self.lbl_odd_detail = QLabel(
            "팁: 구식 LG 웹 화면을 열지 않고도 [모던 DVD 굽기 · 관리 도구]에서 NAS 파일·ISO를 바로 굽고 "
            "실시간 진행률과 디스크 상태를 확인할 수 있습니다."
        )
        self.lbl_odd_detail.setObjectName("MutedText")
        self.lbl_odd_detail.setWordWrap(True)
        odd_v.addWidget(self.lbl_odd_detail)

        odd_btns = QHBoxLayout()
        odd_btns.setSpacing(8)
        self.btn_dvd_studio = QPushButton("💿 모던 DVD 굽기 · 관리 도구")
        self.btn_dvd_studio.setObjectName("PrimaryBtn")
        self.btn_dvd_studio.clicked.connect(self._on_open_dvd_studio)
        odd_btns.addWidget(self.btn_dvd_studio)

        self.btn_odd_refresh = QPushButton("🔄 디스크 다시 읽기")
        self.btn_odd_refresh.clicked.connect(lambda: self.refresh_all(refresh_odd=True))
        odd_btns.addWidget(self.btn_odd_refresh)

        self.btn_iscsi_toggle = QPushButton("📡 iSCSI ODD 공유 켜기")
        self.btn_iscsi_toggle.clicked.connect(self._on_toggle_iscsi)
        odd_btns.addWidget(self.btn_iscsi_toggle)

        self.btn_win_iscsi = QPushButton("💿 내 PC DVD로 연결")
        self.btn_win_iscsi.setObjectName("SuccessBtn")
        self.btn_win_iscsi.clicked.connect(self._on_connect_win_iscsi)
        odd_btns.addWidget(self.btn_win_iscsi)

        self.btn_iscsi_ui = QPushButton("⚙ Windows iSCSI 창")
        self.btn_iscsi_ui.clicked.connect(open_windows_iscsi_ui)
        odd_btns.addWidget(self.btn_iscsi_ui)

        self.btn_cd_backup_folder = QPushButton("📂 DVD 백업·이미지 폴더")
        self.btn_cd_backup_folder.setObjectName("SuccessBtn")
        self.btn_cd_backup_folder.clicked.connect(self._on_open_cd_backup_folder)
        odd_btns.addWidget(self.btn_cd_backup_folder)

        self.btn_odd_web = QPushButton("🌐 구형 웹 열기")
        self.btn_odd_web.clicked.connect(self._on_open_odd_web)
        odd_btns.addWidget(self.btn_odd_web)
        odd_v.addLayout(odd_btns)
        layout.addWidget(odd_card)

        # Row 5: Network Services Control Grid
        svc_card = QFrame()
        svc_card.setObjectName("Card")
        svc_v = QVBoxLayout(svc_card)
        svc_v.setContentsMargins(16, 14, 16, 14)
        svc_v.setSpacing(10)

        svc_head = QHBoxLayout()
        svc_t = QLabel("🌐 네트워크 서비스 제어 (LG 기본 설정 대체)")
        svc_t.setObjectName("SectionTitle")
        svc_head.addWidget(svc_t)
        svc_head.addStretch()
        self.lbl_samba_info = QLabel("SAMBA 워크그룹: -")
        self.lbl_samba_info.setObjectName("MutedText")
        svc_head.addWidget(self.lbl_samba_info)
        svc_v.addLayout(svc_head)

        svc_grid = QGridLayout()
        svc_grid.setSpacing(10)
        self.svc_buttons: dict[str, tuple[QLabel, QPushButton]] = {}
        svc_defs = [
            ("ftp", "FTP 파일 서버", "포트 21 · 가상 드라이브 핵심"),
            ("web", "웹 서버 (Apache)", "포트 80 · Lebi SPACE 호스팅"),
            ("mysql", "MySQL DB 서버", "구형 DB · 미사용 시 OFF 권장"),
            ("afp", "MAC 공유 (AFP)", "macOS TimeMachine/파일 공유"),
            ("nfs", "Linux 공유 (NFS)", "리눅스 네트워크 마운트"),
            ("dlna", "DLNA 미디어 서버", "스마트TV 동영상·사진 스트리밍"),
            ("torrent", "내장 Torrent", "NAS 자체 토렌트 다운로드"),
        ]
        for idx, (key, name, sub) in enumerate(svc_defs):
            cell = QFrame()
            cell.setStyleSheet(
                "QFrame { background-color: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 10px; }"
            )
            cl = QHBoxLayout(cell)
            cl.setContentsMargins(12, 10, 12, 10)
            info = QVBoxLayout()
            info.setSpacing(2)
            nl = QLabel(name)
            nl.setStyleSheet("font-size: 13px; font-weight: 700; color: #0F172A; border: none;")
            sl = QLabel(sub)
            sl.setStyleSheet("font-size: 11px; color: #64748B; border: none;")
            info.addWidget(nl)
            info.addWidget(sl)
            cl.addLayout(info, 1)

            st_lbl = QLabel("-")
            st_lbl.setStyleSheet("font-size: 11px; font-weight: 700; color: #64748B; border: none;")
            cl.addWidget(st_lbl)

            btn = QPushButton("전환")
            btn.setFixedWidth(66)
            btn.clicked.connect(lambda _=False, k=key: self._on_toggle_service(k))
            cl.addWidget(btn)
            svc_grid.addWidget(cell, idx // 2, idx % 2)
            self.svc_buttons[key] = (st_lbl, btn)
        svc_v.addLayout(svc_grid)
        layout.addWidget(svc_card)

        # Row 6: Shared Folders Table + Power Control
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(12)

        # Shared folders
        fld_card = QFrame()
        fld_card.setObjectName("Card")
        fld_v = QVBoxLayout(fld_card)
        fld_v.setContentsMargins(16, 14, 16, 14)
        fld_v.setSpacing(8)
        fld_t = QLabel("📂 NAS 공유 폴더 목록")
        fld_t.setObjectName("SectionTitle")
        fld_v.addWidget(fld_t)

        self.folder_table = QTableWidget(0, 3)
        self.folder_table.setHorizontalHeaderLabels(["공유 폴더명", "설명", "구분"])
        self.folder_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.folder_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.folder_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.folder_table.verticalHeader().setVisible(False)
        self.folder_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.folder_table.setMinimumHeight(180)
        fld_v.addWidget(self.folder_table)
        bottom_row.addWidget(fld_card, 3)

        # Power management
        pwr_card = QFrame()
        pwr_card.setObjectName("Card")
        pwr_v = QVBoxLayout(pwr_card)
        pwr_v.setContentsMargins(16, 14, 16, 14)
        pwr_v.setSpacing(10)
        pwr_t = QLabel("⚡ NAS 전원 제어")
        pwr_t.setObjectName("SectionTitle")
        pwr_v.addWidget(pwr_t)

        pwr_note = QLabel("재부팅·종료 시 모든 드라이브 연결이 잠시 끊어집니다. 실행 전 확인창이 표시됩니다.")
        pwr_note.setObjectName("MutedText")
        pwr_note.setWordWrap(True)
        pwr_v.addWidget(pwr_note)

        btn_wol = QPushButton("⚡ WOL 원격 전원 켜기")
        btn_wol.clicked.connect(self._on_send_wol)
        pwr_v.addWidget(btn_wol)

        btn_reboot = QPushButton("↻ LG NAS 안전 재부팅")
        btn_reboot.clicked.connect(lambda: self._on_power_action("Restart"))
        pwr_v.addWidget(btn_reboot)

        btn_shutdown = QPushButton("⏻ LG NAS 안전 종료")
        btn_shutdown.setObjectName("DangerBtn")
        btn_shutdown.clicked.connect(lambda: self._on_power_action("Shutdown"))
        pwr_v.addWidget(btn_shutdown)
        pwr_v.addStretch()
        bottom_row.addWidget(pwr_card, 1)

        layout.addLayout(bottom_row)
        scroll.setWidget(content)
        outer.addWidget(scroll)

    # ------------------------------------------------------------------
    # Data Refresh & Polling
    # ------------------------------------------------------------------
    def _on_live_toggled(self, checked: bool) -> None:
        self.btn_live_toggle.setText("📈 실시간 그래프 ON" if checked else "⏸ 실시간 그래프 일시정지")
        if checked and self._is_tab_active:
            if not self.client.is_logged_in and self.settings.username:
                self.refresh_all()
            self._poll_timer.start()
        else:
            self._poll_timer.stop()

    def pause_live_for_web(self, reason: str | None = None) -> None:
        """Yield LG NAS single-admin session so the user's web browser is never logged out."""
        self._poll_timer.stop()
        self.client.yield_session()
        if self.btn_live_toggle.isChecked():
            self.btn_live_toggle.blockSignals(True)
            self.btn_live_toggle.setChecked(False)
            self.btn_live_toggle.setText("⏸ 실시간 그래프 일시정지")
            self.btn_live_toggle.blockSignals(False)
        badge_txt = reason or "⏸ 관리자 웹 사용 중 · 세션 양보 (복귀 시 [전체 새로고침] 클릭)"
        self.lbl_conn_badge.setText(badge_txt)
        self.lbl_conn_badge.setStyleSheet(
            "background-color: #FEF3C7; color: #92400E; padding: 3px 10px; "
            "border-radius: 10px; font-size: 11px; font-weight: 700;"
        )

    def _on_open_odd_web(self) -> None:
        self.pause_live_for_web("⏸ DVD/BD 기록 웹 사용 중 · 세션 양보 (복귀 시 [전체 새로고침] 클릭)")
        webbrowser.open(f"{self.client.get_base_url()}/record/data_record.html")

    def refresh_all(self, refresh_odd: bool = False) -> None:
        if self._snapshot_worker and self._snapshot_worker.isRunning():
            return
        self.btn_refresh.setEnabled(False)
        self.btn_odd_refresh.setEnabled(False)
        self.lbl_conn_badge.setText("◐ NAS 정보 불러오는 중...")
        self.lbl_conn_badge.setStyleSheet(
            "background-color: #FEF3C7; color: #92400E; padding: 3px 10px; "
            "border-radius: 10px; font-size: 11px; font-weight: 700;"
        )

        self._snapshot_worker = _FullSnapshotWorker(self.client, refresh_odd=refresh_odd)
        self._snapshot_worker.finished.connect(self._on_snapshot_done)
        self._snapshot_worker.start()

    def _on_snapshot_done(self, ok: bool, payload: dict, msg: str) -> None:
        self.btn_refresh.setEnabled(True)
        self.btn_odd_refresh.setEnabled(True)
        if not ok:
            self.lbl_conn_badge.setText("✖ 관리자 API 연결 실패")
            self.lbl_conn_badge.setStyleSheet(
                "background-color: #FEE2E2; color: #991B1B; padding: 3px 10px; "
                "border-radius: 10px; font-size: 11px; font-weight: 700;"
            )
            self._on_log(f"[NAS 콘솔] {msg}")
            return

        self._has_loaded_once = True
        self.lbl_conn_badge.setText(f"● 관리자 API 연결됨 ({self.client.get_base_url()})")
        self.lbl_conn_badge.setStyleSheet(
            "background-color: #D1FAE5; color: #065F46; padding: 3px 10px; "
            "border-radius: 10px; font-size: 11px; font-weight: 700;"
        )

        sys_info: SystemInfo | None = payload.get("sys")
        if sys_info:
            self.sys_labels["host"].setText(sys_info.host_name)
            self.sys_labels["fw"].setText(f"FW {sys_info.firmware_ver}")
            self.sys_labels["fan"].setText(f"{sys_info.fan_mode} · {sys_info.fan_rpm} RPM")
            self.sys_labels["ddns"].setText(f"DDNS {sys_info.ddns} · {sys_info.time_zone}")
            self.sys_labels["time"].setText(sys_info.nas_time_str or "-")

        res: ResourceSample | None = payload.get("res")
        if res:
            self._apply_resource_sample(res)

        vols: list[VolumeInfo] | None = payload.get("vols")
        if vols is not None:
            while self.vol_container.count():
                item = self.vol_container.takeAt(0)
                w = item.widget()
                if w:
                    w.deleteLater()
            for v in vols:
                self.vol_container.addWidget(VolumeUsageBar(v.name, v.used_gb, v.total_gb, v.used_pct))

        svcs: ServicesSnapshot | None = payload.get("svcs")
        if svcs:
            self._services = svcs
            self._render_services(svcs)

        odd: OddStatus | None = payload.get("odd")
        if odd:
            self._odd = odd
            self._render_odd(odd)

        folders: list[SharedFolderInfo] | None = payload.get("folders")
        if folders is not None:
            self.folder_table.setRowCount(len(folders))
            for row, fld in enumerate(folders):
                self.folder_table.setItem(row, 0, QTableWidgetItem(f"/{fld.folder_id}"))
                self.folder_table.setItem(row, 1, QTableWidgetItem(fld.description))
                self.folder_table.setItem(
                    row, 2, QTableWidgetItem("사용자 폴더" if fld.deletable else "시스템 기본")
                )

    def _poll_resources(self) -> None:
        if not self._is_tab_active or not self._has_loaded_once or not self.client.is_logged_in:
            return
        if self._poll_worker and self._poll_worker.isRunning():
            return
        self._poll_worker = _ResourcePollWorker(self.client)
        self._poll_worker.finished.connect(self._on_poll_done)
        self._poll_worker.start()

    def _on_poll_done(self, ok: bool, sample: ResourceSample | None, msg: str) -> None:
        if ok and sample is not None:
            self._apply_resource_sample(sample)
        elif not ok and msg == "SESSION_YIELDED":
            self.pause_live_for_web(
                "⏸ 브라우저 관리자 웹 접속 감지 · 세션 양보됨 (복귀 시 [전체 새로고침])"
            )
            self._on_log(
                "[NAS 콘솔] 브라우저에서 LG NAS 관리자 웹 로그인이 감지되어 실시간 폴링을 일시정지했습니다. "
                "(LG NAS 단일 세션 충돌 방지)"
            )

    def _apply_resource_sample(self, sample: ResourceSample) -> None:
        self.chart_cpu.push_value(sample.cpu_pct)
        self.chart_mem.push_value(sample.mem_pct)
        net_kbps = sample.lan1_kbps + sample.lan2_kbps
        self.chart_net.push_value(net_kbps, f"LAN1: {sample.lan1_kbps:.0f} KB/s")

    def _render_odd(self, odd: OddStatus) -> None:
        cap = f" · 전체 {odd.capacity_str}" if odd.capacity_str else ""
        free = f" (여유 {odd.free_str})" if odd.free_str else ""
        if odd.disc_name:
            self.lbl_odd_status.setText(f"디스크: {odd.disc_name}{cap}{free} — {odd.status_korean}")
        else:
            self.lbl_odd_status.setText(f"디스크 상태: {odd.status_korean}{cap}{free}")

        self.btn_iscsi_toggle.setVisible(odd.iscsi_supported)
        self.btn_win_iscsi.setVisible(odd.iscsi_supported)
        self.btn_iscsi_ui.setVisible(odd.iscsi_supported)
        self.btn_cd_backup_folder.setVisible(True)

        if not odd.iscsi_supported:
            self.lbl_iscsi_pill.setText("내장 DVD 굽기·관리 지원 (NC5)")
            self.lbl_iscsi_pill.setStyleSheet(
                "background-color: #D1FAE5; color: #065F46; padding: 3px 10px; "
                "border-radius: 10px; font-size: 11px; font-weight: 700;"
            )
            self.lbl_odd_detail.setText(
                "구식 2011년 LG 웹 화면을 열지 않고도 [모던 DVD 굽기 · 관리 도구]에서 NAS 파일 선택 → 데이터 DVD / ISO 이미지 굽기, "
                "RW 디스크 초기화, 실시간 굽기 진행률 확인까지 앱 안에서 바로 처리할 수 있습니다."
            )
            return

        self.lbl_odd_detail.setText(
            "팁: [iSCSI ODD 켜기] 후 [내 PC 시디롬으로 연결]을 누르면 터미널 창 없이 백그라운드에서 "
            "Windows 시디롬으로 자동 연결됩니다."
        )
        if odd.iscsi_enabled:
            self.lbl_iscsi_pill.setText("iSCSI ODD: ON (공유 중)")
            self.lbl_iscsi_pill.setStyleSheet(
                "background-color: #D1FAE5; color: #065F46; padding: 3px 10px; "
                "border-radius: 10px; font-size: 11px; font-weight: 700;"
            )
            self.btn_iscsi_toggle.setText("📡 iSCSI ODD 공유 끄기")
        else:
            self.lbl_iscsi_pill.setText("iSCSI ODD: OFF")
            self.lbl_iscsi_pill.setStyleSheet(
                "background-color: #F1F5F9; color: #475569; padding: 3px 10px; "
                "border-radius: 10px; font-size: 11px; font-weight: 700;"
            )
            self.btn_iscsi_toggle.setText("📡 iSCSI ODD 공유 켜기")

    def _render_services(self, svcs: ServicesSnapshot) -> None:
        wg = (svcs.cifs or {}).get("workgroupName") or "-"
        self.lbl_samba_info.setText(f"SAMBA 워크그룹: {wg} (구형 SMB 1.0)")

        states = {
            "ftp": str((svcs.ftp or {}).get("status", "OFF")).upper() == "ON",
            "web": str((svcs.web or {}).get("statusWebServer", "OFF")).upper() == "ON",
            "mysql": str((svcs.web or {}).get("statusMysql", "OFF")).upper() == "ON",
            "afp": str((svcs.afp or {}).get("status", "OFF")).upper() == "ON",
            "nfs": str((svcs.nfs or {}).get("status", "OFF")).upper() == "ON",
            "dlna": str((svcs.dlna or {}).get("status", "OFF")).upper() == "ON",
            "torrent": str((svcs.torrent or {}).get("status", "OFF")).upper() == "ON",
        }
        for key, is_on in states.items():
            if key not in self.svc_buttons:
                continue
            lbl, btn = self.svc_buttons[key]
            lbl.setText("● ON" if is_on else "○ OFF")
            lbl.setStyleSheet(
                "font-size: 11px; font-weight: 800; color: #059669; border: none;"
                if is_on
                else "font-size: 11px; font-weight: 700; color: #94A3B8; border: none;"
            )
            btn.setText("끄기" if is_on else "켜기")
            btn.setProperty("current_on", is_on)

    # ------------------------------------------------------------------
    # Control Actions
    # ------------------------------------------------------------------
    def _run_action(self, fn, need_reload: bool = True) -> None:
        if self._action_worker and self._action_worker.isRunning():
            return
        self._action_worker = _ActionWorker(fn, need_reload=need_reload)
        self._action_worker.finished.connect(self._on_action_done)
        self._action_worker.start()

    def _on_action_done(self, ok: bool, msg: str, need_reload: bool) -> None:
        self._on_log(f"[NAS 콘솔] {msg}")
        if not ok:
            QMessageBox.warning(self, "NAS 제어 오류", msg)
        else:
            QMessageBox.information(self, "NAS 제어 완료", msg)
        if need_reload:
            self.refresh_all()

    def _on_toggle_service(self, key: str) -> None:
        _, btn = self.svc_buttons[key]
        cur_on = bool(btn.property("current_on"))
        target = not cur_on
        if key == "ftp" and not target and self._is_drive_connected():
            reply = QMessageBox.warning(
                self,
                "FTP 중지 경고",
                "현재 가상 드라이브가 FTP로 연결되어 있습니다.\nFTP를 끄면 연결된 탐색기 드라이브가 끊어집니다. 계속할까요?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        self._run_action(lambda: self.client.toggle_service(key, target, self._services))

    def _on_toggle_iscsi(self) -> None:
        target = not self._odd.iscsi_enabled
        self._run_action(lambda: self.client.set_iscsi_odd(target))

    def _on_connect_win_iscsi(self) -> None:
        if not self._odd.iscsi_supported:
            QMessageBox.information(
                self,
                "iSCSI ODD 미지원 모델",
                "현재 LG NAS 모델(NC5 / N2R5DD2) 펌웨어는 iSCSI ODD 기능을 지원하지 않습니다.\n"
                "(TCP 3260 포트 및 디스크 관리 iSCSI 메뉴 미제공)\n\n"
                "대신 [DVD/BD 기록·굽기 웹 열기] 또는 [CD 백업·이미지 폴더]를 사용해 주세요.",
            )
            return

        if not self._odd.iscsi_enabled:
            reply = QMessageBox.question(
                self,
                "iSCSI ODD 먼저 켜기",
                "LG NAS의 iSCSI ODD 공유 기능이 꺼져 있습니다.\n먼저 iSCSI ODD를 켠 뒤 백그라운드에서 Windows 시디롬으로 연결할까요?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

            def _enable_and_connect() -> tuple[bool, str]:
                ok, msg = self.client.set_iscsi_odd(True)
                if not ok:
                    return False, msg
                return connect_windows_iscsi_odd(self.settings.lan_host)

            self._run_action(_enable_and_connect)
            return

        self._run_action(lambda: connect_windows_iscsi_odd(self.settings.lan_host), need_reload=False)

    def _on_open_dvd_studio(self) -> None:
        if not self.settings.username:
            QMessageBox.information(
                self,
                "계정 정보 필요",
                "먼저 [연결 및 계정 설정] 탭에서 LG NAS 아이디와 비밀번호를 저장해 주세요.",
            )
            return
        was_live = self._poll_timer.isActive()
        self._poll_timer.stop()
        dlg = DvdBurnerDialog(
            client=self.client,
            initial_odd=self._odd,
            on_log=self._on_log,
            parent=self,
        )
        dlg.exec()
        self.refresh_all()
        if was_live and self._is_tab_active and self.btn_live_toggle.isChecked():
            self._poll_timer.start()

    def _on_open_cd_backup_folder(self) -> None:
        root = self._get_mounted_root() if callable(self._get_mounted_root) else ""
        if root:
            candidates = [
                Path(root) / "volume1" / "service" / "backup",
                Path(root) / "service" / "backup",
                Path(root),
            ]
            for path in candidates:
                if path.exists():
                    os.startfile(str(path))
                    self._on_log(f"[ODD] CD 백업·이미지 폴더 열기: {path}")
                    return
        QMessageBox.information(
            self,
            "CD 백업·이미지 폴더 안내",
            "먼저 [드라이브 관리] 탭에서 LG NAS 루트(/) 드라이브를 연결해 주세요.\n\n"
            "연결된 드라이브 안의 `/volume1/service/backup/cd-data` 및 `cd-image` 폴더에서 "
            "CD 데이터·ISO 이미지를 관리할 수 있습니다.",
        )

    def _on_power_action(self, mode: str) -> None:
        label = "재부팅" if mode == "Restart" else "안전 종료"
        reply = QMessageBox.warning(
            self,
            f"LG NAS {label} 확인",
            f"정말로 LG NAS({self.settings.lan_host})를 {label}하시겠습니까?\n"
            "진행 중인 모든 파일 전송이 중단됩니다.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._run_action(lambda: self.client.power_control(mode), need_reload=False)

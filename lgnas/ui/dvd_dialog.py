"""Modern Windows 11 native DVD/BD Drive (ODD) Manager & Burner Dialog for LG NAS NC5."""

from __future__ import annotations

from datetime import datetime
import time
from typing import Any

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..nas_admin import (
    BurnProgress,
    LgNasAdminClient,
    NasBrowseEntry,
    OddStatus,
    format_byte_size,
)


def _format_duration_kr(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    mins, rem = divmod(sec, 60)
    hrs, mins = divmod(mins, 60)
    if hrs > 0:
        return f"{hrs}시간 {mins:02d}분 {rem:02d}초"
    if mins > 0:
        return f"{mins}분 {rem:02d}초"
    return f"{rem}초"


def _translate_burn_stage(stage: str) -> str:
    low = (stage or "").strip().lower()
    if not low:
        return "디스크 기록 중"
    if "verify" in low:
        return "기록 후 디스크 검증 중"
    if "burn" in low or "writ" in low:
        return "디스크 기록 중"
    if "image" in low or "iso" in low or "mak" in low:
        return "이미지 생성 중"
    if "final" in low or "fix" in low or "close" in low:
        return "디스크 마무리 중"
    if "format" in low or "erase" in low:
        return "디스크 초기화 중"
    return stage.strip()


class _CallWorker(QThread):
    finished = Signal(object)

    def __init__(self, fn) -> None:
        super().__init__()
        self._fn = fn

    def run(self) -> None:
        try:
            res = self._fn()
        except Exception as exc:
            res = (False, None, str(exc))
        self.finished.emit(res)


class DvdBurnerDialog(QDialog):
    """Native PySide6 DVD/BD Burner & Disc Manager replacing LG NAS's legacy 2011 web UI."""

    def __init__(
        self,
        client: LgNasAdminClient,
        initial_odd: OddStatus | None = None,
        on_log=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.client = client
        self._odd = initial_odd or OddStatus()
        self._on_log = on_log or (lambda _m: None)

        self._cur_data_path = "/"
        self._cur_iso_path = "/service/backup/cd-image"
        self._data_entries: list[NasBrowseEntry] = []
        self._iso_entries: list[NasBrowseEntry] = []
        self._selected_iso_path = ""
        # queued burn items: full_path -> (is_dir, size_bytes)
        self._burn_queue: dict[str, tuple[bool, int]] = {}
        self._workers: list[_CallWorker] = []
        self._closing = False

        self._burning_mode = ""  # "DATA" or "IMAGE"
        self._burn_start_ts = 0.0
        self._eta_anchor_ts = 0.0
        self._eta_anchor_pct = -1
        self._burn_resumed = False
        self._progress_timer = QTimer(self)
        self._progress_timer.setInterval(1500)
        self._progress_timer.timeout.connect(self._poll_burn_progress)

        self.setWindowTitle("LG NAS 내장 DVD 드라이브 (ODD) — 굽기 · 관리 도구")
        self.resize(940, 680)
        self.setMinimumSize(820, 580)
        self._build_ui()
        self._render_disc_header(self._odd)

        # Initial async loads (+ auto-detect ongoing burn job!)
        self._refresh_disc_info()
        self._check_ongoing_burn_job()
        self._load_data_folder("/")
        self._load_iso_folder("/service/backup/cd-image")

    def _spawn(self, fn, callback) -> None:
        worker = _CallWorker(fn)
        self._workers.append(worker)

        def _done(res: Any) -> None:
            try:
                if not self._closing:
                    callback(res)
            finally:
                if worker in self._workers:
                    self._workers.remove(worker)
                worker.deleteLater()

        worker.finished.connect(_done)
        worker.start()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        # Top Disc Status Card
        head_card = QFrame()
        head_card.setObjectName("Card")
        hv = QVBoxLayout(head_card)
        hv.setContentsMargins(16, 12, 16, 12)
        hv.setSpacing(8)

        row1 = QHBoxLayout()
        title = QLabel("💿 LG NAS 내장 DVD 드라이브 (ODD)")
        title.setStyleSheet("font-size: 16px; font-weight: 800; color: #0F172A;")
        row1.addWidget(title)

        self.lbl_disc_pill = QLabel("확인 중...")
        self.lbl_disc_pill.setStyleSheet(
            "background-color: #F1F5F9; color: #475569; padding: 4px 12px; "
            "border-radius: 10px; font-size: 12px; font-weight: 700;"
        )
        row1.addWidget(self.lbl_disc_pill)
        row1.addStretch()

        self.btn_refresh_disc = QPushButton("🔄 디스크 다시 읽기")
        self.btn_refresh_disc.clicked.connect(self._refresh_disc_info)
        row1.addWidget(self.btn_refresh_disc)

        self.btn_format_disc = QPushButton("🧹 RW 디스크 초기화")
        self.btn_format_disc.clicked.connect(self._on_format_disc)
        row1.addWidget(self.btn_format_disc)
        hv.addLayout(row1)

        self.lbl_disc_meta = QLabel("디스크 정보를 불러오는 중입니다...")
        self.lbl_disc_meta.setStyleSheet("font-size: 12px; color: #475569;")
        hv.addWidget(self.lbl_disc_meta)
        root.addWidget(head_card)

        # Tabs: Data DVD Burn / ISO Image Burn & Disc Info
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_data_tab(), "  📁 데이터 DVD 굽기  ")
        self.tabs.addTab(self._build_iso_tab(), "  💿 ISO 이미지 굽기 · 디스크 정보  ")
        root.addWidget(self.tabs, 1)

        # Burn Progress Banner (hidden when idle)
        self.burn_panel = QFrame()
        self.burn_panel.setObjectName("Card")
        self.burn_panel.setStyleSheet(
            "QFrame#Card { background-color: #FFF1F2; border: 1px solid #FECDD3; border-radius: 12px; }"
        )
        bp = QVBoxLayout(self.burn_panel)
        bp.setContentsMargins(16, 12, 16, 12)
        bp.setSpacing(6)

        bp_top = QHBoxLayout()
        self.lbl_burn_stage = QLabel("🔥 DVD 굽기 진행 중...")
        self.lbl_burn_stage.setStyleSheet("font-size: 13px; font-weight: 800; color: #9F1239; border: none;")
        bp_top.addWidget(self.lbl_burn_stage)
        bp_top.addStretch()
        self.btn_cancel_burn = QPushButton("⏹ 굽기 취소")
        self.btn_cancel_burn.setObjectName("DangerBtn")
        self.btn_cancel_burn.clicked.connect(self._on_cancel_burn)
        bp_top.addWidget(self.btn_cancel_burn)
        bp.addLayout(bp_top)

        self.burn_progress_bar = QProgressBar()
        self.burn_progress_bar.setRange(0, 100)
        self.burn_progress_bar.setFixedHeight(14)
        bp.addWidget(self.burn_progress_bar)

        self.lbl_burn_eta = QLabel("⏱ 경과 시간: 0초  ·  예상 남은 시간: 계산 중...")
        self.lbl_burn_eta.setStyleSheet("font-size: 12px; font-weight: 600; color: #881337; border: none;")
        bp.addWidget(self.lbl_burn_eta)

        self.burn_panel.setVisible(False)
        root.addWidget(self.burn_panel)

        # Bottom Close Button
        foot = QHBoxLayout()
        self.lbl_footer_hint = QLabel("팁: NAS 폴더를 더블클릭해 안으로 들어가고, 구울 파일/폴더를 선택해 오른쪽 목록에 추가하세요.")
        self.lbl_footer_hint.setStyleSheet("font-size: 11px; color: #64748B;")
        foot.addWidget(self.lbl_footer_hint)
        foot.addStretch()
        btn_close = QPushButton("닫기")
        btn_close.clicked.connect(self.accept)
        foot.addWidget(btn_close)
        root.addLayout(foot)

    def _build_data_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(8, 10, 8, 8)
        layout.setSpacing(10)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left Pane: NAS File Browser
        left = QFrame()
        left.setObjectName("Card")
        lv = QVBoxLayout(left)
        lv.setContentsMargins(12, 12, 12, 12)
        lv.setSpacing(8)

        l_head = QHBoxLayout()
        lbl_l = QLabel("NAS 공유 폴더 탐색기")
        lbl_l.setStyleSheet("font-size: 13px; font-weight: 700; color: #0F172A;")
        l_head.addWidget(lbl_l)
        l_head.addStretch()
        btn_up = QPushButton("⬆ 상위 폴더")
        btn_up.clicked.connect(self._on_data_up)
        l_head.addWidget(btn_up)
        btn_rel = QPushButton("🔄")
        btn_rel.setFixedWidth(34)
        btn_rel.clicked.connect(lambda: self._load_data_folder(self._cur_data_path))
        l_head.addWidget(btn_rel)
        lv.addLayout(l_head)

        self.lbl_data_path = QLabel("/")
        self.lbl_data_path.setStyleSheet(
            "background-color: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 6px; "
            "padding: 4px 8px; font-size: 12px; color: #334155;"
        )
        lv.addWidget(self.lbl_data_path)

        self.tbl_nas = QTableWidget(0, 3)
        self.tbl_nas.setHorizontalHeaderLabels(["이름", "구분", "크기"])
        self.tbl_nas.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl_nas.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_nas.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_nas.verticalHeader().setVisible(False)
        self.tbl_nas.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_nas.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tbl_nas.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_nas.cellDoubleClicked.connect(self._on_nas_double_click)
        lv.addWidget(self.tbl_nas, 1)

        btn_add = QPushButton("➕ 선택한 항목 굽기 목록에 추가 →")
        btn_add.setObjectName("PrimaryBtn")
        btn_add.clicked.connect(self._on_add_selected_to_queue)
        lv.addWidget(btn_add)
        splitter.addWidget(left)

        # Right Pane: DVD Burn Queue
        right = QFrame()
        right.setObjectName("Card")
        rv = QVBoxLayout(right)
        rv.setContentsMargins(12, 12, 12, 12)
        rv.setSpacing(8)

        r_head = QHBoxLayout()
        lbl_r = QLabel("DVD에 구울 항목 목록")
        lbl_r.setStyleSheet("font-size: 13px; font-weight: 700; color: #0F172A;")
        r_head.addWidget(lbl_r)
        r_head.addStretch()
        btn_rm = QPushButton("선택 제거")
        btn_rm.clicked.connect(self._on_remove_queue_selected)
        r_head.addWidget(btn_rm)
        btn_clr = QPushButton("비우기")
        btn_clr.clicked.connect(self._on_clear_queue)
        r_head.addWidget(btn_clr)
        rv.addLayout(r_head)

        name_row = QHBoxLayout()
        name_row.addWidget(QLabel("디스크 이름:"))
        self.edit_disc_name = QLineEdit(f"DVD_{datetime.now().strftime('%Y%m%d')}")
        self.edit_disc_name.setPlaceholderText("영문/숫자 권장 (예: DVD_20261130)")
        name_row.addWidget(self.edit_disc_name, 1)
        rv.addLayout(name_row)

        self.tbl_queue = QTableWidget(0, 2)
        self.tbl_queue.setHorizontalHeaderLabels(["NAS 경로", "크기"])
        self.tbl_queue.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl_queue.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_queue.verticalHeader().setVisible(False)
        self.tbl_queue.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_queue.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        rv.addWidget(self.tbl_queue, 1)

        self.lbl_queue_cap = QLabel("선택 합계: 0 B / DVD 여유: 확인 중")
        self.lbl_queue_cap.setStyleSheet("font-size: 12px; font-weight: 700; color: #334155;")
        rv.addWidget(self.lbl_queue_cap)

        self.cap_bar = QProgressBar()
        self.cap_bar.setRange(0, 100)
        self.cap_bar.setValue(0)
        self.cap_bar.setFixedHeight(10)
        rv.addWidget(self.cap_bar)

        opt_row = QHBoxLayout()
        self.chk_verify_data = QCheckBox("기록 후 디스크 검증 (시간이 더 걸리지만 안전함)")
        opt_row.addWidget(self.chk_verify_data)
        opt_row.addStretch()
        rv.addLayout(opt_row)

        self.btn_burn_data = QPushButton("🔥 지금 데이터 DVD 굽기 시작")
        self.btn_burn_data.setObjectName("PrimaryBtn")
        self.btn_burn_data.setMinimumHeight(38)
        self.btn_burn_data.clicked.connect(self._on_start_burn_data)
        rv.addWidget(self.btn_burn_data)
        splitter.addWidget(right)

        splitter.setSizes([460, 440])
        layout.addWidget(splitter, 1)
        return page

    def _build_iso_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(8, 10, 8, 8)
        layout.setSpacing(10)

        iso_card = QFrame()
        iso_card.setObjectName("Card")
        iv = QVBoxLayout(iso_card)
        iv.setContentsMargins(14, 12, 14, 12)
        iv.setSpacing(8)

        top = QHBoxLayout()
        lbl = QLabel("💿 NAS의 ISO 이미지 파일 선택")
        lbl.setStyleSheet("font-size: 13px; font-weight: 700; color: #0F172A;")
        top.addWidget(lbl)
        top.addStretch()

        btn_def = QPushButton("📂 기본 ISO 폴더 (/service/backup/cd-image)")
        btn_def.clicked.connect(lambda: self._load_iso_folder("/service/backup/cd-image"))
        top.addWidget(btn_def)

        btn_root = QPushButton("🏠 루트 (/)")
        btn_root.clicked.connect(lambda: self._load_iso_folder("/"))
        top.addWidget(btn_root)

        btn_up = QPushButton("⬆ 상위")
        btn_up.clicked.connect(self._on_iso_up)
        top.addWidget(btn_up)
        iv.addLayout(top)

        self.lbl_iso_path = QLabel("/service/backup/cd-image")
        self.lbl_iso_path.setStyleSheet(
            "background-color: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 6px; "
            "padding: 4px 8px; font-size: 12px; color: #334155;"
        )
        iv.addWidget(self.lbl_iso_path)

        self.tbl_iso = QTableWidget(0, 3)
        self.tbl_iso.setHorizontalHeaderLabels(["이름 (폴더 더블클릭 · ISO 파일 클릭 선택)", "구분", "크기"])
        self.tbl_iso.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl_iso.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_iso.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_iso.verticalHeader().setVisible(False)
        self.tbl_iso.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_iso.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_iso.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_iso.cellClicked.connect(self._on_iso_clicked)
        self.tbl_iso.cellDoubleClicked.connect(self._on_iso_double_click)
        iv.addWidget(self.tbl_iso, 1)

        sel_row = QHBoxLayout()
        self.lbl_selected_iso = QLabel("선택된 ISO: 없음")
        self.lbl_selected_iso.setStyleSheet("font-size: 12px; font-weight: 700; color: #0F172A;")
        sel_row.addWidget(self.lbl_selected_iso, 1)

        self.chk_verify_iso = QCheckBox("기록 후 검증")
        sel_row.addWidget(self.chk_verify_iso)

        self.btn_burn_iso = QPushButton("🔥 선택한 ISO 이미지 DVD로 굽기")
        self.btn_burn_iso.setObjectName("PrimaryBtn")
        self.btn_burn_iso.clicked.connect(self._on_start_burn_iso)
        sel_row.addWidget(self.btn_burn_iso)
        iv.addLayout(sel_row)
        layout.addWidget(iso_card, 3)

        # Recorded Disc Contents / Detail Card
        disc_card = QFrame()
        disc_card.setObjectName("Card")
        dv = QVBoxLayout(disc_card)
        dv.setContentsMargins(14, 10, 14, 10)
        dv.setSpacing(6)

        d_top = QHBoxLayout()
        d_lbl = QLabel("📋 삽입된 DVD 상세 정보 · 기록 내용 확인")
        d_lbl.setStyleSheet("font-size: 13px; font-weight: 700; color: #0F172A;")
        d_top.addWidget(d_lbl)
        d_top.addStretch()
        self.btn_browse_disc = QPushButton("🔍 디스크 내용 조회")
        self.btn_browse_disc.clicked.connect(self._on_browse_disc_contents)
        d_top.addWidget(self.btn_browse_disc)
        dv.addLayout(d_top)

        self.lbl_disc_contents = QLabel("빈 공 DVD를 넣은 경우 바로 굽기가 가능하며, 이미 기록된 디스크는 [디스크 내용 조회]로 확인할 수 있습니다.")
        self.lbl_disc_contents.setStyleSheet("font-size: 12px; color: #475569;")
        self.lbl_disc_contents.setWordWrap(True)
        dv.addWidget(self.lbl_disc_contents)
        layout.addWidget(disc_card, 1)
        return page

    # ------------------------------------------------------------------
    # Disc Info & Folder Browsing
    # ------------------------------------------------------------------
    def _refresh_disc_info(self) -> None:
        self.btn_refresh_disc.setEnabled(False)
        self.lbl_disc_pill.setText("디스크 읽는 중...")

        def _done(res: Any) -> None:
            self.btn_refresh_disc.setEnabled(True)
            ok, odd, msg = res
            if ok and isinstance(odd, OddStatus):
                self._odd = odd
                self._render_disc_header(odd)
            else:
                self.lbl_disc_pill.setText("조회 실패")
                self.lbl_disc_meta.setText(f"오류: {msg}")

        self._spawn(lambda: self.client.get_odd_status(), _done)

    def _render_disc_header(self, odd: OddStatus) -> None:
        self.lbl_disc_pill.setText(odd.status_korean)
        code = (odd.status or "").upper()
        if code == "IDLE" and (odd.blank or odd.writable):
            bg, fg = "#D1FAE5", "#065F46"
        elif code in ("NODISC", "OPEN"):
            bg, fg = "#F1F5F9", "#475569"
        elif code == "BUSY":
            bg, fg = "#FEF3C7", "#92400E"
        else:
            bg, fg = "#DBEAFE", "#1E40AF"
        self.lbl_disc_pill.setStyleSheet(
            f"background-color: {bg}; color: {fg}; padding: 4px 12px; "
            "border-radius: 10px; font-size: 12px; font-weight: 700;"
        )

        parts = []
        if odd.disc_name:
            parts.append(f"디스크명: {odd.disc_name}")
        if odd.capacity_str:
            parts.append(f"전체 용량: {odd.capacity_str}")
        if odd.free_str:
            parts.append(f"남은 공간: {odd.free_str}")
        parts.append("기록 가능" if odd.writable else "읽기 전용/미인식")
        if odd.blank:
            parts.append("빈 디스크")
        self.lbl_disc_meta.setText("  ·  ".join(parts))

        can_burn = (code == "IDLE") and (odd.writable or odd.blank) and not self._burning_mode
        self.btn_burn_data.setEnabled(can_burn)
        self.btn_burn_iso.setEnabled(can_burn)
        self.btn_format_disc.setEnabled((code == "IDLE") and not self._burning_mode)
        self._update_queue_capacity()

    def _load_data_folder(self, path: str) -> None:
        self._cur_data_path = path
        self.lbl_data_path.setText(f"{path}  (불러오는 중...)")

        def _done(res: Any) -> None:
            ok, entries, msg = res
            if not ok:
                self.lbl_data_path.setText(f"{path}  (오류: {msg})")
                return
            self._data_entries = entries
            self.lbl_data_path.setText(path)
            self.tbl_nas.setRowCount(len(entries))
            for r, ent in enumerate(entries):
                icon = "📁 " if ent.is_dir else "📄 "
                self.tbl_nas.setItem(r, 0, QTableWidgetItem(f"{icon}{ent.name}"))
                self.tbl_nas.setItem(r, 1, QTableWidgetItem("폴더" if ent.is_dir else "파일"))
                size_txt = "-" if ent.is_dir else format_byte_size(ent.size_bytes)
                self.tbl_nas.setItem(r, 2, QTableWidgetItem(size_txt))

        self._spawn(lambda: self.client.browse_nas_folder(path), _done)

    def _on_data_up(self) -> None:
        parts = [p for p in self._cur_data_path.split("/") if p]
        parent = "/" + "/".join(parts[:-1]) if len(parts) > 1 else "/"
        self._load_data_folder(parent)

    def _on_nas_double_click(self, row: int, _col: int) -> None:
        if 0 <= row < len(self._data_entries):
            ent = self._data_entries[row]
            if ent.is_dir:
                self._load_data_folder(ent.full_path)
            else:
                self._add_entry_to_queue(ent)

    def _on_add_selected_to_queue(self) -> None:
        rows = sorted({idx.row() for idx in self.tbl_nas.selectionModel().selectedRows()})
        if not rows:
            QMessageBox.information(self, "항목 선택", "왼쪽 NAS 목록에서 DVD에 구울 파일이나 폴더를 먼저 선택해 주세요.")
            return
        for r in rows:
            if 0 <= r < len(self._data_entries):
                self._add_entry_to_queue(self._data_entries[r])

    def _add_entry_to_queue(self, ent: NasBrowseEntry) -> None:
        if ent.full_path in self._burn_queue:
            return
        self._burn_queue[ent.full_path] = (ent.is_dir, ent.size_bytes)
        self._render_queue()
        if ent.is_dir:
            # Query actual folder size asynchronously
            path_copy = ent.full_path

            def _size_done(res: Any) -> None:
                ok, sz, _ = res
                if ok and path_copy in self._burn_queue:
                    self._burn_queue[path_copy] = (True, int(sz or 0))
                    self._render_queue()

            self._spawn(lambda: self.client.get_folder_size(path_copy), _size_done)

    def _on_remove_queue_selected(self) -> None:
        rows = sorted({idx.row() for idx in self.tbl_queue.selectionModel().selectedRows()}, reverse=True)
        keys = list(self._burn_queue.keys())
        for r in rows:
            if 0 <= r < len(keys):
                self._burn_queue.pop(keys[r], None)
        self._render_queue()

    def _on_clear_queue(self) -> None:
        self._burn_queue.clear()
        self._render_queue()

    def _render_queue(self) -> None:
        items = list(self._burn_queue.items())
        self.tbl_queue.setRowCount(len(items))
        for r, (path, (is_dir, sz)) in enumerate(items):
            prefix = "📁 " if is_dir else "📄 "
            self.tbl_queue.setItem(r, 0, QTableWidgetItem(f"{prefix}{path}"))
            sz_txt = format_byte_size(sz) if sz > 0 else ("계산 중..." if is_dir else "0 B")
            self.tbl_queue.setItem(r, 1, QTableWidgetItem(sz_txt))
        self._update_queue_capacity()

    def _update_queue_capacity(self) -> None:
        total_sel = sum(sz for _, sz in self._burn_queue.values())
        free_b = self._odd.free_bytes or self._odd.capacity_bytes
        if free_b > 0:
            pct = int(min(100, (total_sel * 100) / free_b))
            self.cap_bar.setValue(pct)
            over = total_sel > free_b
            self.lbl_queue_cap.setText(
                f"선택 합계: {format_byte_size(total_sel)} / DVD 여유: {format_byte_size(free_b)}"
                + ("  ⚠ 디스크 용량 초과!" if over else f"  ({pct}%)")
            )
            self.lbl_queue_cap.setStyleSheet(
                "font-size: 12px; font-weight: 800; color: #DC2626;"
                if over
                else "font-size: 12px; font-weight: 700; color: #059669;"
            )
        else:
            self.cap_bar.setValue(0)
            self.lbl_queue_cap.setText(f"선택 합계: {format_byte_size(total_sel)} / DVD 여유 용량 없음")
            self.lbl_queue_cap.setStyleSheet("font-size: 12px; font-weight: 700; color: #64748B;")

    # ------------------------------------------------------------------
    # ISO Tab
    # ------------------------------------------------------------------
    def _load_iso_folder(self, path: str) -> None:
        self._cur_iso_path = path
        self.lbl_iso_path.setText(f"{path}  (불러오는 중...)")

        def _done(res: Any) -> None:
            ok, entries, msg = res
            if not ok:
                # Fallback to root if /service/backup/cd-image doesn't exist
                if path != "/":
                    self._load_iso_folder("/")
                    return
                self.lbl_iso_path.setText(f"{path}  (오류: {msg})")
                return
            self._iso_entries = entries
            self.lbl_iso_path.setText(path)
            self.tbl_iso.setRowCount(len(entries))
            for r, ent in enumerate(entries):
                is_iso = (not ent.is_dir) and ent.name.lower().endswith((".iso", ".img"))
                icon = "📁 " if ent.is_dir else ("💿 " if is_iso else "📄 ")
                self.tbl_iso.setItem(r, 0, QTableWidgetItem(f"{icon}{ent.name}"))
                self.tbl_iso.setItem(r, 1, QTableWidgetItem("폴더" if ent.is_dir else ("ISO 이미지" if is_iso else "파일")))
                self.tbl_iso.setItem(r, 2, QTableWidgetItem("-" if ent.is_dir else format_byte_size(ent.size_bytes)))

        self._spawn(lambda: self.client.browse_nas_folder(path), _done)

    def _on_iso_up(self) -> None:
        parts = [p for p in self._cur_iso_path.split("/") if p]
        parent = "/" + "/".join(parts[:-1]) if len(parts) > 1 else "/"
        self._load_iso_folder(parent)

    def _on_iso_clicked(self, row: int, _col: int) -> None:
        if 0 <= row < len(self._iso_entries):
            ent = self._iso_entries[row]
            if not ent.is_dir:
                self._selected_iso_path = ent.full_path
                self.lbl_selected_iso.setText(f"선택된 ISO: {ent.full_path} ({format_byte_size(ent.size_bytes)})")

    def _on_iso_double_click(self, row: int, _col: int) -> None:
        if 0 <= row < len(self._iso_entries):
            ent = self._iso_entries[row]
            if ent.is_dir:
                self._load_iso_folder(ent.full_path)

    def _on_browse_disc_contents(self) -> None:
        if self._odd.blank:
            self.lbl_disc_contents.setText("현재 삽입된 디스크는 비어 있는 공 DVD입니다 (기록된 파일 없음).")
            return
        self.btn_browse_disc.setEnabled(False)
        self.lbl_disc_contents.setText("삽입된 DVD의 파일 목록을 읽어오는 중입니다...")

        def _done(res: Any) -> None:
            self.btn_browse_disc.setEnabled(True)
            ok, entries, msg = res
            if not ok:
                self.lbl_disc_contents.setText(
                    f"디스크 내부 목록 조회 불가 ({msg}). "
                    "※ 일반 읽기 전용 DVD는 NAS 펌웨어 정책상 목록 탐색이 제한될 수 있습니다."
                )
                return
            if not entries:
                self.lbl_disc_contents.setText("디스크 최상위에 표시할 파일이 없습니다.")
                return
            preview = ", ".join(
                f"{'📁' if e.is_dir else '📄'} {e.name}" for e in entries[:15]
            )
            extra = f" 외 {len(entries) - 15}개" if len(entries) > 15 else ""
            self.lbl_disc_contents.setText(f"디스크 내용 ({len(entries)}개): {preview}{extra}")

        self._spawn(lambda: self.client.browse_disc_folder("/"), _done)

    # ------------------------------------------------------------------
    # Burn / Format / Live Progress Actions
    # ------------------------------------------------------------------
    def _on_format_disc(self) -> None:
        reply = QMessageBox.warning(
            self,
            "RW 디스크 초기화 확인",
            "삽입된 RW 디스크의 모든 기존 데이터가 영구 삭제됩니다.\n정말로 초기화를 진행할까요?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.btn_format_disc.setEnabled(False)
        self.lbl_disc_pill.setText("디스크 초기화 중...")

        def _done(res: Any) -> None:
            ok, msg = res
            self._on_log(f"[DVD] {msg}")
            if ok:
                QMessageBox.information(self, "디스크 초기화 완료", msg)
            else:
                QMessageBox.warning(self, "디스크 초기화 실패", msg)
            self._refresh_disc_info()

        self._spawn(lambda: self.client.format_disc(), _done)

    def _on_start_burn_data(self) -> None:
        paths = list(self._burn_queue.keys())
        if not paths:
            QMessageBox.information(self, "굽기 목록 비어 있음", "먼저 왼쪽 NAS 목록에서 구울 파일이나 폴더를 추가해 주세요.")
            return
        total_sel = sum(sz for _, sz in self._burn_queue.values())
        free_b = self._odd.free_bytes or self._odd.capacity_bytes
        if free_b > 0 and total_sel > free_b:
            QMessageBox.warning(
                self,
                "DVD 용량 초과",
                f"선택한 파일 크기({format_byte_size(total_sel)})가 DVD 남은 공간({format_byte_size(free_b)})을 초과합니다.\n"
                "일부 항목을 제거한 뒤 다시 시도해 주세요.",
            )
            return
        disc_name = self.edit_disc_name.text().strip() or f"DVD_{datetime.now().strftime('%Y%m%d')}"
        verify = self.chk_verify_data.isChecked()
        reply = QMessageBox.question(
            self,
            "데이터 DVD 굽기 시작",
            f"디스크 이름: {disc_name}\n항목 수: {len(paths)}개 ({format_byte_size(total_sel)})\n"
            f"기록 후 검증: {'예' if verify else '아니요'}\n\n지금 LG NAS 내장 DVD 드라이브로 굽기를 시작할까요?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self._begin_burn_ui("DATA")

        def _done(res: Any) -> None:
            ok, msg = res
            self._on_log(f"[DVD] {msg}")
            if not ok:
                self._end_burn_ui()
                QMessageBox.warning(self, "데이터 DVD 굽기 실패", msg)
            else:
                self._progress_timer.start()

        self._spawn(lambda: self.client.burn_data_disc(disc_name, paths, verify=verify), _done)

    def _on_start_burn_iso(self) -> None:
        if not self._selected_iso_path:
            QMessageBox.information(self, "ISO 파일 선택", "먼저 위 목록에서 구울 .iso 파일을 선택해 주세요.")
            return
        verify = self.chk_verify_iso.isChecked()
        reply = QMessageBox.question(
            self,
            "ISO 이미지 DVD 굽기 시작",
            f"선택된 이미지: {self._selected_iso_path}\n기록 후 검증: {'예' if verify else '아니요'}\n\n"
            "지금 LG NAS 내장 DVD 드라이브로 ISO 굽기를 시작할까요?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self._begin_burn_ui("IMAGE")

        def _done(res: Any) -> None:
            ok, msg = res
            self._on_log(f"[DVD] {msg}")
            if not ok:
                self._end_burn_ui()
                QMessageBox.warning(self, "ISO 굽기 실패", msg)
            else:
                self._progress_timer.start()

        self._spawn(lambda: self.client.burn_iso_image(self._selected_iso_path, verify=verify), _done)

    def _check_ongoing_burn_job(self) -> None:
        """Auto-attach to an ongoing LG NAS DVD burn job if one is already running."""
        if self._burning_mode:
            return

        def _done(res: Any) -> None:
            if not isinstance(res, tuple) or len(res) < 2:
                return
            ok, job = res[0], res[1]
            if ok and job:
                self._begin_burn_ui(str(job), resumed=True)
                self._poll_burn_progress()
                self._progress_timer.start()

        self._spawn(lambda: self.client.check_burn_job(), _done)

    def _begin_burn_ui(self, mode: str, resumed: bool = False) -> None:
        self._burning_mode = mode
        self._burn_resumed = resumed
        now = time.monotonic()
        self._burn_start_ts = now
        self._eta_anchor_ts = now
        self._eta_anchor_pct = -1
        self.btn_burn_data.setEnabled(False)
        self.btn_burn_iso.setEnabled(False)
        self.btn_format_disc.setEnabled(False)
        self.burn_progress_bar.setRange(0, 0)
        self.lbl_burn_stage.setText(
            "🔥 진행 중인 DVD 굽기 작업을 감지했습니다 — 실시간 진행률을 불러오는 중..."
            if resumed
            else "🔥 DVD 굽기 준비 중..."
        )
        self.lbl_burn_eta.setText("⏱ 경과 시간: 계산 중...  ·  예상 남은 시간: 계산 중...")
        self.burn_panel.setVisible(True)

    def _end_burn_ui(self) -> None:
        self._progress_timer.stop()
        self._burning_mode = ""
        self._burn_resumed = False
        self._eta_anchor_pct = -1
        self.burn_panel.setVisible(False)
        self._refresh_disc_info()

    def _poll_burn_progress(self) -> None:
        if not self._burning_mode:
            self._progress_timer.stop()
            return
        mode = self._burning_mode

        def _done(res: Any) -> None:
            ok, prog, msg = res
            if not ok or not isinstance(prog, BurnProgress):
                return
            now = time.monotonic()
            elapsed = max(0.0, now - self._burn_start_ts)
            if prog.progress < 0:
                self.burn_progress_bar.setRange(0, 0)
                self.lbl_burn_stage.setText("🔥 DVD 드라이브 준비 중 (리드인/캐시 준비)...")
                self.lbl_burn_eta.setText(f"⏱ 경과 시간: {_format_duration_kr(elapsed)}  ·  예상 남은 시간: 계산 중...")
                return

            pct = min(100, prog.progress)
            self.burn_progress_bar.setRange(0, 100)
            self.burn_progress_bar.setValue(pct)
            stage_kr = _translate_burn_stage(prog.stage)
            self.lbl_burn_stage.setText(
                f"🔥 {stage_kr} · {prog.cur_step}/{prog.total_step} 단계 ({pct}%)"
            )

            # Compute ETA smoothly (handles both fresh start from 0% and mid-burn re-attach!)
            if self._eta_anchor_pct < 0:
                self._eta_anchor_pct = pct
                self._eta_anchor_ts = now

            eta_str = "계산 중..."
            if pct >= 100:
                eta_str = "곧 완료"
            elif not self._burn_resumed and pct >= 2 and elapsed >= 3.0:
                est_rem = elapsed * (100 - pct) / pct
                eta_str = f"약 {_format_duration_kr(est_rem)} 남음"
            else:
                delta_pct = pct - self._eta_anchor_pct
                delta_t = now - self._eta_anchor_ts
                if delta_pct >= 2 and delta_t >= 3.0:
                    est_rem = delta_t * (100 - pct) / delta_pct
                    eta_str = f"약 {_format_duration_kr(est_rem)} 남음"

            elapsed_label = "모니터링 경과" if self._burn_resumed else "경과 시간"
            self.lbl_burn_eta.setText(
                f"⏱ {elapsed_label}: {_format_duration_kr(elapsed)}  ·  예상 남은 시간: {eta_str}"
            )

            if prog.done:
                self._end_burn_ui()
                done_msg = prog.message or "DVD 굽기가 성공적으로 완료되었습니다!"
                self._on_log(f"[DVD] {done_msg}")
                QMessageBox.information(self, "DVD 굽기 완료", done_msg)

        self._spawn(lambda: self.client.get_burn_progress(mode=mode), _done)

    def _on_cancel_burn(self) -> None:
        reply = QMessageBox.warning(
            self,
            "DVD 굽기 취소",
            "진행 중인 DVD 굽기를 취소하시겠습니까?\n(일회용 DVD-R/+R은 취소 시 재사용이 불가능할 수 있습니다.)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.btn_cancel_burn.setEnabled(False)

        def _done(res: Any) -> None:
            ok, msg = res
            self.btn_cancel_burn.setEnabled(True)
            self._on_log(f"[DVD] {msg}")
            self._end_burn_ui()
            QMessageBox.information(self, "DVD 굽기 취소", msg)

        self._spawn(lambda: self.client.cancel_burn(), _done)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._closing = True
        self._progress_timer.stop()
        for w in list(self._workers):
            if w.isRunning():
                w.wait(1500)
        super().closeEvent(event)

"""Add/Edit Drive Mapping Dialog with live LG NAS folder discovery."""

from __future__ import annotations

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from ..config import DriveMapping, NasSettings
from ..constants import (
    ALL_DRIVE_LETTERS,
    PROTOCOL_FTP,
    PROTOCOL_LABELS,
    PROTOCOL_SFTP,
    PROTOCOL_SMB,
)
from ..network import (
    detect_network_route,
    get_used_drive_letters,
    list_ftp_folders,
    list_smb_shares,
)


class _FolderFetchWorker(QThread):
    finished = Signal(bool, list, str)

    def __init__(self, settings: NasSettings, protocol: str, base_path: str = "/") -> None:
        super().__init__()
        self.settings = settings
        self.protocol = protocol
        self.base_path = base_path

    def run(self) -> None:
        if self.protocol == PROTOCOL_SMB:
            ok, folders, msg = list_smb_shares(self.settings.lan_host)
            self.finished.emit(ok, folders, msg)
            return

        route = detect_network_route(self.settings, PROTOCOL_FTP)
        if route.mode == "offline":
            self.finished.emit(False, [], route.reason)
            return
        ok, folders, msg = list_ftp_folders(
            host=route.host,
            port=route.port,
            username=self.settings.username,
            password=self.settings.get_password(),
            base_path=self.base_path,
        )
        self.finished.emit(ok, folders, msg)


class DriveMappingDialog(QDialog):
    """Dialog to create or edit a drive letter -> NAS folder mapping."""

    def __init__(
        self,
        settings: NasSettings,
        existing: DriveMapping | None = None,
        used_by_other_mappings: set[str] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.existing = existing
        self.used_by_other_mappings = used_by_other_mappings or set()
        self._worker: _FolderFetchWorker | None = None

        self.setWindowTitle("드라이브 편집" if existing else "새 NAS 드라이브 추가")
        self.setMinimumWidth(500)
        self._build_ui()
        if existing:
            self._load_existing(existing)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(14)
        root.setContentsMargins(20, 20, 20, 20)

        title = QLabel("탐색기 드라이브 매핑 설정")
        title.setObjectName("SectionTitle")
        root.addWidget(title)

        form = QFormLayout()
        form.setSpacing(10)

        # Drive letter picker
        self.letter_combo = QComboBox()
        used_win = get_used_drive_letters()
        current_letter = self.existing.normalized_letter() if self.existing else ""
        for letter in ALL_DRIVE_LETTERS:
            if letter == current_letter:
                self.letter_combo.addItem(f"{letter}: (현재 선택)", letter)
            elif letter in self.used_by_other_mappings:
                continue
            elif letter in used_win:
                self.letter_combo.addItem(f"{letter}: (윈도우 사용 중)", letter)
            else:
                self.letter_combo.addItem(f"{letter}: (사용 가능)", letter)
        # Prefer 'N' or first available
        if not self.existing:
            for idx in range(self.letter_combo.count()):
                if self.letter_combo.itemData(idx) == "N" and "사용 가능" in self.letter_combo.itemText(idx):
                    self.letter_combo.setCurrentIndex(idx)
                    break
                if "사용 가능" in self.letter_combo.itemText(idx):
                    self.letter_combo.setCurrentIndex(idx)
                    break
        form.addRow("드라이브 문자", self.letter_combo)

        # Protocol picker
        self.protocol_combo = QComboBox()
        for proto in (PROTOCOL_FTP, PROTOCOL_SFTP, PROTOCOL_SMB):
            self.protocol_combo.addItem(PROTOCOL_LABELS[proto], proto)
        form.addRow("연결 방식", self.protocol_combo)

        # Remote folder path + live fetch
        path_row = QHBoxLayout()
        self.path_edit = QLineEdit("/")
        self.path_edit.setPlaceholderText("예: / (NAS 전체) 또는 /service, /Media")
        self.fetch_btn = QPushButton("NAS 폴더 불러오기")
        self.fetch_btn.clicked.connect(self._fetch_folders)
        path_row.addWidget(self.path_edit, 1)
        path_row.addWidget(self.fetch_btn)
        form.addRow("NAS 원격 폴더", path_row)

        # Folder browser list
        self.folder_status = QLabel("팁: '/'를 선택하면 LG NAS 전체가 하나의 드라이브로 연결됩니다.")
        self.folder_status.setObjectName("MutedText")
        form.addRow("", self.folder_status)

        self.folder_list = QListWidget()
        self.folder_list.setMaximumHeight(140)
        self.folder_list.itemClicked.connect(self._on_folder_clicked)
        self.folder_list.itemDoubleClicked.connect(self._on_folder_double_clicked)
        root_item = QListWidgetItem("/  (NAS 전체 최상위 폴더)")
        root_item.setData(Qt.ItemDataRole.UserRole, "/")
        self.folder_list.addItem(root_item)
        form.addRow("발견된 폴더", self.folder_list)

        # Volume label
        self.volume_edit = QLineEdit("LG NAS (NC5)")
        self.volume_edit.setPlaceholderText("탐색기에 표시될 드라이브 이름")
        form.addRow("드라이브 표시 이름", self.volume_edit)

        # Options
        self.auto_mount_chk = QCheckBox("앱 시작 및 전체 연결 시 자동으로 마운트")
        self.auto_mount_chk.setChecked(True)
        form.addRow("", self.auto_mount_chk)

        self.network_mode_chk = QCheckBox("네트워크 드라이브 스타일로 표시 (기본값 해제 시 로컬 디스크처럼 동작)")
        self.network_mode_chk.setChecked(False)
        form.addRow("", self.network_mode_chk)

        root.addLayout(form)

        # Buttons
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        cancel_btn = QPushButton("취소")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("저장")
        save_btn.setObjectName("PrimaryBtn")
        save_btn.clicked.connect(self._on_accept)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(save_btn)
        root.addLayout(btn_row)

    def _load_existing(self, mapping: DriveMapping) -> None:
        letter = mapping.normalized_letter()
        for idx in range(self.letter_combo.count()):
            if self.letter_combo.itemData(idx) == letter:
                self.letter_combo.setCurrentIndex(idx)
                break
        for idx in range(self.protocol_combo.count()):
            if self.protocol_combo.itemData(idx) == mapping.protocol:
                self.protocol_combo.setCurrentIndex(idx)
                break
        self.path_edit.setText(mapping.normalized_remote_path())
        self.volume_edit.setText(mapping.volume_name)
        self.auto_mount_chk.setChecked(mapping.auto_mount)
        self.network_mode_chk.setChecked(mapping.network_mode)

    def _fetch_folders(self) -> None:
        proto = self.protocol_combo.currentData()
        if proto != PROTOCOL_SMB and not self.settings.username:
            QMessageBox.warning(
                self,
                "계정 정보 필요",
                "먼저 [연결 설정] 탭에서 LG NAS 아이디와 비밀번호를 입력·저장한 뒤 폴더를 불러와 주세요.",
            )
            return

        self.fetch_btn.setEnabled(False)
        self.fetch_btn.setText("불러오는 중...")
        self.folder_status.setText("LG NAS에서 공유 폴더 목록을 가져오고 있습니다...")

        base = self.path_edit.text().strip() or "/"
        self._worker = _FolderFetchWorker(self.settings, proto, base_path="/")
        self._worker.finished.connect(self._on_folders_fetched)
        self._worker.start()

    def _on_folders_fetched(self, ok: bool, folders: list[str], msg: str) -> None:
        self.fetch_btn.setEnabled(True)
        self.fetch_btn.setText("NAS 폴더 불러오기")
        self.folder_status.setText(msg)

        self.folder_list.clear()
        root_item = QListWidgetItem("/  (NAS 전체 최상위 폴더)")
        root_item.setData(Qt.ItemDataRole.UserRole, "/")
        self.folder_list.addItem(root_item)

        if not ok:
            return

        for fpath in folders:
            item = QListWidgetItem(f"📁  {fpath}")
            item.setData(Qt.ItemDataRole.UserRole, fpath)
            self.folder_list.addItem(item)

    def _on_folder_clicked(self, item: QListWidgetItem) -> None:
        path = item.data(Qt.ItemDataRole.UserRole) or "/"
        self.path_edit.setText(path)
        if path == "/":
            self.volume_edit.setText("LG NAS (NC5)")
        else:
            leaf = path.strip("/").split("/")[-1]
            self.volume_edit.setText(f"LG NAS - {leaf}")

    def _on_folder_double_clicked(self, item: QListWidgetItem) -> None:
        self._on_folder_clicked(item)
        # Browse one level deeper if FTP mode and not root
        path = item.data(Qt.ItemDataRole.UserRole) or "/"
        proto = self.protocol_combo.currentData()
        if proto != PROTOCOL_SMB and path != "/" and self.settings.username:
            self.fetch_btn.setEnabled(False)
            self.folder_status.setText(f"{path} 하위 폴더 탐색 중...")
            self._worker = _FolderFetchWorker(self.settings, proto, base_path=path)
            self._worker.finished.connect(self._on_subfolders_fetched)
            self._worker.start()

    def _on_subfolders_fetched(self, ok: bool, folders: list[str], msg: str) -> None:
        self.fetch_btn.setEnabled(True)
        if not ok or not folders:
            self.folder_status.setText("하위 폴더가 없거나 접근할 수 없습니다.")
            return
        self.folder_status.setText(f"하위 폴더 {len(folders)}개 표시 중 (클릭하여 선택)")
        self.folder_list.clear()
        root_item = QListWidgetItem("/  (NAS 전체 최상위로 돌아가기)")
        root_item.setData(Qt.ItemDataRole.UserRole, "/")
        self.folder_list.addItem(root_item)
        for fpath in folders:
            item = QListWidgetItem(f"📁  {fpath}")
            item.setData(Qt.ItemDataRole.UserRole, fpath)
            self.folder_list.addItem(item)

    def _on_accept(self) -> None:
        proto = self.protocol_combo.currentData()
        path = self.path_edit.text().strip() or "/"
        if proto == PROTOCOL_SMB and path.strip("/") == "":
            QMessageBox.warning(
                self,
                "SMB 경로 확인",
                "Windows SMB 모드에서는 '/' 대신 공유 폴더 이름(예: /service)을 입력해야 합니다.\n"
                "NAS 전체를 연결하려면 FTP 가상 드라이브 방식을 선택해 주세요.",
            )
            return
        self.accept()

    def build_mapping(self) -> DriveMapping:
        mapping_id = self.existing.id if self.existing else DriveMapping().id
        return DriveMapping(
            id=mapping_id,
            drive_letter=str(self.letter_combo.currentData() or "N"),
            remote_path=self.path_edit.text().strip() or "/",
            volume_name=self.volume_edit.text().strip() or "LG NAS (NC5)",
            protocol=str(self.protocol_combo.currentData() or PROTOCOL_FTP),
            enabled=True,
            auto_mount=self.auto_mount_chk.isChecked(),
            network_mode=self.network_mode_chk.isChecked(),
        )

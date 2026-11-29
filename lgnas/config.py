"""Application configuration dataclasses and secure persistence."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
import json
from pathlib import Path
import uuid

from .constants import (
    APPDATA_DIR,
    CONFIG_FILE,
    DEFAULT_ADMIN_PORT,
    DEFAULT_FTP_PORT,
    DEFAULT_LAN_IP,
    DEFAULT_MAC_ADDRESS,
    DEFAULT_MODEL_NAME,
    DEFAULT_SFTP_PORT,
    PROTOCOL_FTP,
)
from .security import decrypt_secret, encrypt_secret


@dataclass
class DriveMapping:
    """Represents a single mounted drive mapping in Windows Explorer."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    drive_letter: str = "N"
    remote_path: str = "/"
    volume_name: str = "LG NAS (NC5)"
    protocol: str = PROTOCOL_FTP
    enabled: bool = True
    auto_mount: bool = True
    network_mode: bool = True  # True = Windows Network Drive (prevents Explorer/Defender thumbnail freeze on HDD NAS)

    def normalized_letter(self) -> str:
        letter = (self.drive_letter or "N").strip().upper().rstrip(":")
        return letter[0] if letter else "N"

    def normalized_remote_path(self) -> str:
        path = (self.remote_path or "/").strip().replace("\\", "/")
        if not path.startswith("/"):
            path = "/" + path
        return path


@dataclass
class NasSettings:
    """Global LG NAS connection, auto-switch, and application settings."""

    model_name: str = DEFAULT_MODEL_NAME
    lan_host: str = DEFAULT_LAN_IP
    wan_host: str = ""
    mac_address: str = DEFAULT_MAC_ADDRESS

    ftp_port: int = DEFAULT_FTP_PORT
    sftp_port: int = DEFAULT_SFTP_PORT
    admin_port: int = DEFAULT_ADMIN_PORT

    username: str = ""
    password_encrypted: str = ""

    # Connection behavior
    config_version: int = 3
    auto_switch_network: bool = True
    prefer_mode: str = "auto"  # "auto", "lan", "wan"
    ftp_disable_epsv_on_wan: bool = True
    ftp_concurrency: int = 0  # 0 = unlimited (required by rclone FTP mount to avoid deadlocks)
    vfs_cache_mode: str = "full"  # "full" (instant MP4 seek & PNG preview with 2M sparse chunks) or "writes"
    vfs_cache_max_size_gb: int = 2
    vfs_cache_max_age_min: int = 30

    # App behavior
    start_with_windows: bool = True
    start_minimized: bool = False
    auto_connect_on_start: bool = True
    auto_reconnect: bool = True
    minimize_to_tray: bool = True
    show_notifications: bool = True
    auto_check_updates: bool = True
    auto_install_updates: bool = True

    drives: list[DriveMapping] = field(
        default_factory=lambda: [
            DriveMapping(
                id="default-root",
                drive_letter="N",
                remote_path="/",
                volume_name="LG NAS (NC5)",
                protocol=PROTOCOL_FTP,
                enabled=True,
                auto_mount=True,
                network_mode=True,
            )
        ]
    )

    def get_password(self) -> str:
        return decrypt_secret(self.password_encrypted)

    def set_password(self, plain_password: str) -> None:
        self.password_encrypted = encrypt_secret(plain_password) if plain_password else ""

    def to_dict(self) -> dict:
        data = asdict(self)
        return data

    @classmethod
    def from_dict(cls, raw: dict) -> "NasSettings":
        drives_raw = raw.get("drives", [])
        drives: list[DriveMapping] = []
        valid_drive_fields = {f.name for f in DriveMapping.__dataclass_fields__.values()}
        for item in drives_raw:
            if isinstance(item, dict):
                filtered = {k: v for k, v in item.items() if k in valid_drive_fields}
                drives.append(DriveMapping(**filtered))

        valid_fields = {f.name for f in cls.__dataclass_fields__.values()} - {"drives"}
        filtered_root = {k: v for k, v in raw.items() if k in valid_fields}
        prev_ver = int(raw.get("config_version", 1))
        settings = cls(**filtered_root)
        if drives:
            settings.drives = drives

        # Auto-migrate v1/v2 settings to v3 deadlock-free + instant MP4 playback profile
        if prev_ver < 3:
            settings.config_version = 3
            settings.ftp_concurrency = 0
            settings.vfs_cache_mode = "full"
            settings.vfs_cache_max_age_min = 30
            for drv in settings.drives:
                if drv.protocol in (PROTOCOL_FTP, "sftp"):
                    drv.network_mode = True

        return settings


def load_settings(path: Path = CONFIG_FILE) -> NasSettings:
    """Load saved settings or return sensible NC5 defaults."""
    if not path.exists():
        return NasSettings()
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return NasSettings.from_dict(data)
    except Exception:
        return NasSettings()


def save_settings(settings: NasSettings, path: Path = CONFIG_FILE) -> None:
    """Atomically write settings JSON to disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".tmp")
    with tmp_path.open("w", encoding="utf-8") as fh:
        json.dump(settings.to_dict(), fh, ensure_ascii=False, indent=2)
    tmp_path.replace(path)

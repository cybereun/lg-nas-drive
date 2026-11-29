"""Default constants and LG NAS NC5 (N2R5DD2) hardware presets."""

from pathlib import Path
import os

APP_NAME = "LG NAS Drive"
APP_DISPLAY_NAME = "LG NAS Drive (NC5)"
APP_ID = "LGNasDrive"
APP_VERSION = "1.1.0"
SINGLE_INSTANCE_KEY = "LGNasDrive_NC5_SingleInstance_v1"

# Default LG NAS NC5 (N2R5DD2) generic presets
DEFAULT_MODEL_NAME = "LG NAS NC5 (N2R5DD2)"
DEFAULT_LAN_IP = "192.168.0.100"
DEFAULT_MAC_ADDRESS = ""
DEFAULT_FTP_PORT = 21
DEFAULT_SFTP_PORT = 2020
DEFAULT_ADMIN_PORT = 8000
DEFAULT_HTTP_PORT = 80
DEFAULT_SMB_PORT = 445

# Supported connection protocols
PROTOCOL_FTP = "ftp"
PROTOCOL_SFTP = "sftp"
PROTOCOL_SMB = "smb"

PROTOCOL_LABELS = {
    PROTOCOL_FTP: "FTP 가상 드라이브 (추천 · 내부/외부 겸용 · 고속)",
    PROTOCOL_SFTP: "SFTP 가상 드라이브 (암호화 · 2020포트)",
    PROTOCOL_SMB: "Windows SMB 공유 (내부망 전용 · SMB 1.0 필요)",
}

# App data directories
APPDATA_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / APP_ID
LOCALAPPDATA_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / APP_ID
CONFIG_FILE = APPDATA_DIR / "config.json"
LOG_DIR = LOCALAPPDATA_DIR / "logs"
VFS_CACHE_DIR = LOCALAPPDATA_DIR / "vfs_cache"

# Registry startup key
RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_REG_VALUE = "LGNasDrive"

# WinFsp install detection paths
WINFSP_DLL_CANDIDATES = [
    Path(r"C:\Program Files (x86)\WinFsp\bin\winfsp-x64.dll"),
    Path(r"C:\Program Files\WinFsp\bin\winfsp-x64.dll"),
    Path(r"C:\Program Files (x86)\WinFsp\bin\winfsp-x86.dll"),
]

ALL_DRIVE_LETTERS = [chr(c) for c in range(ord("Z"), ord("D") - 1, -1)]

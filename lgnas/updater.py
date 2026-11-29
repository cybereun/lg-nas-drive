"""GitHub Releases auto-updater: checks latest release, downloads Setup.exe, and runs silent upgrade."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import urllib.request
from typing import Callable

from .constants import APP_VERSION

GITHUB_OWNER = "cybereun"
GITHUB_REPO = "lg-nas-drive"
LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases"
_UPDATE_DIR = Path(tempfile.gettempdir()) / "LGNasDrive_Update"
_ATTEMPT_FILE = _UPDATE_DIR / "last_attempt.json"


def record_update_attempt(target_version: str) -> None:
    """Persist last attempted version + timestamp to prevent infinite update loops."""
    try:
        _UPDATE_DIR.mkdir(parents=True, exist_ok=True)
        payload = {"version": target_version, "timestamp": time.time()}
        _ATTEMPT_FILE.write_text(json.dumps(payload), encoding="utf-8")
    except Exception:
        pass


def has_recent_update_attempt(target_version: str, cooldown_sec: int = 600) -> bool:
    """Return True if an automatic upgrade to target_version was already attempted recently."""
    try:
        if not _ATTEMPT_FILE.is_file():
            return False
        data = json.loads(_ATTEMPT_FILE.read_text(encoding="utf-8"))
        if str(data.get("version", "")) != str(target_version):
            return False
        elapsed = time.time() - float(data.get("timestamp", 0))
        return 0 <= elapsed < cooldown_sec
    except Exception:
        return False


def clear_update_attempt() -> None:
    try:
        _ATTEMPT_FILE.unlink(missing_ok=True)
    except Exception:
        pass


@dataclass
class ReleaseInfo:
    version: str
    tag_name: str
    title: str
    notes: str
    html_url: str
    asset_name: str
    download_url: str
    asset_size: int = 0


def parse_version(ver: str) -> tuple[int, ...]:
    """Parse a semantic version string like 'v1.0.2' or '1.0.2' into an integer tuple."""
    nums = re.findall(r"\d+", ver or "")
    if not nums:
        return (0,)
    return tuple(int(n) for n in nums[:4])


def is_newer_version(remote_version: str, current_version: str = APP_VERSION) -> bool:
    """Return True if remote_version is strictly newer than current_version."""
    r = parse_version(remote_version)
    c = parse_version(current_version)
    max_len = max(len(r), len(c))
    r_pad = r + (0,) * (max_len - len(r))
    c_pad = c + (0,) * (max_len - len(c))
    return r_pad > c_pad


def check_for_update(
    current_version: str = APP_VERSION,
    timeout: float = 8.0,
) -> tuple[bool, ReleaseInfo | None, str]:
    """Query GitHub latest release API.

    Returns:
        (has_update, release_info_or_none, status_message)
    """
    req = urllib.request.Request(
        LATEST_RELEASE_API,
        headers={
            "User-Agent": f"LGNasDrive/{current_version}",
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        return False, None, f"업데이트 확인 실패: {exc}"

    tag = str(data.get("tag_name") or "").strip()
    if not tag:
        return False, None, "릴리즈 버전 정보를 찾을 수 없습니다."

    version = tag.lstrip("vV")
    assets = data.get("assets") or []
    setup_asset = None
    for asset in assets:
        name = str(asset.get("name") or "")
        if name.lower().endswith(".exe") and "setup" in name.lower():
            setup_asset = asset
            break
    if not setup_asset:
        for asset in assets:
            if str(asset.get("name") or "").lower().endswith(".exe"):
                setup_asset = asset
                break

    if not setup_asset:
        return False, None, f"최신 릴리즈({tag})에 설치 파일(.exe)이 아직 없습니다."

    info = ReleaseInfo(
        version=version,
        tag_name=tag,
        title=str(data.get("name") or f"LG NAS Drive {tag}"),
        notes=str(data.get("body") or "").strip(),
        html_url=str(data.get("html_url") or RELEASES_PAGE_URL),
        asset_name=str(setup_asset.get("name") or "LG_NAS_Drive_Setup.exe"),
        download_url=str(setup_asset.get("browser_download_url") or ""),
        asset_size=int(setup_asset.get("size") or 0),
    )

    if is_newer_version(version, current_version):
        return True, info, f"새 버전 v{version} 이(가) 출시되었습니다! (현재 v{current_version})"

    return False, info, f"최신 버전을 사용 중입니다 (v{current_version})."


def download_installer(
    release: ReleaseInfo,
    progress_cb: Callable[[int, int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    timeout: float = 30.0,
) -> Path:
    """Download the release Setup.exe into a clean temporary directory."""
    if not release.download_url:
        raise ValueError("다운로드 URL이 비어 있습니다.")

    update_dir = Path(tempfile.gettempdir()) / "LGNasDrive_Update"
    update_dir.mkdir(parents=True, exist_ok=True)
    safe_ver = re.sub(r"[^0-9A-Za-z._-]", "", release.version or "latest")
    target = update_dir / f"LG_NAS_Drive_Setup_{safe_ver}.exe"
    tmp_target = target.with_suffix(".part")

    req = urllib.request.Request(
        release.download_url,
        headers={"User-Agent": f"LGNasDrive/{APP_VERSION}"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        total = int(resp.headers.get("Content-Length") or release.asset_size or 0)
        downloaded = 0
        with tmp_target.open("wb") as out:
            while True:
                if cancel_check and cancel_check():
                    raise InterruptedError("업데이트 다운로드가 취소되었습니다.")
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                downloaded += len(chunk)
                if progress_cb:
                    progress_cb(downloaded, total)

    if tmp_target.stat().st_size < 1024 * 1024:
        tmp_target.unlink(missing_ok=True)
        raise RuntimeError("다운로드된 설치 파일 크기가 비정상적입니다.")

    if target.exists():
        try:
            target.unlink()
        except OSError:
            pass
    tmp_target.replace(target)
    return target


def navigate_explorer_away_from_drives(drive_letters: list[str]) -> None:
    """Gracefully navigate any Explorer windows viewing mounted drives back to 'This PC'.

    Prevents Windows Explorer from showing the red 'W:\\ is unavailable' popup
    when drives are unmounted during disconnect or auto-update.
    """
    clean_letters = [l.strip().upper().rstrip(":") for l in drive_letters if l and l.strip()]
    if not clean_letters:
        return
    pattern = "|".join(f"^file:///{l}:" for l in clean_letters)
    ps_script = (
        "$sh = New-Object -ComObject Shell.Application; "
        f"foreach ($w in @($sh.Windows())) {{ "
        f"try {{ if ($w.LocationURL -match '{pattern}') {{ $w.Navigate('shell:MyComputerFolder') }} }} catch {{}} }}"
    )
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
            capture_output=True,
            timeout=3.5,
            creationflags=creationflags,
        )
    except Exception:
        pass


def launch_silent_upgrade(installer_path: Path, wait_pid: int | None = None) -> tuple[bool, str]:
    """Launch a detached helper that waits for LGNasDrive.exe to exit fully, then runs Setup.exe.

    Eliminates Inno Setup RestartManager 'file in use' errors during auto-upgrade.
    """
    if not installer_path.is_file():
        return False, "다운로드된 설치 파일을 찾을 수 없습니다."

    _UPDATE_DIR.mkdir(parents=True, exist_ok=True)
    log_path = _UPDATE_DIR / "install.log"
    helper_ps1 = _UPDATE_DIR / "run_upgrade.ps1"
    pid_val = int(wait_pid or os.getpid())

    inst_escaped = str(installer_path).replace("'", "''")
    log_escaped = str(log_path).replace("'", "''")
    args_str = f'/SILENT /NORESTART /RELAUNCH=1 /LOG="{log_escaped}"'
    args_escaped = args_str.replace("'", "''")

    script_body = (
        f"$targetPid = {pid_val}\n"
        "$deadline = (Get-Date).AddSeconds(8)\n"
        "while ((Get-Date) -lt $deadline) {\n"
        "  $alive = Get-Process -Id $targetPid -ErrorAction SilentlyContinue\n"
        "  if (-not $alive) { break }\n"
        "  Start-Sleep -Milliseconds 150\n"
        "}\n"
        "Start-Sleep -Milliseconds 350\n"
        f"Start-Process -FilePath '{inst_escaped}' -ArgumentList '{args_escaped}' -Verb RunAs\n"
    )
    helper_ps1.write_text(script_body, encoding="utf-8")

    creationflags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0)
        | getattr(subprocess, "DETACHED_PROCESS", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    )
    try:
        subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-WindowStyle",
                "Hidden",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(helper_ps1),
            ],
            creationflags=creationflags,
            close_fds=True,
        )
        return True, "업데이트 설치를 시작합니다."
    except Exception as exc:
        return False, f"업데이트 실행 실패: {exc}"

"""Virtual drive mount manager (WinFsp + rclone VFS) and Native SMB fallback with auto-switch."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from typing import Callable

from .config import DriveMapping, NasSettings
from .constants import (
    DEFAULT_FTP_PORT,
    DEFAULT_SFTP_PORT,
    PROTOCOL_FTP,
    PROTOCOL_SFTP,
    PROTOCOL_SMB,
    VFS_CACHE_DIR,
)
from .network import (
    RouteResult,
    detect_network_route,
    get_used_drive_letters,
    is_winfsp_installed,
)


@dataclass
class MountState:
    """Live runtime state of a single configured drive."""

    drive_id: str
    drive_letter: str
    remote_path: str
    volume_name: str
    protocol: str
    status: str = "disconnected"  # disconnected, connecting, connected, error
    active_mode: str = ""  # lan, wan, ""
    active_host: str = ""
    active_port: int = 0
    message: str = "대기 중"
    rc_port: int = 0
    process: subprocess.Popen | None = None
    logs: deque[str] = field(default_factory=lambda: deque(maxlen=80))


def find_rclone_binary() -> Path | None:
    """Locate bundled or installed rclone.exe."""
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.extend([exe_dir / "vendor" / "rclone.exe", exe_dir / "rclone.exe"])
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "vendor" / "rclone.exe")

    project_root = Path(__file__).resolve().parent.parent
    candidates.extend(
        [
            project_root / "vendor" / "rclone.exe",
            project_root / "rclone.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "LGNasDriveBuild" / "vendor" / "rclone.exe",
        ]
    )

    for cand in candidates:
        if cand.is_file():
            return cand

    which = shutil.which("rclone")
    if which:
        return Path(which)
    return None


def find_winfsp_installer() -> Path | None:
    """Locate bundled WinFsp MSI installer if available for one-click repair."""
    search_dirs: list[Path] = []
    if getattr(sys, "frozen", False):
        search_dirs.append(Path(sys.executable).resolve().parent / "vendor")
    project_root = Path(__file__).resolve().parent.parent
    search_dirs.extend(
        [
            project_root / "vendor",
            Path(os.environ.get("LOCALAPPDATA", "")) / "LGNasDriveBuild" / "vendor",
        ]
    )
    for folder in search_dirs:
        if folder.is_dir():
            for msi in sorted(folder.glob("winfsp-*.msi"), reverse=True):
                return msi
    return None


def _pick_free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def obscure_rclone_password(rclone_exe: Path, plain_password: str) -> str:
    """Obscure password using rclone via stdin (never leaks password to process argv)."""
    if not plain_password:
        return ""
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        [str(rclone_exe), "obscure", "-"],
        input=plain_password.encode("utf-8"),
        capture_output=True,
        timeout=8,
        creationflags=creationflags,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"rclone 암호 난독화 실패: {proc.stderr.decode(errors='replace')}")
    return proc.stdout.decode("utf-8").strip()


def _sanitize_network_volname(label: str, fallback: str = "LG_NAS_NC5") -> str:
    """Create a Windows-safe UNC share name for WinFsp --network-mode."""
    cleaned = re.sub(r'[\\/:*?"<>|()\[\]]+', " ", (label or "").strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip("_")
    if not cleaned:
        cleaned = fallback
    return f"\\\\lgnas\\{cleaned[:32]}"


def build_rclone_env_and_args(
    rclone_exe: Path,
    mapping: DriveMapping,
    settings: NasSettings,
    route: RouteResult,
    obscured_password: str,
    rc_port: int,
) -> tuple[list[str], dict[str, str]]:
    """Construct Explorer-safe, HDD-friendly rclone mount command and env vars."""
    letter = mapping.normalized_letter()
    remote_path = mapping.normalized_remote_path().lstrip("/")
    target = f"lgnas:{remote_path}" if remote_path else "lgnas:"
    mount_point = f"{letter}:"
    raw_volname = (mapping.volume_name or f"LG NAS ({letter})").strip()
    volname = (
        _sanitize_network_volname(raw_volname, fallback=f"LG_NAS_{letter}")
        if mapping.network_mode
        else raw_volname
    )
    cache_dir = VFS_CACHE_DIR / mapping.id
    cache_dir.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    # Prevent reading/writing any external rclone.conf file
    env["RCLONE_CONFIG"] = "NUL"

    if mapping.protocol == PROTOCOL_SFTP:
        env["RCLONE_CONFIG_LGNAS_TYPE"] = "sftp"
        env["RCLONE_CONFIG_LGNAS_HOST"] = route.host
        env["RCLONE_CONFIG_LGNAS_PORT"] = str(route.port or settings.sftp_port or DEFAULT_SFTP_PORT)
        env["RCLONE_CONFIG_LGNAS_USER"] = settings.username
        env["RCLONE_CONFIG_LGNAS_PASS"] = obscured_password
        # LG NAS NC5 runs OpenSSH 5.5p1: enable legacy compatible algorithms explicitly
        env["RCLONE_CONFIG_LGNAS_KEY_EXCHANGE"] = (
            "diffie-hellman-group14-sha1,diffie-hellman-group-exchange-sha256"
        )
        env["RCLONE_CONFIG_LGNAS_CIPHERS"] = "aes128-ctr,aes192-ctr,aes256-ctr"
        env["RCLONE_CONFIG_LGNAS_MACS"] = "hmac-sha1"
        env["RCLONE_CONFIG_LGNAS_SKIP_LINKS"] = "true"
        env["RCLONE_CONFIG_LGNAS_MD5SUM_COMMAND"] = "none"
        env["RCLONE_CONFIG_LGNAS_SHA1SUM_COMMAND"] = "none"
        env["RCLONE_CONFIG_LGNAS_IDLE_TIMEOUT"] = "30s"
    else:
        # Default: FTP with concurrency=0 (unlimited) to prevent rclone's FTP semaphore deadlock
        safe_concurrency = max(0, min(16, int(settings.ftp_concurrency or 0)))
        env["RCLONE_CONFIG_LGNAS_TYPE"] = "ftp"
        env["RCLONE_CONFIG_LGNAS_HOST"] = route.host
        env["RCLONE_CONFIG_LGNAS_PORT"] = str(route.port or settings.ftp_port or DEFAULT_FTP_PORT)
        env["RCLONE_CONFIG_LGNAS_USER"] = settings.username
        env["RCLONE_CONFIG_LGNAS_PASS"] = obscured_password
        env["RCLONE_CONFIG_LGNAS_EXPLICIT_TLS"] = "false"
        env["RCLONE_CONFIG_LGNAS_CONCURRENCY"] = str(safe_concurrency)
        env["RCLONE_CONFIG_LGNAS_IDLE_TIMEOUT"] = "30s"
        env["RCLONE_CONFIG_LGNAS_CLOSE_TIMEOUT"] = "3s"
        env["RCLONE_CONFIG_LGNAS_SHUT_TIMEOUT"] = "3s"
        env["RCLONE_CONFIG_LGNAS_NO_CHECK_UPLOAD"] = "true"
        # IMPORTANT (v1.2.2): Keep force_list_hidden=false so rclone uses RFC 3659 MLSD!
        # Enabling force_list_hidden=true forces legacy 'LIST -a <path>', where ProFTPD
        # interprets square brackets '[...]' in folder names (e.g. '[1998]Movie') as shell
        # wildcard globs and returns 0 files (empty folder / WinError 1117)!
        env["RCLONE_CONFIG_LGNAS_FORCE_LIST_HIDDEN"] = "false"
        if route.mode == "wan" and settings.ftp_disable_epsv_on_wan:
            env["RCLONE_CONFIG_LGNAS_DISABLE_EPSV"] = "true"

    cache_mode = (settings.vfs_cache_mode or "full").lower()
    if cache_mode not in ("writes", "full", "minimal"):
        cache_mode = "full"

    args = [
        str(rclone_exe),
        "mount",
        target,
        mount_point,
        "--config",
        "NUL",
        "--vfs-cache-mode",
        cache_mode,
        "--vfs-cache-max-age",
        f"{max(5, int(settings.vfs_cache_max_age_min or 30))}m",
        "--vfs-cache-max-size",
        f"{max(1, int(settings.vfs_cache_max_size_gb or 2))}G",
        "--vfs-write-back",
        "5s",
        "--vfs-cache-poll-interval",
        "1m",
        "--transfers",
        "2",
        "--vfs-read-chunk-size",
        "2M",
        "--vfs-read-chunk-size-limit",
        "16M",
        "--vfs-read-chunk-streams",
        "0",
        "--vfs-fast-fingerprint",
        "--no-checksum",
        "--dir-cache-time",
        "5m",
        "--attr-timeout",
        "1s",
        "--poll-interval",
        "0",
        "--contimeout",
        "5s",
        "--timeout",
        "15s",
        "--retries",
        "2",
        "--low-level-retries",
        "3",
        "--cache-dir",
        str(cache_dir),
        "--volname",
        volname,
        "--rc",
        "--rc-addr",
        f"127.0.0.1:{rc_port}",
        "--rc-no-auth",
        "--log-level",
        "NOTICE",
    ]
    if mapping.network_mode:
        args.append("--network-mode")

    return args, env


class MountManager:
    """Manages all LG NAS drives, background monitoring, and automatic LAN/WAN switching."""

    def __init__(
        self,
        settings: NasSettings,
        on_state_changed: Callable[[], None] | None = None,
        on_log: Callable[[str], None] | None = None,
        on_notify: Callable[[str, str], None] | None = None,
    ) -> None:
        self.settings = settings
        self._on_state_changed = on_state_changed
        self._on_log = on_log
        self._on_notify = on_notify

        self._lock = threading.RLock()
        self._states: dict[str, MountState] = {}
        self._global_logs: deque[str] = deque(maxlen=400)
        self._active_network_mode: str = "offline"
        self._lan_miss_streak: int = 0
        self._stop_event = threading.Event()
        self._watchdog_thread: threading.Thread | None = None
        self._sync_states_from_settings()

    def _emit_state(self) -> None:
        if self._on_state_changed:
            try:
                self._on_state_changed()
            except Exception:
                pass

    def log(self, message: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        line = f"[{stamp}] {message}"
        with self._lock:
            self._global_logs.append(line)
        if self._on_log:
            try:
                self._on_log(line)
            except Exception:
                pass

    def _notify(self, title: str, message: str) -> None:
        if self.settings.show_notifications and self._on_notify:
            try:
                self._on_notify(title, message)
            except Exception:
                pass

    def get_logs(self) -> list[str]:
        with self._lock:
            return list(self._global_logs)

    def update_settings(self, settings: NasSettings) -> None:
        with self._lock:
            self.settings = settings
            self._sync_states_from_settings()
        self._emit_state()

    def _sync_states_from_settings(self) -> None:
        valid_ids = {d.id for d in self.settings.drives}
        for drive in self.settings.drives:
            if drive.id not in self._states:
                self._states[drive.id] = MountState(
                    drive_id=drive.id,
                    drive_letter=drive.normalized_letter(),
                    remote_path=drive.normalized_remote_path(),
                    volume_name=drive.volume_name,
                    protocol=drive.protocol,
                )
            else:
                st = self._states[drive.id]
                st.drive_letter = drive.normalized_letter()
                st.remote_path = drive.normalized_remote_path()
                st.volume_name = drive.volume_name
                st.protocol = drive.protocol
        # Keep removed drives only if still mounted so they can be unmounted cleanly
        for stale_id in list(self._states.keys()):
            if stale_id not in valid_ids and self._states[stale_id].status != "connected":
                del self._states[stale_id]

    def get_drive_state(self, drive_id: str) -> MountState | None:
        with self._lock:
            return self._states.get(drive_id)

    def get_all_states(self) -> list[MountState]:
        with self._lock:
            ordered: list[MountState] = []
            for d in self.settings.drives:
                st = self._states.get(d.id)
                if st:
                    ordered.append(st)
            return ordered

    def get_active_network_mode(self) -> str:
        with self._lock:
            return self._active_network_mode

    def is_any_connected(self) -> bool:
        with self._lock:
            return any(s.status == "connected" for s in self._states.values())

    def mount_drive(self, drive_id: str) -> tuple[bool, str]:
        """Mount a single drive mapping asynchronously-safe (call from worker thread)."""
        with self._lock:
            mapping = next((d for d in self.settings.drives if d.id == drive_id), None)
            if not mapping:
                return False, "드라이브 설정을 찾을 수 없습니다."
            state = self._states[drive_id]
            if state.status == "connected":
                return True, f"{mapping.normalized_letter()}: 드라이브가 이미 연결되어 있습니다."
            if state.status == "connecting":
                return False, f"{mapping.normalized_letter()}: 연결 진행 중입니다."

            state.status = "connecting"
            state.message = "네트워크 경로 탐색 중..."
            self._emit_state()

        if not self.settings.username:
            return self._fail_drive(drive_id, "LG NAS 아이디를 [연결 설정]에서 먼저 입력해 주세요.")

        letter = mapping.normalized_letter()
        if letter in get_used_drive_letters():
            # Could be our stale mount or another Windows drive
            return self._fail_drive(
                drive_id,
                f"{letter}: 드라이브 문자가 이미 사용 중입니다. 다른 문자를 선택하거나 기존 연결을 해제하세요.",
            )

        route = detect_network_route(self.settings, mapping.protocol)
        if route.mode == "offline":
            return self._fail_drive(drive_id, route.reason)

        with self._lock:
            self._active_network_mode = route.mode
            self._states[drive_id].active_mode = route.mode
            self._states[drive_id].active_host = route.host
            self._states[drive_id].active_port = route.port
            self._states[drive_id].message = f"{route.mode_label} 연결 중..."
            self._emit_state()

        self.log(f"[{letter}:] {route.mode_label} ({mapping.protocol.upper()}) 마운트 시작 -> {mapping.normalized_remote_path()}")

        if mapping.protocol == PROTOCOL_SMB:
            return self._mount_smb(mapping, route)
        return self._mount_rclone(mapping, route)

    def _fail_drive(self, drive_id: str, message: str) -> tuple[bool, str]:
        with self._lock:
            st = self._states.get(drive_id)
            if st:
                st.status = "error"
                st.message = message
                letter = st.drive_letter
            else:
                letter = "?"
        self.log(f"[{letter}:] 오류 - {message}")
        self._emit_state()
        return False, message

    def _mount_smb(self, mapping: DriveMapping, route: RouteResult) -> tuple[bool, str]:
        letter = mapping.normalized_letter()
        share_path = mapping.normalized_remote_path().strip("/")
        if not share_path:
            return self._fail_drive(
                mapping.id,
                "SMB 방식은 최상위 '/' 대신 공유 폴더 이름(예: /service)을 지정해야 합니다.",
            )
        unc = f"\\\\{route.host}\\{share_path.replace('/', '\\')}"
        password = self.settings.get_password()
        try:
            import win32wnet

            nr = win32wnet.NETRESOURCE()
            nr.dwType = 1  # RESOURCETYPE_DISK
            nr.lpLocalName = f"{letter}:"
            nr.lpRemoteName = unc
            win32wnet.WNetAddConnection2(nr, password, self.settings.username, 0)
        except Exception as exc:
            return self._fail_drive(
                mapping.id,
                f"SMB 연결 실패 ({unc}): {exc} — Windows SMB 1.0 활성화 또는 FTP 모드를 권장합니다.",
            )

        with self._lock:
            st = self._states[mapping.id]
            st.status = "connected"
            st.message = f"{route.mode_label} SMB 연결됨"
            st.process = None
        self.log(f"[{letter}:] SMB 마운트 완료 ({unc})")
        self._emit_state()
        self._notify("드라이브 연결 완료", f"{letter}: ({mapping.volume_name}) 연결되었습니다.")
        return True, f"{letter}: 드라이브 연결 완료"

    def _mount_rclone(self, mapping: DriveMapping, route: RouteResult) -> tuple[bool, str]:
        letter = mapping.normalized_letter()
        winfsp_ok, winfsp_msg = is_winfsp_installed()
        if not winfsp_ok:
            return self._fail_drive(mapping.id, winfsp_msg)

        rclone_exe = find_rclone_binary()
        if not rclone_exe:
            return self._fail_drive(mapping.id, "rclone.exe 엔진을 찾을 수 없습니다.")

        try:
            obscured = obscure_rclone_password(rclone_exe, self.settings.get_password())
        except Exception as exc:
            return self._fail_drive(mapping.id, str(exc))

        rc_port = _pick_free_local_port()
        args, env = build_rclone_env_and_args(
            rclone_exe=rclone_exe,
            mapping=mapping,
            settings=self.settings,
            route=route,
            obscured_password=obscured,
            rc_port=rc_port,
        )

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.Popen(
                args,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )
        except Exception as exc:
            return self._fail_drive(mapping.id, f"마운트 프로세스 시작 실패: {exc}")

        with self._lock:
            st = self._states[mapping.id]
            st.process = proc
            st.rc_port = rc_port
            st.logs.clear()

        # Stream rclone logs in background thread
        reader = threading.Thread(
            target=self._read_process_output,
            args=(mapping.id, letter, proc),
            daemon=True,
        )
        reader.start()

        # Wait up to 12 seconds for drive letter to become visible in Windows Explorer
        drive_root = Path(f"{letter}:\\")
        deadline = time.time() + 12.0
        mounted = False
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            if letter in get_used_drive_letters() and drive_root.exists():
                mounted = True
                break
            time.sleep(0.25)

        if not mounted:
            # Grab diagnostic tail from rclone output
            self._terminate_rclone_process(proc, rc_port)
            with self._lock:
                tail = " | ".join(list(self._states[mapping.id].logs)[-3:])
            hint = tail or "아이디/비밀번호 또는 포트포워딩 상태를 확인해 주세요."
            return self._fail_drive(mapping.id, f"마운트 실패: {hint}")

        with self._lock:
            st = self._states[mapping.id]
            st.status = "connected"
            st.message = f"{route.mode_label} · {mapping.protocol.upper()} 연결됨"
        self.log(f"[{letter}:] 마운트 성공! 탐색기에서 {letter}:\\ 사용 가능 ({route.mode_label})")
        self._emit_state()
        self._notify("LG NAS 드라이브 연결됨", f"{letter}: ({mapping.volume_name}) · {route.mode_label}")
        return True, f"{letter}: 드라이브 연결 완료"

    def _read_process_output(self, drive_id: str, letter: str, proc: subprocess.Popen) -> None:
        if not proc.stdout:
            return
        try:
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                with self._lock:
                    st = self._states.get(drive_id)
                    if st:
                        st.logs.append(line)
                if "ERROR" in line or "Failed" in line or "CRITICAL" in line:
                    self.log(f"[{letter}: rclone] {line}")
        except Exception:
            pass

    def _terminate_rclone_process(self, proc: subprocess.Popen | None, rc_port: int) -> None:
        if proc is None:
            return
        if proc.poll() is not None:
            return

        # 1) Graceful unmount via local rclone RC API (flushes VFS cache cleanly!)
        if rc_port:
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{rc_port}/core/quit",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=3.0):
                    pass
                proc.wait(timeout=8.0)
                return
            except Exception:
                pass

        # 2) Fallback: terminate / kill
        try:
            proc.terminate()
            proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def unmount_drive(self, drive_id: str) -> tuple[bool, str]:
        """Safely unmount a single drive."""
        with self._lock:
            st = self._states.get(drive_id)
            if not st:
                return True, "이미 해제됨"
            letter = st.drive_letter
            protocol = st.protocol
            proc = st.process
            rc_port = st.rc_port
            st.process = None
            st.rc_port = 0

        if protocol == PROTOCOL_SMB:
            try:
                import win32wnet

                win32wnet.WNetCancelConnection2(f"{letter}:", 0, True)
            except Exception:
                pass
        else:
            from .updater import navigate_explorer_away_from_drives

            navigate_explorer_away_from_drives([letter])
            self._terminate_rclone_process(proc, rc_port)

        with self._lock:
            st = self._states.get(drive_id)
            if st:
                st.status = "disconnected"
                st.active_mode = ""
                st.active_host = ""
                st.message = "연결 해제됨"
        self.log(f"[{letter}:] 드라이브 안전 해제 완료")
        self._emit_state()
        return True, f"{letter}: 드라이브 해제 완료"

    def mount_all_enabled(self) -> None:
        """Mount all enabled auto-mount drives."""
        with self._lock:
            targets = [d.id for d in self.settings.drives if d.enabled and d.auto_mount]
        for drive_id in targets:
            self.mount_drive(drive_id)

    def unmount_all(self) -> None:
        """Safely unmount every currently mounted drive."""
        with self._lock:
            ids = list(self._states.keys())
        for drive_id in ids:
            st = self.get_drive_state(drive_id)
            if st and st.status in ("connected", "connecting"):
                self.unmount_drive(drive_id)

    def reconnect_all(self) -> None:
        """Unmount and re-mount all enabled drives (re-evaluating LAN/WAN)."""
        self.log("전체 드라이브 재연결을 시작합니다...")
        self.unmount_all()
        time.sleep(0.5)
        self.mount_all_enabled()

    def refresh_dir_caches(self) -> tuple[bool, str]:
        """Flush in-memory VFS directory cache across all mounted drives via RC API."""
        refreshed = 0
        with self._lock:
            targets = [
                (st.drive_letter, st.rc_port)
                for st in self._states.values()
                if st.status == "connected" and st.rc_port
            ]
        for letter, rc_port in targets:
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{rc_port}/vfs/forget",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=2.5):
                    refreshed += 1
                    self.log(f"[{letter}:] 폴더 목록 캐시 새로고침 완료")
            except Exception as exc:
                self.log(f"[{letter}:] 캐시 새로고침 실패: {exc}")
        if refreshed:
            return True, f"{refreshed}개 드라이브의 폴더 목록 캐시를 새로고침했습니다."
        return False, "연결된 가상 드라이브가 없습니다."

    def clear_vfs_cache(self) -> tuple[bool, str]:
        """Clear local VFS cache directory when all drives are disconnected."""
        if self.is_any_connected():
            return False, "먼저 연결된 모든 드라이브를 해제한 뒤 캐시를 정리해 주세요."
        try:
            if VFS_CACHE_DIR.exists():
                shutil.rmtree(VFS_CACHE_DIR, ignore_errors=True)
            VFS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            self.log("로컬 VFS 임시 캐시를 모두 비웠습니다.")
            return True, "로컬 임시 캐시를 정리했습니다."
        except Exception as exc:
            return False, f"캐시 정리 실패: {exc}"

    def start_watchdog(self) -> None:
        """Start background watchdog for crash recovery and automatic LAN/WAN switching."""
        if self._watchdog_thread and self._watchdog_thread.is_alive():
            return
        self._stop_event.clear()
        self._watchdog_thread = threading.Thread(
            target=self._watchdog_loop,
            name="LGNasWatchdog",
            daemon=True,
        )
        self._watchdog_thread.start()

    def stop_watchdog(self) -> None:
        self._stop_event.set()

    def _watchdog_loop(self) -> None:
        while not self._stop_event.wait(15.0):
            try:
                self._watchdog_tick()
            except Exception as exc:
                self.log(f"감시 스레드 예외: {exc}")

    def _watchdog_tick(self) -> None:
        if not self.settings.username:
            return

        # 1) Detect unexpected process exit for mounted drives
        crashed_ids: list[str] = []
        connected_rclone_ids: list[str] = []
        with self._lock:
            for d in self.settings.drives:
                st = self._states.get(d.id)
                if not st:
                    continue
                if st.status == "connected" and st.protocol != PROTOCOL_SMB:
                    if st.process is not None and st.process.poll() is not None:
                        st.status = "error"
                        st.message = "연결 끊김 감지 · 자동 재연결 대기"
                        crashed_ids.append(d.id)
                    else:
                        connected_rclone_ids.append(d.id)

        if crashed_ids:
            self._emit_state()
            if self.settings.auto_reconnect:
                self.log("드라이브 프로세스 종료 감지 -> 자동 재연결 시도")
                for cid in crashed_ids:
                    self.mount_drive(cid)
            return

        # 2) Auto-switch LAN <-> WAN if enabled and drives are connected
        if not (
            self.settings.auto_switch_network
            and self.settings.prefer_mode == "auto"
            and self.settings.wan_host.strip()
            and connected_rclone_ids
        ):
            return

        # Inspect primary FTP route
        current_modes = {
            self._states[did].active_mode
            for did in connected_rclone_ids
            if did in self._states and self._states[did].active_mode
        }
        if not current_modes:
            return

        route = detect_network_route(self.settings, PROTOCOL_FTP)
        if "wan" in current_modes and route.mode == "lan":
            self._lan_miss_streak = 0
            self.log(f"내부망({self.settings.lan_host}) 복귀 감지 -> 초고속 내부망으로 자동 전환합니다.")
            self._notify("내부망 자동 전환", "집 네트워크가 감지되어 고속 내부망으로 전환합니다.")
            self.reconnect_all()
        elif "lan" in current_modes and route.mode == "wan":
            self._lan_miss_streak += 1
            if self._lan_miss_streak >= 2:
                self._lan_miss_streak = 0
                self.log("외부 네트워크 이동 감지 -> 원격 외부망으로 자동 전환합니다.")
                self._notify("외부망 자동 전환", f"원격 환경이 감지되어 {route.host}(으)로 자동 전환합니다.")
                self.reconnect_all()
        else:
            self._lan_miss_streak = 0

    def shutdown(self) -> None:
        """Stop watchdog and safely unmount all drives before exiting app."""
        self.stop_watchdog()
        self.unmount_all()

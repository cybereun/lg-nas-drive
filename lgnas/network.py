"""Network probing, LAN/WAN auto-detection, WOL, FTP folder discovery, and diagnostics."""

from __future__ import annotations

from dataclasses import dataclass, field
import ftplib
import ipaddress
import re
import socket
import subprocess
import time
import winreg
from typing import Callable

from .constants import (
    DEFAULT_ADMIN_PORT,
    DEFAULT_FTP_PORT,
    DEFAULT_HTTP_PORT,
    DEFAULT_SFTP_PORT,
    DEFAULT_SMB_PORT,
    PROTOCOL_FTP,
    PROTOCOL_SFTP,
    PROTOCOL_SMB,
    WINFSP_DLL_CANDIDATES,
)
from .config import NasSettings


@dataclass
class RouteResult:
    """Resolved connection target after LAN/WAN auto-detection."""

    mode: str  # "lan", "wan", or "offline"
    host: str
    port: int
    latency_ms: float = 0.0
    reason: str = ""

    @property
    def mode_label(self) -> str:
        if self.mode == "lan":
            return f"내부망 ({self.host})"
        if self.mode == "wan":
            return f"외부망 ({self.host})"
        return "연결 불가 (오프라인)"


@dataclass
class DiagnosticItem:
    category: str
    name: str
    status: str  # "ok", "warn", "error", "info"
    detail: str


def probe_tcp(host: str, port: int, timeout: float = 1.2) -> tuple[bool, float, str]:
    """Check whether a TCP host:port accepts connections."""
    host = (host or "").strip()
    if not host:
        return False, 0.0, "주소가 비어 있습니다."
    start = time.perf_counter()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((host, int(port)))
        elapsed = (time.perf_counter() - start) * 1000.0
        return True, round(elapsed, 1), f"연결 가능 ({elapsed:.0f}ms)"
    except socket.timeout:
        return False, 0.0, "응답 시간 초과"
    except socket.gaierror:
        return False, 0.0, "도메인/IP를 해석할 수 없음"
    except OSError as exc:
        return False, 0.0, str(exc)
    finally:
        sock.close()


def get_port_for_protocol(settings: NasSettings, protocol: str) -> int:
    if protocol == PROTOCOL_SFTP:
        return int(settings.sftp_port or DEFAULT_SFTP_PORT)
    if protocol == PROTOCOL_SMB:
        return DEFAULT_SMB_PORT
    return int(settings.ftp_port or DEFAULT_FTP_PORT)


def detect_network_route(
    settings: NasSettings,
    protocol: str = PROTOCOL_FTP,
    lan_timeout: float = 0.9,
    wan_timeout: float = 2.0,
) -> RouteResult:
    """Determine whether to connect via LAN or WAN based on reachability & preference."""
    port = get_port_for_protocol(settings, protocol)
    lan_host = (settings.lan_host or "").strip()
    wan_host = (settings.wan_host or "").strip()
    prefer = (settings.prefer_mode or "auto").lower()

    # SMB is LAN-only unless user explicitly forces it
    if protocol == PROTOCOL_SMB:
        ok, ms, msg = probe_tcp(lan_host, DEFAULT_SMB_PORT, timeout=lan_timeout)
        if ok:
            return RouteResult("lan", lan_host, DEFAULT_SMB_PORT, ms, "내부망 SMB(445) 응답 확인")
        return RouteResult("offline", lan_host, DEFAULT_SMB_PORT, 0.0, f"내부망 SMB 연결 실패: {msg}")

    if prefer == "lan":
        ok, ms, msg = probe_tcp(lan_host, port, timeout=lan_timeout)
        if ok:
            return RouteResult("lan", lan_host, port, ms, "내부망 고정 모드")
        return RouteResult("offline", lan_host, port, 0.0, f"내부망 연결 실패: {msg}")

    if prefer == "wan":
        if not wan_host:
            return RouteResult("offline", "", port, 0.0, "외부 주소(DDNS/공인 IP)가 설정되지 않았습니다.")
        ok, ms, msg = probe_tcp(wan_host, port, timeout=wan_timeout)
        if ok:
            return RouteResult("wan", wan_host, port, ms, "외부망 고정 모드")
        return RouteResult("offline", wan_host, port, 0.0, f"외부망 연결 실패: {msg}")

    # Auto mode: always check fast LAN first, then fall back to WAN
    if lan_host:
        ok, ms, _ = probe_tcp(lan_host, port, timeout=lan_timeout)
        if ok:
            return RouteResult("lan", lan_host, port, ms, f"내부망({lan_host}:{port}) 고속 연결 감지")

    if wan_host:
        ok, ms, msg = probe_tcp(wan_host, port, timeout=wan_timeout)
        if ok:
            return RouteResult("wan", wan_host, port, ms, f"외부망({wan_host}:{port}) 원격 연결 감지")
        return RouteResult(
            "offline",
            wan_host,
            port,
            0.0,
            f"내부망({lan_host}) 및 외부망({wan_host}) 모두 응답 없음 ({msg})",
        )

    return RouteResult(
        "offline",
        lan_host,
        port,
        0.0,
        f"내부망({lan_host}:{port}) 응답 없음 · 외부 주소 미설정",
    )


def get_admin_web_url(settings: NasSettings) -> str:
    """Return best reachable LG NAS admin URL (LAN 8000 first, else WAN 8000)."""
    admin_port = int(settings.admin_port or DEFAULT_ADMIN_PORT)
    lan_host = (settings.lan_host or "").strip()
    wan_host = (settings.wan_host or "").strip()

    if lan_host:
        ok, _, _ = probe_tcp(lan_host, admin_port, timeout=0.8)
        if ok:
            return f"http://{lan_host}:{admin_port}"

    if wan_host:
        return f"http://{wan_host}:{admin_port}"

    return f"http://{lan_host or '192.168.0.100'}:{admin_port}"


def build_wol_packet(mac_address: str) -> bytes:
    """Build standard 102-byte Wake-on-LAN magic packet."""
    cleaned = re.sub(r"[^0-9A-Fa-f]", "", mac_address or "")
    if len(cleaned) != 12:
        raise ValueError("올바른 MAC 주소 형식이 아닙니다. (예: AA:BB:CC:DD:EE:FF)")
    mac_bytes = bytes.fromhex(cleaned)
    return b"\xff" * 6 + mac_bytes * 16


def send_wol(mac_address: str, lan_host: str = "192.168.0.100", port: int = 9) -> tuple[bool, str]:
    """Send Wake-on-LAN magic packet to global and local subnet broadcast addresses."""
    try:
        packet = build_wol_packet(mac_address)
    except ValueError as exc:
        return False, str(exc)

    targets = ["255.255.255.255"]
    try:
        # Derive /24 broadcast from LAN IP (e.g., 192.168.0.100 -> 192.168.0.255)
        net = ipaddress.ip_network(f"{lan_host}/24", strict=False)
        bcast = str(net.broadcast_address)
        if bcast not in targets:
            targets.append(bcast)
    except ValueError:
        pass

    sent_targets: list[str] = []
    last_err = ""
    for target in targets:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.sendto(packet, (target, port))
            sent_targets.append(target)
        except OSError as exc:
            last_err = str(exc)
        finally:
            sock.close()

    if sent_targets:
        return True, f"WOL 전원 켜기 신호를 전송했습니다 ({mac_address} → {', '.join(sent_targets)})."
    return False, f"WOL 전송 실패: {last_err}"


def test_ftp_login(
    host: str,
    port: int,
    username: str,
    password: str,
    timeout: float = 5.0,
) -> tuple[bool, str]:
    """Verify FTP credentials against the LG NAS."""
    if not host:
        return False, "NAS 주소가 비어 있습니다."
    if not username:
        return False, "사용자 아이디를 입력해 주세요."

    ftp = ftplib.FTP(encoding="utf-8")
    try:
        ftp.connect(host, int(port), timeout=timeout)
        ftp.login(username, password)
        try:
            ftp.sendcmd("OPTS UTF8 ON")
        except Exception:
            pass
        welcome = (ftp.getwelcome() or "").strip()
        ftp.quit()
        return True, f"FTP 로그인 성공 ({host}:{port}) · {welcome}"
    except ftplib.error_perm as exc:
        return False, f"아이디 또는 비밀번호가 올바르지 않습니다 ({exc})"
    except Exception as exc:
        return False, f"FTP 연결 실패: {exc}"
    finally:
        try:
            ftp.close()
        except Exception:
            pass


def list_ftp_folders(
    host: str,
    port: int,
    username: str,
    password: str,
    base_path: str = "/",
    timeout: float = 6.0,
) -> tuple[bool, list[str], str]:
    """Fetch subdirectories from LG NAS over FTP (UTF-8 + MLSD with LIST fallback)."""
    if not host or not username:
        return False, [], "NAS 주소와 계정을 먼저 입력해 주세요."

    clean_base = "/" + (base_path or "/").strip("/")
    if clean_base != "/":
        clean_base = clean_base.rstrip("/")

    ftp = ftplib.FTP(encoding="utf-8")
    folders: list[str] = []
    try:
        ftp.connect(host, int(port), timeout=timeout)
        ftp.login(username, password)
        try:
            ftp.sendcmd("OPTS UTF8 ON")
        except Exception:
            pass
        ftp.set_pasv(True)
        ftp.cwd(clean_base)

        try:
            for name, facts in ftp.mlsd():
                if name in (".", ".."):
                    continue
                ftype = str(facts.get("type", "")).lower()
                if ftype == "dir":
                    full = f"{clean_base.rstrip('/')}/{name}"
                    folders.append(full)
        except Exception:
            # Fallback to LIST parser if MLSD fails on a path
            lines: list[str] = []
            ftp.retrlines("LIST", lines.append)
            for line in lines:
                if line.startswith("d"):
                    parts = line.split(maxsplit=8)
                    if len(parts) >= 9 and parts[8] not in (".", ".."):
                        full = f"{clean_base.rstrip('/')}/{parts[8]}"
                        folders.append(full)

        ftp.quit()
        folders.sort(key=lambda p: p.lower())
        return True, folders, f"{len(folders)}개의 폴더를 불러왔습니다."
    except ftplib.error_perm as exc:
        return False, [], f"로그인 또는 폴더 접근 거부: {exc}"
    except Exception as exc:
        return False, [], f"폴더 목록 조회 실패: {exc}"
    finally:
        try:
            ftp.close()
        except Exception:
            pass


def list_smb_shares(host: str) -> tuple[bool, list[str], str]:
    """List SMB share names on LAN host using `net view`."""
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["net", "view", f"\\\\{host}"],
            capture_output=True,
            text=True,
            timeout=6,
            creationflags=creationflags,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            return False, [], f"SMB 공유 목록 조회 실패 (SMB 1.0 미활성화 가능): {err}"
        shares: list[str] = []
        in_table = False
        for line in proc.stdout.splitlines():
            if line.startswith("---"):
                in_table = True
                continue
            if not in_table:
                continue
            if not line.strip() or "명령을 잘" in line or "command completed" in line.lower():
                break
            parts = line.split()
            if len(parts) >= 2 and parts[1].lower() in ("disk", "디스크"):
                shares.append("/" + parts[0])
        return True, shares, f"SMB 공유 {len(shares)}개 발견"
    except Exception as exc:
        return False, [], f"SMB 조회 오류: {exc}"


def check_smb1_client_status() -> tuple[bool, str]:
    """Check whether Windows SMB 1.0 Client driver (mrxsmb10) is enabled without admin."""
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Services\mrxsmb10",
            0,
            winreg.KEY_READ,
        ) as key:
            start_val, _ = winreg.QueryValueEx(key, "Start")
            # 2=Auto, 3=Manual (enabled), 4=Disabled
            if start_val in (2, 3):
                return True, "Windows SMB 1.0 클라이언트 활성화됨"
            return False, "Windows SMB 1.0 클라이언트 비활성화됨 (가상 드라이브 FTP 모드에서는 불필요)"
    except FileNotFoundError:
        return False, "Windows SMB 1.0 클라이언트 미설치 (가상 드라이브 FTP 모드에서는 불필요)"
    except OSError as exc:
        return False, f"SMB 1.0 상태 확인 불가: {exc}"


def is_winfsp_installed() -> tuple[bool, str]:
    """Check if WinFsp kernel filesystem driver is installed on Windows."""
    for candidate in WINFSP_DLL_CANDIDATES:
        if candidate.exists():
            return True, f"WinFsp 설치됨 ({candidate})"
    # Also check registry fallback
    for reg_path in (
        r"SOFTWARE\WOW6432Node\WinFsp",
        r"SOFTWARE\WinFsp",
    ):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, reg_path, 0, winreg.KEY_READ) as key:
                install_dir, _ = winreg.QueryValueEx(key, "InstallDir")
                if install_dir:
                    return True, f"WinFsp 설치됨 ({install_dir})"
        except OSError:
            continue
    return False, "WinFsp 드라이버가 설치되어 있지 않습니다. (설치 파일로 자동 설치 가능)"


def get_used_drive_letters() -> set[str]:
    """Return set of currently occupied Windows drive letters (e.g. {'C', 'D', 'Y'})."""
    import ctypes

    bitmask = ctypes.windll.kernel32.GetLogicalDrives()
    used: set[str] = set()
    for i in range(26):
        if bitmask & (1 << i):
            used.add(chr(ord("A") + i))
    return used


def run_full_diagnostics(
    settings: NasSettings,
    rclone_path: str | None = None,
    progress_cb: Callable[[str], None] | None = None,
) -> list[DiagnosticItem]:
    """Run comprehensive LG NAS NC5 environment & network diagnostics."""
    results: list[DiagnosticItem] = []

    def report(msg: str) -> None:
        if progress_cb:
            progress_cb(msg)

    report("가상 드라이브 드라이버(WinFsp) 및 엔진 점검 중...")
    winfsp_ok, winfsp_msg = is_winfsp_installed()
    results.append(
        DiagnosticItem(
            "시스템 환경",
            "WinFsp 가상 드라이브 드라이버",
            "ok" if winfsp_ok else "error",
            winfsp_msg,
        )
    )

    results.append(
        DiagnosticItem(
            "시스템 환경",
            "rclone VFS 마운트 엔진",
            "ok" if rclone_path else "error",
            f"엔진 준비됨 ({rclone_path})" if rclone_path else "rclone.exe를 찾을 수 없습니다.",
        )
    )

    smb1_ok, smb1_msg = check_smb1_client_status()
    results.append(
        DiagnosticItem(
            "시스템 환경",
            "Windows SMB 1.0 클라이언트 (선택)",
            "ok" if smb1_ok else "info",
            smb1_msg,
        )
    )

    lan_host = (settings.lan_host or "").strip()
    if lan_host:
        lan_checks = [
            ("FTP 파일 전송", int(settings.ftp_port or DEFAULT_FTP_PORT)),
            ("SFTP/SSH 암호화", int(settings.sftp_port or DEFAULT_SFTP_PORT)),
            ("LG NAS 관리자 웹", int(settings.admin_port or DEFAULT_ADMIN_PORT)),
            ("SMB 구형 파일 공유", DEFAULT_SMB_PORT),
            ("HTTP 웹/WebDAV", DEFAULT_HTTP_PORT),
        ]
        for label, port in lan_checks:
            report(f"내부망 {lan_host}:{port} 점검 중...")
            ok, ms, msg = probe_tcp(lan_host, port, timeout=1.0)
            results.append(
                DiagnosticItem(
                    f"내부망 ({lan_host})",
                    f"{label} (TCP {port})",
                    "ok" if ok else "warn",
                    f"열림 · {ms:.0f}ms" if ok else f"응답 없음 ({msg})",
                )
            )

    wan_host = (settings.wan_host or "").strip()
    if wan_host:
        wan_checks = [
            ("원격 FTP", int(settings.ftp_port or DEFAULT_FTP_PORT)),
            ("원격 SFTP/SSH", int(settings.sftp_port or DEFAULT_SFTP_PORT)),
            ("원격 관리자 웹", int(settings.admin_port or DEFAULT_ADMIN_PORT)),
        ]
        for label, port in wan_checks:
            report(f"외부망 {wan_host}:{port} 점검 중...")
            ok, ms, msg = probe_tcp(wan_host, port, timeout=2.0)
            results.append(
                DiagnosticItem(
                    f"외부망 ({wan_host})",
                    f"{label} (TCP {port})",
                    "ok" if ok else "warn",
                    f"열림 · {ms:.0f}ms" if ok else f"응답 없음 ({msg})",
                )
            )
    else:
        results.append(
            DiagnosticItem(
                "외부망 (원격 접속)",
                "외부 주소 (DDNS / 공인 IP)",
                "info",
                "미설정 · 외부에서도 쓰려면 [연결 설정]에서 공유기 DDNS나 공인 IP를 입력하세요.",
            )
        )

    # Check FTP authentication if credentials provided
    if settings.username:
        route = detect_network_route(settings, PROTOCOL_FTP)
        if route.mode != "offline":
            report(f"FTP 계정 인증 테스트 중 ({route.host}:{route.port})...")
            login_ok, login_msg = test_ftp_login(
                route.host,
                route.port,
                settings.username,
                settings.get_password(),
            )
            results.append(
                DiagnosticItem(
                    "계정 인증",
                    f"FTP 로그인 테스트 ({route.mode_label})",
                    "ok" if login_ok else "error",
                    login_msg,
                )
            )
    else:
        results.append(
            DiagnosticItem(
                "계정 인증",
                "LG NAS 계정 정보",
                "warn",
                "아이디/비밀번호가 아직 입력되지 않았습니다.",
            )
        )

    return results

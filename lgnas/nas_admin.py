"""LG NAS NC5 (N2R5DD2) built-in HTTP JSON-RPC admin client (port 8000).

Communicates directly with the LG NAS Django /ajax/ endpoint using stdlib urllib + CookieJar
so there are zero extra third-party runtime dependencies.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass, field
import hashlib
import http.cookiejar
import json
import re
import subprocess
import threading
import urllib.parse
import urllib.request
from typing import Any

from .config import NasSettings
from .constants import DEFAULT_ADMIN_PORT
from .network import probe_tcp


@dataclass
class SystemInfo:
    host_name: str = "LG-NAS"
    host_desc: str = ""
    firmware_ver: str = "-"
    fan_mode: str = "-"
    fan_rpm: int = 0
    ddns: str = "NO"
    time_zone: str = ""
    nas_time_str: str = ""


@dataclass
class ResourceSample:
    timestamp: int = 0
    cpu_pct: float = 0.0
    mem_pct: float = 0.0
    lan1_kbps: float = 0.0
    lan2_kbps: float = 0.0


@dataclass
class VolumeInfo:
    volume_num: int
    total_bytes: int
    used_bytes: int

    @property
    def name(self) -> str:
        return f"Volume {self.volume_num}"

    @property
    def total_gb(self) -> float:
        return self.total_bytes / (1024**3) if self.total_bytes else 0.0

    @property
    def used_gb(self) -> float:
        return self.used_bytes / (1024**3) if self.used_bytes else 0.0

    @property
    def free_gb(self) -> float:
        return max(0.0, self.total_gb - self.used_gb)

    @property
    def used_pct(self) -> float:
        if self.total_bytes <= 0:
            return 0.0
        return min(100.0, (self.used_bytes / self.total_bytes) * 100.0)


@dataclass
class OddStatus:
    status: str = "NODISC"  # NODISC, OPEN, BUSY, ISCSI, BLANK, WRITABLE, NOTWRITABLE, etc.
    disc_name: str = ""
    capacity_str: str = ""
    free_str: str = ""
    writable: bool = False
    blank: bool = False
    mounted: bool = False
    iscsi_enabled: bool = False
    iscsi_target: str = ""

    @property
    def status_korean(self) -> str:
        code = (self.status or "NODISC").upper()
        if self.iscsi_enabled or code == "ISCSI":
            return "iSCSI ODD 공유 모드 활성 (PC 시디롬 연결 가능)"
        mapping = {
            "NODISC": "디스크 없음 (트레이 비어 있음)",
            "OPEN": "트레이 열림",
            "BUSY": "디스크 읽는 중 / 작업 중",
            "BLANK": "빈 공디스크 (기록 가능)",
            "WRITABLE": "기록 가능 디스크 삽입됨",
            "NOTWRITABLE": "읽기 전용 디스크 삽입됨",
            "OK": "디스크 인식됨",
        }
        return mapping.get(code, f"상태: {code}")


@dataclass
class ServicesSnapshot:
    ftp: dict[str, Any] = field(default_factory=dict)
    web: dict[str, Any] = field(default_factory=dict)
    cifs: dict[str, Any] = field(default_factory=dict)
    afp: dict[str, Any] = field(default_factory=dict)
    nfs: dict[str, Any] = field(default_factory=dict)
    torrent: dict[str, Any] = field(default_factory=dict)
    dlna: dict[str, Any] = field(default_factory=dict)
    iscsi: dict[str, Any] = field(default_factory=dict)


@dataclass
class SharedFolderInfo:
    folder_id: str
    description: str
    deletable: bool


class LgNasAdminClient:
    """Thread-safe JSON-RPC session client for LG NAS NC5 admin server (port 8000)."""

    def __init__(self, settings: NasSettings) -> None:
        self.settings = settings
        self._lock = threading.RLock()
        self._jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self._jar))
        self._csrf = ""
        self._base_url = ""
        self._logged_in = False

    def update_settings(self, settings: NasSettings) -> None:
        with self._lock:
            changed = (
                settings.lan_host != self.settings.lan_host
                or settings.wan_host != self.settings.wan_host
                or settings.admin_port != self.settings.admin_port
                or settings.username != self.settings.username
                or settings.password_encrypted != self.settings.password_encrypted
            )
            self.settings = settings
            if changed:
                self._reset_session()

    def _reset_session(self) -> None:
        self._jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self._jar))
        self._csrf = ""
        self._base_url = ""
        self._logged_in = False

    def _resolve_base_url(self) -> str:
        port = int(self.settings.admin_port or DEFAULT_ADMIN_PORT)
        lan = (self.settings.lan_host or "").strip()
        wan = (self.settings.wan_host or "").strip()
        if lan:
            ok, _, _ = probe_tcp(lan, port, timeout=0.9)
            if ok:
                return f"http://{lan}:{port}"
        if wan:
            ok, _, _ = probe_tcp(wan, port, timeout=1.8)
            if ok:
                return f"http://{wan}:{port}"
        return f"http://{lan or '192.168.0.100'}:{port}"

    def _refresh_csrf_from_jar(self) -> None:
        for c in self._jar:
            if c.name == "csrftoken" and c.value:
                self._csrf = c.value

    def ensure_login(self, force: bool = False) -> tuple[bool, str]:
        with self._lock:
            if self._logged_in and not force and self._base_url:
                return True, self._base_url

            if not self.settings.username:
                return False, "먼저 [연결 및 계정 설정]에서 LG NAS 아이디와 비밀번호를 입력해 주세요."

            self._reset_session()
            base = self._resolve_base_url()
            try:
                req = urllib.request.Request(f"{base}/login/", headers={"User-Agent": "LGNasDrive/1.1"})
                with self._opener.open(req, timeout=5) as resp:
                    html = resp.read().decode("utf-8", errors="replace")
                self._refresh_csrf_from_jar()
                if not self._csrf:
                    m = re.search(r"csrfmiddlewaretoken['\"]?\s*value=['\"]([^'\"]+)", html)
                    if m:
                        self._csrf = m.group(1)

                pw_hash = hashlib.sha256(self.settings.get_password().encode("utf-8")).hexdigest()
                body = urllib.parse.urlencode(
                    {
                        "action": "login.doLogin",
                        "userId": self.settings.username,
                        "userPassword": pw_hash,
                    }
                ).encode("utf-8")
                login_req = urllib.request.Request(
                    f"{base}/ajax/",
                    data=body,
                    headers={
                        "User-Agent": "LGNasDrive/1.1",
                        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                        "X-CSRFToken": self._csrf,
                        "X-Requested-With": "XMLHttpRequest",
                        "Referer": f"{base}/login/",
                    },
                )
                with self._opener.open(login_req, timeout=6) as resp:
                    result = json.loads(resp.read().decode("utf-8", errors="replace"))
                if result.get("result") != "ok":
                    err = (result.get("data") or {}).get("errorMsg") or "로그인 실패"
                    return False, f"관리자 로그인 실패: {err}"

                # Touch /main/ so session & CSRF token are finalized
                main_req = urllib.request.Request(f"{base}/main/", headers={"User-Agent": "LGNasDrive/1.1"})
                with self._opener.open(main_req, timeout=5):
                    pass
                self._refresh_csrf_from_jar()
                self._base_url = base
                self._logged_in = True
                return True, base
            except Exception as exc:
                self._logged_in = False
                return False, f"NAS 관리자 서버({base}) 연결 실패: {exc}"

    def rpc(self, action: str, params: dict[str, Any] | None = None, timeout: float = 8.0) -> tuple[bool, Any, str]:
        """Execute an LG NAS /ajax/ JSON-RPC action with auto-relogin on session expiry."""
        with self._lock:
            ok, msg = self.ensure_login()
            if not ok:
                return False, None, msg

            for attempt in range(2):
                payload = {"action": action}
                if params:
                    for k, v in params.items():
                        payload[k] = str(v)
                body = urllib.parse.urlencode(payload).encode("utf-8")
                req = urllib.request.Request(
                    f"{self._base_url}/ajax/",
                    data=body,
                    headers={
                        "User-Agent": "LGNasDrive/1.1",
                        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                        "X-CSRFToken": self._csrf,
                        "X-Requested-With": "XMLHttpRequest",
                        "Referer": f"{self._base_url}/main/",
                    },
                )
                try:
                    with self._opener.open(req, timeout=timeout) as resp:
                        raw = resp.read().decode("utf-8", errors="replace")
                    self._refresh_csrf_from_jar()
                    parsed = json.loads(raw)
                    if parsed.get("result") == "ok":
                        return True, parsed.get("data"), "ok"
                    err_data = parsed.get("data") or {}
                    err_msg = err_data.get("errorMsg") if isinstance(err_data, dict) else str(err_data)
                    # Session expired -> re-login once
                    if attempt == 0 and (err_data.get("redirect") if isinstance(err_data, dict) else False):
                        re_ok, re_msg = self.ensure_login(force=True)
                        if re_ok:
                            continue
                        return False, None, re_msg
                    return False, parsed.get("data"), err_msg or "요청 실패"
                except Exception as exc:
                    if attempt == 0:
                        re_ok, _ = self.ensure_login(force=True)
                        if re_ok:
                            continue
                    return False, None, str(exc)

            return False, None, "세션 갱신 실패"

    def get_base_url(self) -> str:
        return self._base_url or self._resolve_base_url()

    # ------------------------------------------------------------------
    # Telemetry & Hardware Info
    # ------------------------------------------------------------------
    def get_system_info(self) -> tuple[bool, SystemInfo | None, str]:
        ok, data, msg = self.rpc("envSet.report.getSystemInfo")
        if not ok or not isinstance(data, dict):
            return False, None, msg
        fan = data.get("fanStatus") or ["-", 0]
        fan_mode = str(fan[0]) if len(fan) >= 1 else "-"
        try:
            fan_rpm = int(fan[1]) if len(fan) >= 2 else 0
        except Exception:
            fan_rpm = 0
        tlist = data.get("timeInfoList") or []
        time_str = (
            f"{tlist[0]}-{tlist[1]}-{tlist[2]} {tlist[3]}:{tlist[4]}:{tlist[5]}"
            if len(tlist) >= 6
            else ""
        )
        return (
            True,
            SystemInfo(
                host_name=str(data.get("hostName") or "LG-NAS"),
                host_desc=str(data.get("hostDesc") or ""),
                firmware_ver=str(data.get("firmwareVer") or "-"),
                fan_mode=fan_mode,
                fan_rpm=fan_rpm,
                ddns=str(data.get("ddns") or "NO"),
                time_zone=str(data.get("timeZone") or ""),
                nas_time_str=time_str,
            ),
            "ok",
        )

    def get_resource_sample(self) -> tuple[bool, ResourceSample | None, str]:
        ok, data, msg = self.rpc("envSet.report.getResourceInfo", timeout=5.0)
        if not ok or not isinstance(data, dict):
            return False, None, msg

        def _val(key: str) -> tuple[int, float]:
            arr = data.get(key)
            if isinstance(arr, list) and len(arr) >= 2:
                try:
                    return int(arr[0]), float(arr[1])
                except Exception:
                    return 0, 0.0
            return 0, 0.0

        ts, cpu = _val("cpu")
        _, mem = _val("memory")
        _, lan1 = _val("lan1Bandwidth")
        _, lan2 = _val("lan2Bandwidth")
        return True, ResourceSample(ts, cpu, mem, lan1, lan2), "ok"

    def get_volumes(self) -> tuple[bool, list[VolumeInfo], str]:
        ok, data, msg = self.rpc("envSet.report.getVolumeInfo")
        if not ok or not isinstance(data, dict):
            return False, [], msg
        vols: list[VolumeInfo] = []
        for item in data.get("volumeList") or []:
            try:
                vols.append(
                    VolumeInfo(
                        volume_num=int(item.get("volumeNum", len(vols) + 1)),
                        total_bytes=int(item.get("total", 0)),
                        used_bytes=int(item.get("used", 0)),
                    )
                )
            except Exception:
                continue
        return True, vols, "ok"

    # ------------------------------------------------------------------
    # Services & Shared Folders
    # ------------------------------------------------------------------
    def get_services(self) -> tuple[bool, ServicesSnapshot, str]:
        snap = ServicesSnapshot()
        ok_any = False
        last_err = ""
        mapping = [
            ("ftp", "envSet.ftp.get"),
            ("web", "envSet.webServer.get"),
            ("cifs", "envSet.cifs.get"),
            ("afp", "envSet.afp.get"),
            ("nfs", "envSet.nfs.get"),
            ("torrent", "envSet.torrent.get"),
            ("dlna", "multimedia.dlna.get"),
            ("iscsi", "envSet.iscsi.get"),
        ]
        for attr, act in mapping:
            ok, data, msg = self.rpc(act, timeout=5.0)
            if ok and isinstance(data, dict):
                setattr(snap, attr, data)
                ok_any = True
            else:
                last_err = msg
        return ok_any, snap, "ok" if ok_any else last_err

    def toggle_service(self, service_key: str, enabled: bool, current: ServicesSnapshot) -> tuple[bool, str]:
        state_str = "ON" if enabled else "OFF"
        if service_key == "ftp":
            cfg = current.ftp or {}
            pasv = cfg.get("passivePort") or ["55536", "55663"]
            params = {
                "status": state_str,
                "port": str(cfg.get("port") or "21"),
                "supportUtf8": str(cfg.get("supportUtf8") or "YES"),
                "supportMlsd": str(cfg.get("supportMlsd") or "YES"),
                "supportFxp": str(cfg.get("supportFxp") or "NO"),
                "passivePortStart": str(pasv[0]) if len(pasv) >= 1 else "55536",
                "passivePortEnd": str(pasv[1]) if len(pasv) >= 2 else "55663",
            }
            ok, _, msg = self.rpc("envSet.ftp.set", params)
            return ok, ("FTP 서비스가 " + state_str + " 되었습니다.") if ok else f"FTP 변경 실패: {msg}"

        if service_key == "web":
            cfg = current.web or {}
            params = {
                "statusWebServer": state_str,
                "supportSsl": str(cfg.get("supportSsl") or "NO"),
                "statusMysql": str(cfg.get("statusMysql") or "OFF"),
                "webPort": str(cfg.get("webPort") or "80"),
                "webSslPort": str(cfg.get("webSslPort") or "4430"),
            }
            ok, _, msg = self.rpc("envSet.webServer.set", params)
            return ok, ("웹 서버가 " + state_str + " 되었습니다.") if ok else f"웹 서버 변경 실패: {msg}"

        if service_key == "mysql":
            cfg = current.web or {}
            params = {
                "statusWebServer": str(cfg.get("statusWebServer") or "ON"),
                "supportSsl": str(cfg.get("supportSsl") or "NO"),
                "statusMysql": state_str,
                "webPort": str(cfg.get("webPort") or "80"),
                "webSslPort": str(cfg.get("webSslPort") or "4430"),
            }
            ok, _, msg = self.rpc("envSet.webServer.set", params)
            return ok, ("MySQL 서비스가 " + state_str + " 되었습니다.") if ok else f"MySQL 변경 실패: {msg}"

        if service_key == "afp":
            cfg = current.afp or {}
            ok, _, msg = self.rpc(
                "envSet.afp.set",
                {"status": state_str, "supportOs9": str(cfg.get("supportOs9") or "NO")},
            )
            return ok, ("AFP(Mac) 서비스가 " + state_str + " 되었습니다.") if ok else f"AFP 변경 실패: {msg}"

        if service_key == "nfs":
            ok, _, msg = self.rpc("envSet.nfs.set", {"status": state_str})
            return ok, ("NFS 서비스가 " + state_str + " 되었습니다.") if ok else f"NFS 변경 실패: {msg}"

        if service_key == "torrent":
            cfg = current.torrent or {}
            ok, _, msg = self.rpc(
                "envSet.torrent.set",
                {"status": state_str, "path": str(cfg.get("path") or "/Torrents")},
            )
            return ok, ("Torrent 서비스가 " + state_str + " 되었습니다.") if ok else f"Torrent 변경 실패: {msg}"

        if service_key == "dlna":
            cfg = current.dlna or {}
            ok, _, msg = self.rpc(
                "multimedia.dlna.set",
                {
                    "status": state_str,
                    "titleStreaming": str(cfg.get("titleStreaming") or "OFF"),
                    "audioLanguage": str(cfg.get("audioLanguage") or "en"),
                },
            )
            return ok, ("DLNA 서비스가 " + state_str + " 되었습니다.") if ok else f"DLNA 변경 실패: {msg}"

        return False, f"지원하지 않는 서비스입니다: {service_key}"

    def get_shared_folders(self) -> tuple[bool, list[SharedFolderInfo], str]:
        ok, data, msg = self.rpc("envSet.folder.getList")
        if not ok or not isinstance(data, dict):
            return False, [], msg
        out: list[SharedFolderInfo] = []
        for item in data.get("folderList") or []:
            out.append(
                SharedFolderInfo(
                    folder_id=str(item.get("folderId") or ""),
                    description=str(item.get("description") or ""),
                    deletable=str(item.get("deletable") or "NO").upper() == "YES",
                )
            )
        return True, out, "ok"

    # ------------------------------------------------------------------
    # Optical Drive (CD / DVD / BD ODD) & iSCSI ODD
    # ------------------------------------------------------------------
    def get_odd_status(self, refresh: bool = False) -> tuple[bool, OddStatus, str]:
        iscsi_ok, iscsi_data, _ = self.rpc("envSet.iscsi.get", timeout=5.0)
        iscsi_on = bool(iscsi_ok and isinstance(iscsi_data, dict) and str(iscsi_data.get("status", "")).upper() == "ON")
        iscsi_target = str((iscsi_data or {}).get("targetName") or "") if isinstance(iscsi_data, dict) else ""

        action = "oddBurn.disc.getInfo:refresh" if refresh else "oddBurn.disc.getInfo"
        ok, data, msg = self.rpc(action, timeout=10.0)
        if not ok or not isinstance(data, dict):
            return (
                iscsi_ok,
                OddStatus(status="ISCSI" if iscsi_on else "NODISC", iscsi_enabled=iscsi_on, iscsi_target=iscsi_target),
                msg,
            )

        def _clean(val: Any) -> str:
            s = str(val or "").strip()
            return "" if s.upper() == "NO" else s

        return (
            True,
            OddStatus(
                status=str(data.get("status") or "NODISC"),
                disc_name=_clean(data.get("discName")),
                capacity_str=_clean(data.get("discCapacity")),
                free_str=_clean(data.get("freeSpace")),
                writable=str(data.get("writable") or "NO").upper() == "YES",
                blank=str(data.get("blank") or "NO").upper() == "YES",
                mounted=str(data.get("mounted") or "NO").upper() == "YES",
                iscsi_enabled=iscsi_on,
                iscsi_target=iscsi_target,
            ),
            "ok",
        )

    def set_iscsi_odd(self, enabled: bool) -> tuple[bool, str]:
        _, cur, _ = self.rpc("envSet.iscsi.get", timeout=5.0)
        cur = cur if isinstance(cur, dict) else {}
        params = {
            "status": "ON" if enabled else "OFF",
            "useChap": str(cur.get("useChap") or "NO"),
            "targetName": str(cur.get("targetName") or ""),
            "targetSecret": str(cur.get("targetSecret") or ""),
            "initiatorName": str(cur.get("initiatorName") or ""),
            "initiatorSecret": str(cur.get("initiatorSecret") or ""),
        }
        ok, _, msg = self.rpc("envSet.iscsi.set", params, timeout=10.0)
        if ok:
            return (
                True,
                "iSCSI ODD 공유를 켰습니다. 이제 [내 PC 시디롬으로 연결]을 눌러 윈도우에서 바로 사용할 수 있습니다."
                if enabled
                else "iSCSI ODD 공유를 껐습니다.",
            )
        return False, f"iSCSI ODD 설정 실패: {msg}"

    # ------------------------------------------------------------------
    # Power Control (Reboot / Shutdown)
    # ------------------------------------------------------------------
    def power_control(self, mode: str) -> tuple[bool, str]:
        """mode must be 'Restart' or 'Shutdown'."""
        if mode not in ("Restart", "Shutdown"):
            return False, "잘못된 전원 명령입니다."
        ok, _, msg = self.rpc("envSet.power.setOnOff", {"type": mode}, timeout=8.0)
        if ok:
            return True, "LG NAS 재부팅 명령을 전송했습니다." if mode == "Restart" else "LG NAS 안전 종료 명령을 전송했습니다."
        return False, f"전원 제어 실패: {msg}"


def connect_windows_iscsi_odd(nas_ip: str) -> tuple[bool, str]:
    """Connect Windows built-in iSCSI Initiator to the LG NAS iSCSI ODD target (requires UAC)."""
    nas_ip = (nas_ip or "").strip()
    if not nas_ip:
        return False, "NAS 내부 IP가 비어 있습니다."

    ps_cmd = (
        f"$ip = '{nas_ip}'; "
        "Set-Service -Name MSiSCSI -StartupType Automatic -ErrorAction SilentlyContinue; "
        "Start-Service -Name MSiSCSI -ErrorAction SilentlyContinue; "
        "Start-Sleep -Milliseconds 600; "
        "iscsicli QAddTargetPortal $ip | Out-Null; "
        "$targets = (iscsicli ListTargets) | Where-Object { $_ -match 'iqn\\.' }; "
        "foreach ($t in $targets) { $iqn = $t.Trim(); Write-Host \"Connecting $iqn...\"; iscsicli QLoginTarget $iqn | Out-Null }; "
        "Write-Host '완료! 내 PC(탐색기)에서 연결된 CD/DVD/BD 드라이브를 확인하세요.' -ForegroundColor Green; "
        "Start-Sleep -Seconds 3"
    )
    ret = ctypes.windll.shell32.ShellExecuteW(
        None,
        "runas",
        "powershell.exe",
        f'-NoProfile -Command "{ps_cmd}"',
        None,
        1,
    )
    if ret <= 32:
        return False, "관리자 권한 허용이 취소되었습니다."
    return True, f"Windows iSCSI 초기자로 {nas_ip}의 ODD(CD/DVD/BD) 드라이브 연결을 시작했습니다."


def open_windows_iscsi_ui() -> None:
    """Open Windows built-in iSCSI Initiator Properties dialog."""
    try:
        subprocess.Popen(["iscsicpl.exe"])
    except Exception:
        ctypes.windll.shell32.ShellExecuteW(None, "runas", "iscsicpl.exe", None, None, 1)

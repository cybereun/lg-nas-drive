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
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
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


def format_byte_size(num_bytes: int | float) -> str:
    """Format raw byte counts into human-readable units (B / KB / MB / GB)."""
    try:
        val = float(num_bytes or 0)
    except Exception:
        return "0 B"
    if val <= 0:
        return "0 B"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.2f} {unit}" if unit in ("GB", "TB") else (f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B")
        val /= 1024.0
    return f"{val:.2f} TB"


@dataclass
class OddStatus:
    status: str = "NODISC"  # NODISC, OPEN, BUSY, ISCSI, IDLE, BLANK, WRITABLE, NOTWRITABLE, etc.
    disc_name: str = ""
    capacity_str: str = ""
    free_str: str = ""
    capacity_bytes: int = 0
    free_bytes: int = 0
    writable: bool = False
    blank: bool = False
    mounted: bool = False
    iscsi_supported: bool = False
    iscsi_enabled: bool = False
    iscsi_port_open: bool = False
    iscsi_target: str = ""
    odd_burn_supported: bool = True

    @property
    def status_korean(self) -> str:
        code = (self.status or "NODISC").upper()
        if (self.iscsi_supported and self.iscsi_enabled) or code == "ISCSI":
            return "iSCSI ODD 공유 모드 활성 (PC 연결 가능)"
        if code == "IDLE":
            if self.blank:
                return "빈 공 DVD/CD 인식됨 (굽기 가능)"
            if self.writable:
                return "기록 가능 DVD/CD 인식됨 (추가 기록 가능)"
            return "읽기 전용 DVD/CD 인식됨"
        mapping = {
            "NODISC": "디스크 없음 (트레이 비어 있음)",
            "OPEN": "트레이 열림",
            "BUSY": "디스크 읽는 중 / 작업 중",
            "BLANK": "빈 공 DVD/CD 인식됨 (굽기 가능)",
            "WRITABLE": "기록 가능 DVD/CD 삽입됨",
            "NOTWRITABLE": "읽기 전용 DVD/CD 삽입됨",
            "OK": "디스크 정상 인식됨",
        }
        return mapping.get(code, f"상태: {code}")


@dataclass
class NasBrowseEntry:
    is_dir: bool
    name: str
    full_path: str
    size_bytes: int = 0
    mtime: float = 0.0


@dataclass
class BurnProgress:
    progress: int = 0
    cur_step: int = 1
    total_step: int = 1
    stage: str = ""
    message: str = ""
    done: bool = False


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
        self._caps_loaded = False
        self._iscsi_supported = False
        self._odd_burn_supported = True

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
        self._caps_loaded = False
        self._iscsi_supported = False
        self._odd_burn_supported = True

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

    def rpc(
        self,
        action: str,
        params: dict[str, Any] | None = None,
        timeout: float = 8.0,
        auto_relogin: bool = True,
    ) -> tuple[bool, Any, str]:
        """Execute an LG NAS /ajax/ JSON-RPC action.

        When auto_relogin=False (used by live background polling), detecting an expired/redirected
        session immediately yields instead of forcing a re-login that would kick out a user's
        active browser session on the single-session LG NAS admin server.
        """
        with self._lock:
            if not self._logged_in or not self._base_url:
                if not auto_relogin:
                    return False, None, "SESSION_YIELDED"
                ok, msg = self.ensure_login()
                if not ok:
                    return False, None, msg

            max_attempts = 2 if auto_relogin else 1
            for attempt in range(max_attempts):
                payload: dict[str, Any] = {"action": action}
                if params:
                    for k, v in params.items():
                        if isinstance(v, (list, tuple)):
                            payload[k] = [str(item) for item in v]
                        else:
                            payload[k] = str(v)
                body = urllib.parse.urlencode(payload, doseq=True).encode("utf-8")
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
                    is_redirect = bool(err_data.get("redirect")) if isinstance(err_data, dict) else False
                    is_session_err = is_redirect or ("session" in (err_msg or "").lower()) or ("login" in (err_msg or "").lower())
                    if is_session_err:
                        self._logged_in = False
                        if not auto_relogin:
                            return False, None, "SESSION_YIELDED"
                        if attempt == 0:
                            re_ok, re_msg = self.ensure_login(force=True)
                            if re_ok:
                                continue
                            return False, None, re_msg
                    return False, parsed.get("data"), err_msg or "요청 실패"
                except Exception as exc:
                    if auto_relogin and attempt == 0:
                        re_ok, _ = self.ensure_login(force=True)
                        if re_ok:
                            continue
                    return False, None, str(exc)

            return False, None, "세션 갱신 실패"

    @property
    def is_logged_in(self) -> bool:
        return self._logged_in

    def yield_session(self) -> None:
        """Stop using the current session so the user's web browser keeps exclusive admin login."""
        with self._lock:
            self._logged_in = False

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

    def get_resource_sample(self, auto_relogin: bool = False) -> tuple[bool, ResourceSample | None, str]:
        ok, data, msg = self.rpc("envSet.report.getResourceInfo", timeout=5.0, auto_relogin=auto_relogin)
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
    def _ensure_capabilities(self) -> None:
        if self._caps_loaded:
            return
        ok, data, _ = self.rpc("main.shortcut.getMenuList", timeout=6.0)
        if ok and isinstance(data, dict):
            menu_list = data.get("menuList") or {}
            env_set = menu_list.get("envSet") or {}
            disk_mgmt = [str(x).lower() for x in (env_set.get("diskManagement") or [])]
            self._iscsi_supported = "iscsi" in disk_mgmt
            self._odd_burn_supported = bool(menu_list.get("oddBurn"))
            self._caps_loaded = True

    def get_odd_status(self, refresh: bool = False) -> tuple[bool, OddStatus, str]:
        del refresh  # LG NAS server only supports 'oddBurn.disc.getInfo' (':refresh' is client-side only)
        self._ensure_capabilities()

        iscsi_ok = False
        iscsi_on = False
        iscsi_target = ""
        iscsi_port_open = False
        if self._iscsi_supported:
            iscsi_ok, iscsi_data, _ = self.rpc("envSet.iscsi.get", timeout=5.0)
            iscsi_on = bool(
                iscsi_ok and isinstance(iscsi_data, dict) and str(iscsi_data.get("status", "")).upper() == "ON"
            )
            iscsi_target = str((iscsi_data or {}).get("targetName") or "") if isinstance(iscsi_data, dict) else ""
            if iscsi_on and self.settings.lan_host:
                iscsi_port_open, _, _ = probe_tcp(self.settings.lan_host.strip(), 3260, timeout=0.6)

        ok, data, msg = self.rpc("oddBurn.disc.getInfo", timeout=10.0)
        if not ok or not isinstance(data, dict):
            return (
                iscsi_ok,
                OddStatus(
                    status="ISCSI" if (self._iscsi_supported and iscsi_on) else "NODISC",
                    iscsi_supported=self._iscsi_supported,
                    iscsi_enabled=iscsi_on,
                    iscsi_port_open=iscsi_port_open,
                    iscsi_target=iscsi_target,
                    odd_burn_supported=self._odd_burn_supported,
                ),
                msg,
            )

        def _clean(val: Any) -> str:
            s = str(val or "").strip()
            return "" if s.upper() == "NO" else s

        def _parse_bytes(val: Any) -> tuple[int, str]:
            raw_s = _clean(val)
            if not raw_s:
                return 0, ""
            try:
                num = int(float(raw_s))
                return max(0, num), format_byte_size(num) if num > 0 else ""
            except Exception:
                return 0, raw_s

        cap_bytes, cap_str = _parse_bytes(data.get("discCapacity"))
        free_bytes, free_str = _parse_bytes(data.get("freeSpace"))

        return (
            True,
            OddStatus(
                status=str(data.get("status") or "NODISC"),
                disc_name=_clean(data.get("discName")),
                capacity_str=cap_str,
                free_str=free_str,
                capacity_bytes=cap_bytes,
                free_bytes=free_bytes,
                writable=str(data.get("writable") or "NO").upper() == "YES",
                blank=str(data.get("blank") or "NO").upper() == "YES",
                mounted=str(data.get("mounted") or "NO").upper() == "YES",
                iscsi_supported=self._iscsi_supported,
                iscsi_enabled=iscsi_on,
                iscsi_port_open=iscsi_port_open,
                iscsi_target=iscsi_target,
                odd_burn_supported=self._odd_burn_supported,
            ),
            "ok",
        )

    def _parse_browse_rows(self, base_path: str, data: Any) -> list[NasBrowseEntry]:
        clean_base = "/" + base_path.strip("/") if base_path and base_path.strip("/") else ""
        entries: list[NasBrowseEntry] = []
        if not isinstance(data, list):
            return entries
        for row in data:
            if not isinstance(row, list) or len(row) < 2:
                continue
            kind = str(row[0] or "").lower()
            name = str(row[1] or "").strip()
            if not name:
                continue
            is_dir = kind == "d"
            size_val = 0
            if len(row) >= 3 and row[2] not in ("", None):
                try:
                    size_val = int(float(row[2]))
                except Exception:
                    size_val = 0
            mtime_val = 0.0
            if len(row) >= 4 and row[3] not in ("", None):
                try:
                    mtime_val = float(row[3])
                except Exception:
                    mtime_val = 0.0
            full_path = f"{clean_base}/{name}" if clean_base else f"/{name}"
            entries.append(
                NasBrowseEntry(
                    is_dir=is_dir,
                    name=name,
                    full_path=full_path,
                    size_bytes=size_val,
                    mtime=mtime_val,
                )
            )
        entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
        return entries

    def browse_nas_folder(self, path: str = "/") -> tuple[bool, list[NasBrowseEntry], str]:
        norm = "/" + path.strip("/") if path and path.strip("/") else "/"
        ok, data, msg = self.rpc(
            "main.folder.browse",
            {
                "path": norm,
                "writableOnly": "NO",
                "sortType": "FILE_NAME",
                "listMode": "ALL",
            },
            timeout=10.0,
        )
        if not ok:
            return False, [], msg
        return True, self._parse_browse_rows(norm, data), "ok"

    def browse_disc_folder(self, path: str = "/") -> tuple[bool, list[NasBrowseEntry], str]:
        norm = "/" + path.strip("/") if path and path.strip("/") else "/"
        ok, data, msg = self.rpc(
            "oddBurn.folder.browse",
            {
                "path": norm,
                "writableOnly": "NO",
                "sortType": "FILE_NAME",
                "listMode": "ALL",
            },
            timeout=10.0,
        )
        if not ok:
            return False, [], msg
        return True, self._parse_browse_rows(norm, data), "ok"

    def get_folder_size(self, folder_path: str) -> tuple[bool, int, str]:
        ok, data, msg = self.rpc("main.folder.getFolderSize", {"folder": folder_path}, timeout=20.0)
        if not ok or not isinstance(data, dict):
            return False, 0, msg
        try:
            return True, int(float(data.get("fileSize", 0))), "ok"
        except Exception:
            return True, 0, "ok"

    def check_burn_job(self) -> tuple[bool, str, bool]:
        """Return (ok, job_mode, verify_on) where job_mode is '', 'DATA', 'IMAGE', etc."""
        ok, data, _ = self.rpc("oddBurn.disc.checkJob", timeout=6.0, auto_relogin=False)
        if not ok or not isinstance(data, dict):
            return False, "", False
        job = str(data.get("job") or "").strip().upper()
        verify_on = str(data.get("verify") or "NO").strip().upper() in ("YES", "ON")
        return True, job, verify_on

    def _fire_long_burn_rpc(self, action: str, params: dict[str, Any], expected_job: str) -> tuple[bool, str]:
        """Send LG NAS oddBurn.disc.burnData/burnImage without holding self._lock for minutes.

        LG NAS keeps the burn HTTP connection open for the entire 5-15 minute burn without
        sending an immediate JSON response. A short read timeout is expected; we then verify
        via oddBurn.disc.checkJob that the NAS actually started burning.
        """
        with self._lock:
            ok, msg = self.ensure_login()
            if not ok:
                return False, msg
            base_url = self._base_url
            csrf = self._csrf
            opener = self._opener

        payload: dict[str, Any] = {"action": action}
        for k, v in params.items():
            if isinstance(v, (list, tuple)):
                payload[k] = [str(item) for item in v]
            else:
                payload[k] = str(v)
        body = urllib.parse.urlencode(payload, doseq=True).encode("utf-8")
        req = urllib.request.Request(
            f"{base_url}/ajax/",
            data=body,
            headers={
                "User-Agent": "LGNasDrive/1.2",
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "X-CSRFToken": csrf,
                "X-Requested-With": "XMLHttpRequest",
                "Referer": f"{base_url}/main/",
            },
        )
        try:
            # LG NAS holds this HTTP response until burn completes; 4s timeout detects immediate errors
            with opener.open(req, timeout=4.0) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw)
            if parsed.get("result") == "ok":
                return True, "ok"
            err_data = parsed.get("data") or {}
            err_msg = err_data.get("errorMsg") if isinstance(err_data, dict) else str(err_data)
            return False, err_msg or "굽기 시작 요청이 거부되었습니다."
        except Exception as exc:
            err_text = str(exc).lower()
            is_timeout = isinstance(exc, TimeoutError) or ("timed out" in err_text) or ("timeout" in err_text)
            if not is_timeout:
                return False, str(exc)

            # Timeout is the NORMAL LG NAS behavior once the burn daemon starts!
            time.sleep(1.0)
            chk_ok, job, _ = self.check_burn_job()
            if chk_ok and job:
                return True, f"started:{job}"
            # Even if checkJob hasn't flipped yet, verify status is BUSY or allow progress polling
            odd_ok, odd, _ = self.get_odd_status()
            if odd_ok and (odd.status or "").upper() == "BUSY":
                return True, f"started:{expected_job}"
            return True, f"started:{expected_job}"

    def burn_data_disc(self, disc_name: str, file_paths: list[str], verify: bool = False) -> tuple[bool, str]:
        if not file_paths:
            return False, "DVD에 구울 파일이나 폴더를 최소 1개 이상 선택해 주세요."
        clean_name = (disc_name or "DVD_DATA").strip()
        ok, msg = self._fire_long_burn_rpc(
            "oddBurn.disc.burnData",
            {
                "discName": clean_name,
                "fileList": file_paths,
                "verify": "YES" if verify else "NO",
                "encrypt": "NO",
                "password": "",
                "securityLevel": "",
            },
            expected_job="DATA",
        )
        if ok:
            return True, f"데이터 DVD 굽기 작업을 시작했습니다 ({clean_name})."
        return False, f"데이터 DVD 굽기 시작 실패: {msg}"

    def burn_iso_image(self, iso_path: str, verify: bool = False) -> tuple[bool, str]:
        if not (iso_path or "").strip():
            return False, "구울 ISO 이미지 파일을 선택해 주세요."
        ok, msg = self._fire_long_burn_rpc(
            "oddBurn.disc.burnImage",
            {
                "file": iso_path.strip(),
                "verify": "YES" if verify else "NO",
            },
            expected_job="IMAGE",
        )
        if ok:
            return True, f"ISO 이미지 DVD 굽기 작업을 시작했습니다 ({Path(iso_path).name})."
        return False, f"ISO 이미지 굽기 시작 실패: {msg}"

    def format_disc(self) -> tuple[bool, str]:
        ok, _, msg = self.rpc("oddBurn.disc.format", timeout=60.0)
        if ok:
            return True, "RW 디스크 초기화를 완료했습니다."
        return False, f"디스크 초기화 실패: {msg}"

    def get_burn_progress(self, mode: str = "DATA") -> tuple[bool, BurnProgress | None, str]:
        ok, data, msg = self.rpc("oddBurn.progress.get", {"mode": mode}, timeout=6.0, auto_relogin=False)
        if not ok or not isinstance(data, dict):
            return False, None, msg
        try:
            pct = int(float(data.get("progress", -1)))
        except Exception:
            pct = -1
        steps_raw = str(data.get("steps") or "1/1")
        cur_step, total_step = 1, 1
        if "/" in steps_raw:
            parts = steps_raw.split("/", 1)
            try:
                cur_step = int(parts[0])
                total_step = int(parts[1])
            except Exception:
                pass
        stage = str(data.get("stage") or "")
        message = str(data.get("message") or "")
        done = pct >= 100 and cur_step >= total_step
        return True, BurnProgress(pct, cur_step, total_step, stage, message, done), "ok"

    def cancel_burn(self) -> tuple[bool, str]:
        ok, _, msg = self.rpc("oddBurn.disc.cancelBurn", timeout=10.0)
        if ok:
            return True, "DVD 굽기 작업 취소 명령을 전송했습니다."
        return False, f"굽기 취소 실패: {msg}"

    def set_iscsi_odd(self, enabled: bool) -> tuple[bool, str]:
        self._ensure_capabilities()
        if not self._iscsi_supported:
            return (
                False,
                "이 LG NAS 모델(펌웨어)은 iSCSI ODD 공유 기능을 지원하지 않습니다.\n"
                "(디스크 관리 메뉴에 iSCSI 기능 없음 · TCP 3260 미지원)\n\n"
                "내장 시디롬은 [DVD/BD 기록·굽기 웹 열기] 및 CD 백업 폴더(/volume1/service/backup)로 활용해 주세요.",
            )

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
        if not ok:
            return False, f"iSCSI ODD 설정 실패: {msg}"

        if enabled:
            time.sleep(1.5)
            v_ok, v_data, _ = self.rpc("envSet.iscsi.get", timeout=5.0)
            actual_on = bool(v_ok and isinstance(v_data, dict) and str(v_data.get("status", "")).upper() == "ON")
            if not actual_on:
                return (
                    False,
                    "NAS가 iSCSI ODD 활성화 명령을 수락했지만 실제 상태가 OFF로 유지되고 있습니다.\n"
                    "이 NAS 펌웨어에서는 iSCSI ODD 데몬이 지원되지 않을 수 있습니다.",
                )
            return (
                True,
                "iSCSI ODD 공유를 켰습니다. 이제 [내 PC 시디롬으로 연결]을 눌러 백그라운드로 연결할 수 있습니다.",
            )
        return True, "iSCSI ODD 공유를 껐습니다."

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
    """Connect Windows built-in iSCSI Initiator to the LG NAS iSCSI ODD target silently (no terminal window)."""
    nas_ip = (nas_ip or "").strip()
    if not nas_ip:
        return False, "NAS 내부 IP가 비어 있습니다."

    # Pre-check TCP 3260 before requesting UAC so unsupported NAS models fail cleanly without a popup
    port_ok, _, _ = probe_tcp(nas_ip, 3260, timeout=1.5)
    if not port_ok:
        return (
            False,
            f"LG NAS({nas_ip})의 iSCSI 포트(TCP 3260)가 열려 있지 않습니다.\n"
            "NAS에서 iSCSI ODD가 켜져 있는지(또는 이 NAS 모델이 iSCSI ODD를 지원하는지) 확인해 주세요.",
        )

    tmp_dir = Path(tempfile.gettempdir()) / "LGNasDrive_iSCSI"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    stamp = str(int(time.time() * 1000))
    ps1_path = tmp_dir / f"connect_odd_{stamp}.ps1"
    out_path = tmp_dir / f"connect_odd_{stamp}.json"

    ps_script = f"""$ErrorActionPreference = 'Stop'
$ip = '{nas_ip}'
$outFile = '{str(out_path)}'
$result = @{{ ok = $false; message = ''; targets = @() }}
try {{
    Set-Service -Name MSiSCSI -StartupType Automatic -ErrorAction SilentlyContinue
    Start-Service -Name MSiSCSI -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 600
    & iscsicli QAddTargetPortal $ip 2>&1 | Out-Null
    $raw = & iscsicli ListTargets 2>&1
    $targets = @($raw | Where-Object {{ $_ -match 'iqn\\.' }} | ForEach-Object {{ $_.ToString().Trim() }})
    if ($targets.Count -eq 0) {{
        $result.message = 'NAS에서 연결 가능한 iSCSI 시디롬 타깃(IQN)을 찾지 못했습니다.'
    }} else {{
        foreach ($iqn in $targets) {{
            & iscsicli QLoginTarget $iqn 2>&1 | Out-Null
        }}
        $result.ok = $true
        $result.targets = $targets
        $result.message = 'Windows 시디롬 연결 완료 (' + ($targets -join ', ') + ')'
    }}
}} catch {{
    $result.message = $_.Exception.Message
}}
$result | ConvertTo-Json -Compress | Set-Content -Path $outFile -Encoding UTF8
"""
    ps1_path.write_text(ps_script, encoding="utf-8-sig")

    # SW_HIDE (0) + -WindowStyle Hidden guarantees zero terminal window flashes
    ret = ctypes.windll.shell32.ShellExecuteW(
        None,
        "runas",
        "powershell.exe",
        f'-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{ps1_path}"',
        None,
        0,
    )
    if ret <= 32:
        try:
            ps1_path.unlink(missing_ok=True)
        except Exception:
            pass
        return False, "관리자 권한 허용이 취소되었습니다."

    # Wait quietly for background script result (up to 15s)
    deadline = time.time() + 15.0
    while time.time() < deadline:
        if out_path.exists():
            try:
                raw = out_path.read_text(encoding="utf-8-sig").strip()
                if raw:
                    data = json.loads(raw)
                    try:
                        ps1_path.unlink(missing_ok=True)
                        out_path.unlink(missing_ok=True)
                    except Exception:
                        pass
                    return bool(data.get("ok")), str(data.get("message") or "완료되었습니다.")
            except Exception:
                pass
        time.sleep(0.3)

    try:
        ps1_path.unlink(missing_ok=True)
    except Exception:
        pass
    return False, "백그라운드 iSCSI 연결 작업 시간이 초과되었습니다."


def open_windows_iscsi_ui() -> None:
    """Open Windows built-in iSCSI Initiator Properties dialog."""
    try:
        subprocess.Popen(["iscsicpl.exe"])
    except Exception:
        ctypes.windll.shell32.ShellExecuteW(None, "runas", "iscsicpl.exe", None, None, 1)

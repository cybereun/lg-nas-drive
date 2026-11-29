"""Windows HKCU Run registry auto-start helper."""

from __future__ import annotations

import sys
import winreg

from .constants import RUN_REG_PATH, RUN_REG_VALUE


def get_launch_command(minimized: bool = True) -> str:
    """Return the exact command line to register in Windows startup."""
    flag = " --minimized" if minimized else ""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"{flag}'
    # Running from Python source
    script_path = sys.argv[0]
    pythonw = sys.executable.replace("python.exe", "pythonw.exe")
    return f'"{pythonw}" "{script_path}"{flag}'


def is_autostart_enabled() -> bool:
    """Check whether Windows auto-start registry entry exists."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, RUN_REG_VALUE)
            return bool(val)
    except FileNotFoundError:
        return False
    except OSError:
        return False


def set_autostart(enabled: bool, minimized: bool = True) -> tuple[bool, str]:
    """Enable or disable Windows startup launch for the current user."""
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            RUN_REG_PATH,
            0,
            winreg.KEY_SET_VALUE | winreg.KEY_READ,
        ) as key:
            if enabled:
                cmd = get_launch_command(minimized=minimized)
                winreg.SetValueEx(key, RUN_REG_VALUE, 0, winreg.REG_SZ, cmd)
                return True, "윈도우 시작 시 자동 실행이 설정되었습니다."
            try:
                winreg.DeleteValue(key, RUN_REG_VALUE)
            except FileNotFoundError:
                pass
            return True, "윈도우 시작 시 자동 실행이 해제되었습니다."
    except OSError as exc:
        return False, f"시작프로그램 설정 실패: {exc}"

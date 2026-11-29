"""Build script: compiles LGNasDrive.exe (PyInstaller) and LG_NAS_Drive_Setup.exe (Inno Setup)."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from lgnas.assets import save_ico_file  # noqa: E402

LOCAL_BUILD_ROOT = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "LGNasDriveBuild"
VENDOR_CACHE = LOCAL_BUILD_ROOT / "vendor"
STAGE_DIR = LOCAL_BUILD_ROOT / "stage"
WORK_DIR = LOCAL_BUILD_ROOT / "pyinstaller_work"
RELEASE_DIR = PROJECT_ROOT / "dist_release"


def find_iscc() -> Path | None:
    candidates = [
        Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
        Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
        LOCAL_BUILD_ROOT / "InnoSetup6" / "ISCC.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    which = shutil.which("iscc") or shutil.which("ISCC")
    return Path(which) if which else None


def locate_vendor_files() -> tuple[Path, Path]:
    rclone = VENDOR_CACHE / "rclone.exe"
    if not rclone.is_file():
        rclone = PROJECT_ROOT / "vendor" / "rclone.exe"
    if not rclone.is_file():
        raise FileNotFoundError("rclone.exe not found in vendor cache.")

    msis = sorted(VENDOR_CACHE.glob("winfsp-*.msi"), reverse=True)
    if not msis:
        msis = sorted((PROJECT_ROOT / "vendor").glob("winfsp-*.msi"), reverse=True)
    if not msis:
        raise FileNotFoundError("winfsp-*.msi not found in vendor cache.")

    return rclone, msis[0]


def main() -> int:
    print("=== [1/4] Preparing staging directories & generating app.ico ===")
    if STAGE_DIR.exists():
        shutil.rmtree(STAGE_DIR, ignore_errors=True)
    STAGE_DIR.mkdir(parents=True, exist_ok=True)
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    RELEASE_DIR.mkdir(parents=True, exist_ok=True)

    ico_path = STAGE_DIR / "app.ico"
    save_ico_file(ico_path)
    print(f"Generated icon: {ico_path}")

    rclone_exe, winfsp_msi = locate_vendor_files()
    print(f"Using rclone: {rclone_exe}")
    print(f"Using WinFsp: {winfsp_msi}")

    print("\n=== [2/4] Building standalone LGNasDrive.exe with PyInstaller ===")
    pyinstaller_cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--onedir",
        "--name",
        "LGNasDrive",
        "--icon",
        str(ico_path),
        "--distpath",
        str(STAGE_DIR),
        "--workpath",
        str(WORK_DIR),
        "--specpath",
        str(WORK_DIR),
        "--hidden-import",
        "win32wnet",
        "--exclude-module",
        "PySide6.QtWebEngineCore",
        "--exclude-module",
        "PySide6.QtWebEngineWidgets",
        "--exclude-module",
        "PySide6.QtQml",
        "--exclude-module",
        "PySide6.QtQuick",
        "--exclude-module",
        "PySide6.QtPdf",
        "--exclude-module",
        "PySide6.Qt3DCore",
        "--exclude-module",
        "PySide6.QtMultimedia",
        "--exclude-module",
        "matplotlib",
        "--exclude-module",
        "numpy",
        "--exclude-module",
        "pandas",
        "--exclude-module",
        "scipy",
        "--exclude-module",
        "cv2",
        "--exclude-module",
        "torch",
        str(PROJECT_ROOT / "main.py"),
    ]
    subprocess.run(pyinstaller_cmd, check=True)

    print("\n=== [3/4] Staging vendor binaries ===")
    stage_vendor = STAGE_DIR / "vendor"
    stage_vendor.mkdir(parents=True, exist_ok=True)
    shutil.copy2(rclone_exe, stage_vendor / "rclone.exe")
    shutil.copy2(winfsp_msi, stage_vendor / winfsp_msi.name)

    # Also copy rclone.exe into the staged portable folder so LGNasDrive.exe runs directly
    portable_vendor = STAGE_DIR / "LGNasDrive" / "vendor"
    portable_vendor.mkdir(parents=True, exist_ok=True)
    shutil.copy2(rclone_exe, portable_vendor / "rclone.exe")
    shutil.copy2(winfsp_msi, portable_vendor / winfsp_msi.name)

    print("\n=== [4/4] Building LG_NAS_Drive_Setup.exe with Inno Setup ===")
    iscc = find_iscc()
    if not iscc:
        print("WARNING: Inno Setup (ISCC.exe) not found! Skipping Setup.exe packaging.")
        return 2

    iss_file = PROJECT_ROOT / "installer" / "LGNasDrive.iss"
    iscc_cmd = [
        str(iscc),
        f"/DStageDir={STAGE_DIR}",
        f"/DOutputDir={LOCAL_BUILD_ROOT / 'output'}",
        f"/DWinFspMsiName={winfsp_msi.name}",
        str(iss_file),
    ]
    subprocess.run(iscc_cmd, check=True)

    built_setup = LOCAL_BUILD_ROOT / "output" / "LG_NAS_Drive_Setup.exe"
    final_setup = RELEASE_DIR / "LG_NAS_Drive_Setup.exe"
    shutil.copy2(built_setup, final_setup)
    print(f"\nSUCCESS! Installer created at: {final_setup} ({final_setup.stat().st_size / (1024*1024):.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

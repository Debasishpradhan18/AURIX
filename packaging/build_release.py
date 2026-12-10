"""Build reproducible Windows deliverables: dist/AURIX.exe and installer/AURIX_Setup.exe."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys


REPO_ROOT = Path(__file__).resolve().parents[1]
ASSETS_ICON = REPO_ROOT / "aurix" / "ui" / "assets" / "AURIX.ico"
VERSION_FILE = REPO_ROOT / "packaging" / "version_info.txt"


def _write_version_info() -> Path:
    VERSION_FILE.parent.mkdir(parents=True, exist_ok=True)
    VERSION_FILE.write_text(
        """VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=(1, 0, 0, 0),
    prodvers=(1, 0, 0, 0),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable(
        '040904B0',
        [
          StringStruct('CompanyName', 'AURIX Project'),
          StringStruct('FileDescription', 'AURIX AI 1.0.0 — Voice-First Autonomous Windows Agent'),
          StringStruct('FileVersion', '1.0.0.0'),
          StringStruct('InternalName', 'AURIX'),
          StringStruct('OriginalFilename', 'AURIX.exe'),
          StringStruct('ProductName', 'AURIX AI'),
          StringStruct('ProductVersion', '1.0.0.0')
        ]
      )
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
""",
        encoding="utf-8",
    )
    return VERSION_FILE


def main() -> int:
    python_exe = sys.executable

    # 1. Generate multi-resolution icon
    subprocess.run([python_exe, str(REPO_ROOT / "packaging" / "generate_icon.py")], check=True, cwd=str(REPO_ROOT))
    vinfo = _write_version_info()

    # 2. Clean prior transient build artifacts (preserve nothing stale)
    for d in (REPO_ROOT / "build", REPO_ROOT / "dist", REPO_ROOT / "installer"):
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)

    # 3. Build dist/AURIX.exe (NO .env, NO workspace/*.db ever bundled!)
    aurix_cmd = [
        python_exe,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name",
        "AURIX",
        "--icon",
        str(ASSETS_ICON),
        "--version-file",
        str(vinfo),
        "--distpath",
        str(REPO_ROOT / "dist"),
        "--workpath",
        str(REPO_ROOT / "build" / "aurix"),
        "--specpath",
        str(REPO_ROOT / "build"),
        "--add-data",
        f"{REPO_ROOT / 'aurix' / 'ui' / 'qml'};aurix/ui/qml",
        "--add-data",
        f"{REPO_ROOT / 'aurix' / 'ui' / 'assets'};aurix/ui/assets",
        "--hidden-import",
        "sounddevice",
        "--hidden-import",
        "webrtcvad",
        "--hidden-import",
        "pptx",
        "--hidden-import",
        "docx",
        "--hidden-import",
        "pypdf",
        "--hidden-import",
        "uiautomation",
        "--hidden-import",
        "mss",
        str(REPO_ROOT / "main.py"),
    ]
    subprocess.run(aurix_cmd, check=True, cwd=str(REPO_ROOT))

    # 4. Build installer/AURIX_Setup.exe bundling ONLY clean dist/AURIX.exe + templates
    setup_cmd = [
        python_exe,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name",
        "AURIX_Setup",
        "--icon",
        str(ASSETS_ICON),
        "--version-file",
        str(vinfo),
        "--distpath",
        str(REPO_ROOT / "installer"),
        "--workpath",
        str(REPO_ROOT / "build" / "setup"),
        "--specpath",
        str(REPO_ROOT / "build"),
        "--add-data",
        f"{REPO_ROOT / 'dist' / 'AURIX.exe'};payload",
        "--add-data",
        f"{REPO_ROOT / '.env.example'};payload",
        "--add-data",
        f"{REPO_ROOT / 'LICENSE'};payload",
        "--add-data",
        f"{REPO_ROOT / 'README.md'};payload",
        str(REPO_ROOT / "packaging" / "setup_installer.py"),
    ]
    subprocess.run(setup_cmd, check=True, cwd=str(REPO_ROOT))

    print("Built dist/AURIX.exe ->", (REPO_ROOT / "dist" / "AURIX.exe").stat().st_size, "bytes")
    print("Built installer/AURIX_Setup.exe ->", (REPO_ROOT / "installer" / "AURIX_Setup.exe").stat().st_size, "bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

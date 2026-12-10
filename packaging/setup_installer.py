"""AURIX AI 1.0.0 Windows Setup & Uninstaller (user-scope, zero developer secrets)."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

try:
    import winreg
except ImportError:  # pragma: no cover
    winreg = None  # type: ignore[assignment]


_UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\AURIX"
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_STARTUP_VALUE = "AURIX_Desktop_Agent"


def _default_install_dir() -> Path:
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    base = Path(local_app) if local_app else (Path.home() / "AppData" / "Local")
    return base / "Programs" / "AURIX"


def _payload_root() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        cand = Path(meipass) / "payload"
        if cand.is_dir():
            return cand
    return Path(__file__).resolve().parents[1]


def _create_shortcut(shortcut_path: Path, target_path: Path, working_dir: Path, icon_path: Path | None = None, args: str = "") -> None:
    if os.name != "nt":
        return
    shortcut_path.parent.mkdir(parents=True, exist_ok=True)
    sc_s = str(shortcut_path).replace("'", "''")
    tg_s = str(target_path).replace("'", "''")
    wd_s = str(working_dir).replace("'", "''")
    ic_s = str(icon_path or target_path).replace("'", "''")
    ar_s = args.replace("'", "''")
    ps = (
        f"$ws = New-Object -ComObject WScript.Shell; "
        f"$s = $ws.CreateShortcut('{sc_s}'); "
        f"$s.TargetPath = '{tg_s}'; "
        f"$s.WorkingDirectory = '{wd_s}'; "
        f"$s.Arguments = '{ar_s}'; "
        f"$s.IconLocation = '{ic_s}'; "
        f"$s.Save()"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
        check=False,
        timeout=15,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _shortcut_locations() -> tuple[Path, Path]:
    user_prof = Path(os.environ.get("USERPROFILE", str(Path.home())))
    desktop_lnk = user_prof / "Desktop" / "AURIX AI.lnk"
    app_data = Path(os.environ.get("APPDATA", str(user_prof / "AppData" / "Roaming")))
    start_menu_dir = app_data / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "AURIX"
    return desktop_lnk, start_menu_dir


def perform_install(
    install_dir: Path,
    *,
    create_shortcuts: bool = True,
    register_startup: bool = False,
    register_uninstall: bool = True,
) -> dict[str, object]:
    """Install AURIX.exe and safe template files cleanly into install_dir."""
    payload = _payload_root()
    exe_src = payload / "AURIX.exe"
    if not exe_src.is_file():
        dist_cand = Path(__file__).resolve().parents[1] / "dist" / "AURIX.exe"
        if dist_cand.is_file():
            exe_src = dist_cand
    if not exe_src.is_file():
        raise FileNotFoundError(f"AURIX.exe payload not found at {exe_src}")

    install_dir = Path(install_dir).resolve()
    install_dir.mkdir(parents=True, exist_ok=True)
    exe_dst = install_dir / "AURIX.exe"
    shutil.copy2(exe_src, exe_dst)

    copied = ["AURIX.exe"]
    for extra_name in (".env.example", "LICENSE", "README.md"):
        src = payload / extra_name
        if not src.is_file():
            repo_cand = Path(__file__).resolve().parents[1] / extra_name
            if repo_cand.is_file():
                src = repo_cand
        if src.is_file():
            shutil.copy2(src, install_dir / extra_name)
            copied.append(extra_name)

    uninst_exe = install_dir / "AURIX_Uninstaller.exe"
    if getattr(sys, "frozen", False):
        shutil.copy2(Path(sys.executable), uninst_exe)
        copied.append("AURIX_Uninstaller.exe")

    if create_shortcuts:
        desktop_lnk, start_menu_dir = _shortcut_locations()
        _create_shortcut(desktop_lnk, exe_dst, install_dir, args="--gui")
        _create_shortcut(start_menu_dir / "AURIX AI.lnk", exe_dst, install_dir, args="--gui")
        if uninst_exe.is_file():
            _create_shortcut(
                start_menu_dir / "Uninstall AURIX AI.lnk",
                uninst_exe,
                install_dir,
                args=f'--uninstall --install-dir "{install_dir}"',
            )

    if register_uninstall and os.name == "nt" and winreg is not None:
        try:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _UNINSTALL_KEY) as k:
                winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ, "AURIX AI 1.0.0")
                winreg.SetValueEx(k, "DisplayVersion", 0, winreg.REG_SZ, "1.0.0")
                winreg.SetValueEx(k, "Publisher", 0, winreg.REG_SZ, "AURIX Project")
                winreg.SetValueEx(k, "InstallLocation", 0, winreg.REG_SZ, str(install_dir))
                winreg.SetValueEx(k, "DisplayIcon", 0, winreg.REG_SZ, str(exe_dst))
                uninst_cmd = (
                    f'"{uninst_exe}" --uninstall --install-dir "{install_dir}"'
                    if uninst_exe.is_file()
                    else f'"{exe_dst}" --help'
                )
                winreg.SetValueEx(k, "UninstallString", 0, winreg.REG_SZ, uninst_cmd)
                winreg.SetValueEx(k, "NoModify", 0, winreg.REG_DWORD, 1)
                winreg.SetValueEx(k, "NoRepair", 0, winreg.REG_DWORD, 1)
        except OSError:
            pass

    if register_startup and os.name == "nt" and winreg is not None:
        try:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as rk:
                winreg.SetValueEx(rk, _STARTUP_VALUE, 0, winreg.REG_SZ, f'"{exe_dst}" --gui --minimized')
        except OSError:
            pass

    return {
        "install_dir": str(install_dir),
        "exe_path": str(exe_dst),
        "files_installed": copied,
        "shortcuts_created": create_shortcuts,
    }


def perform_uninstall(install_dir: Path, *, remove_shortcuts: bool = True, clean_registry: bool = True) -> dict[str, object]:
    """Remove AURIX installation artifacts cleanly."""
    install_dir = Path(install_dir).resolve()
    removed: list[str] = []

    if remove_shortcuts and os.name == "nt":
        desktop_lnk, start_menu_dir = _shortcut_locations()
        if desktop_lnk.is_file():
            desktop_lnk.unlink(missing_ok=True)
            removed.append(str(desktop_lnk))
        if start_menu_dir.is_dir():
            shutil.rmtree(start_menu_dir, ignore_errors=True)
            removed.append(str(start_menu_dir))

    if clean_registry and os.name == "nt" and winreg is not None:
        for key_path, val in ((_RUN_KEY, _STARTUP_VALUE),):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as rk:
                    winreg.DeleteValue(rk, val)
            except OSError:
                pass
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, _UNINSTALL_KEY)
        except OSError:
            pass

    for fname in ("AURIX.exe", ".env.example", "LICENSE", "README.md"):
        fpath = install_dir / fname
        if fpath.is_file():
            fpath.unlink(missing_ok=True)
            removed.append(str(fpath))

    uninst_self = install_dir / "AURIX_Uninstaller.exe"
    if uninst_self.is_file() and Path(sys.executable).resolve() != uninst_self.resolve():
        uninst_self.unlink(missing_ok=True)
        removed.append(str(uninst_self))

    if install_dir.is_dir() and not any(install_dir.iterdir()):
        install_dir.rmdir()

    return {"install_dir": str(install_dir), "removed": removed}


def _launch_gui_installer(default_dir: Path) -> int:
    from PySide6.QtWidgets import (
        QApplication,
        QCheckBox,
        QDialog,
        QFileDialog,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QMessageBox,
        QPushButton,
        QVBoxLayout,
    )

    app = QApplication.instance() or QApplication(sys.argv)
    dlg = QDialog()
    dlg.setWindowTitle("AURIX AI 1.0.0 — Windows Setup")
    dlg.setMinimumWidth(520)
    dlg.setStyleSheet(
        "QDialog { background-color: #05070D; color: #E6F1FF; } "
        "QLabel { color: #E6F1FF; } "
        "QLineEdit { background: #111829; color: #E6F1FF; border: 1px solid #1E2B45; padding: 6px; border-radius: 6px; } "
        "QPushButton { background: #111829; color: #E6F1FF; border: 1px solid #00F0FF; padding: 8px 14px; border-radius: 6px; }"
    )

    lay = QVBoxLayout(dlg)
    lay.setSpacing(12)
    title = QLabel("Install AURIX AI 1.0.0")
    title.setStyleSheet("font-size: 20px; font-weight: 800; color: #00F0FF;")
    sub = QLabel(
        "Advanced Unified Reasoning & Intelligent eXecution\n"
        "You speak. Aurix executes. (No developer keys or personal databases included.)"
    )
    lay.addWidget(title)
    lay.addWidget(sub)

    dir_row = QHBoxLayout()
    ed_dir = QLineEdit(str(default_dir))
    btn_browse = QPushButton("Browse...")
    btn_browse.clicked.connect(
        lambda: ed_dir.setText(QFileDialog.getExistingDirectory(dlg, "Choose Install Directory", ed_dir.text()) or ed_dir.text())
    )
    dir_row.addWidget(ed_dir, stretch=1)
    dir_row.addWidget(btn_browse)
    lay.addLayout(dir_row)

    chk_sc = QCheckBox("Create Desktop and Start Menu shortcuts")
    chk_sc.setChecked(True)
    chk_startup = QCheckBox("Launch AURIX minimized at Windows sign-in (optional)")
    chk_startup.setChecked(False)
    chk_launch = QCheckBox("Launch AURIX 1.0 after installation completes")
    chk_launch.setChecked(True)
    lay.addWidget(chk_sc)
    lay.addWidget(chk_startup)
    lay.addWidget(chk_launch)

    btn_row = QHBoxLayout()
    btn_row.addStretch(1)
    btn_cancel = QPushButton("Cancel")
    btn_install = QPushButton("Install AURIX 1.0")
    btn_cancel.clicked.connect(dlg.reject)

    def _run_install() -> None:
        try:
            res = perform_install(
                Path(ed_dir.text().strip() or str(default_dir)),
                create_shortcuts=chk_sc.isChecked(),
                register_startup=chk_startup.isChecked(),
                register_uninstall=True,
            )
            QMessageBox.information(dlg, "AURIX Installed", f"Installed AURIX AI 1.0.0 to:\n{res['install_dir']}")
            if chk_launch.isChecked():
                subprocess.Popen([str(res["exe_path"]), "--gui"])
            dlg.accept()
        except Exception as exc:
            QMessageBox.critical(dlg, "Installation Error", str(exc))

    btn_install.clicked.connect(_run_install)
    btn_row.addWidget(btn_cancel)
    btn_row.addWidget(btn_install)
    lay.addLayout(btn_row)
    return int(dlg.exec())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AURIX AI 1.0.0 Installer & Uninstaller")
    parser.add_argument("--silent", action="store_true", help="Run unattended installation.")
    parser.add_argument("--uninstall", action="store_true", help="Uninstall AURIX cleanly.")
    parser.add_argument("--install-dir", default=str(_default_install_dir()), help="Target install directory.")
    parser.add_argument("--no-shortcuts", action="store_true", help="Skip Desktop & Start Menu shortcuts.")
    parser.add_argument("--no-registry", action="store_true", help="Skip Windows HKCU Uninstall registry entry.")
    parser.add_argument("--startup", action="store_true", help="Opt in to Windows sign-in startup.")
    args = parser.parse_args(argv)

    target_dir = Path(args.install_dir)
    if args.uninstall:
        res = perform_uninstall(
            target_dir,
            remove_shortcuts=not args.no_shortcuts,
            clean_registry=not args.no_registry,
        )
        print(f"Uninstalled AURIX from {res['install_dir']} (removed {len(res['removed'])} entries).")
        return 0

    if args.silent:
        res = perform_install(
            target_dir,
            create_shortcuts=not args.no_shortcuts,
            register_startup=args.startup,
            register_uninstall=not args.no_registry,
        )
        print(f"Installed AURIX to {res['install_dir']} ({len(res['files_installed'])} files).")
        return 0

    return _launch_gui_installer(target_dir)


if __name__ == "__main__":
    raise SystemExit(main())

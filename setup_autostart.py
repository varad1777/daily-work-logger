"""Create or remove Windows Startup and Desktop shortcuts for Daily Work Logger."""

from __future__ import annotations

import argparse
import os
import subprocess
from pathlib import Path

from app import create_tray_image

APP_DIR = Path(__file__).resolve().parent
STARTUP_SHORTCUT_NAME = "DailyWorkLogger.lnk"
DESKTOP_SHORTCUT_NAME = "Daily Work Logger.lnk"


def get_startup_shortcut_path() -> Path:
    appdata = os.environ.get("APPDATA", "")
    if not appdata:
        raise RuntimeError("APPDATA environment variable is not set.")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / STARTUP_SHORTCUT_NAME


def get_desktop_shortcut_path() -> Path:
    res = subprocess.run(
        ["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"],
        check=True,
        capture_output=True,
        text=True,
    )
    desktop_dir = res.stdout.strip()
    if not desktop_dir:
        raise RuntimeError("Could not resolve Windows Desktop folder.")
    return Path(desktop_dir) / DESKTOP_SHORTCUT_NAME


def ensure_icon_file() -> Path:
    ico_path = APP_DIR / "data" / "app_icon.ico"
    ico_path.parent.mkdir(parents=True, exist_ok=True)
    img = create_tray_image()
    img.save(ico_path, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])
    return ico_path


def _create_shortcut(shortcut_path: Path, target_exe: Path, arguments: str, icon_path: Path) -> Path:
    shortcut_path.parent.mkdir(parents=True, exist_ok=True)
    ps_script = f"""
$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut('{str(shortcut_path).replace("'", "''")}')
$Shortcut.TargetPath = '{str(target_exe).replace("'", "''")}'
$Shortcut.Arguments = '{arguments.replace("'", "''")}'
$Shortcut.WorkingDirectory = '{str(APP_DIR).replace("'", "''")}'
$Shortcut.IconLocation = '{str(icon_path).replace("'", "''")},0'
$Shortcut.Description = 'Daily Work Logger'
$Shortcut.Save()
"""
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
        check=True,
    )
    return shortcut_path


def install_shortcuts(*, startup: bool = True, desktop: bool = True) -> dict[str, Path]:
    pythonw = APP_DIR / ".venv" / "Scripts" / "pythonw.exe"
    if not pythonw.exists():
        raise FileNotFoundError(f"Virtual environment pythonw.exe not found at: {pythonw}")

    ico_path = ensure_icon_file()
    created: dict[str, Path] = {}
    if startup:
        created["startup"] = _create_shortcut(get_startup_shortcut_path(), pythonw, "app.py", ico_path)
    if desktop:
        created["desktop"] = _create_shortcut(
            get_desktop_shortcut_path(), pythonw, "app.py --open-dashboard", ico_path
        )
    return created


def remove_shortcuts() -> dict[str, bool]:
    removed: dict[str, bool] = {}
    for label, path in [("startup", get_startup_shortcut_path()), ("desktop", get_desktop_shortcut_path())]:
        if path.exists():
            path.unlink()
            removed[label] = True
        else:
            removed[label] = False
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description="Configure Windows Startup and Desktop shortcuts")
    parser.add_argument("--remove", action="store_true", help="Remove Startup and Desktop shortcuts")
    parser.add_argument("--desktop-only", action="store_true", help="Create only the Desktop shortcut")
    parser.add_argument("--startup-only", action="store_true", help="Create only the Startup shortcut")
    args = parser.parse_args()

    if args.remove:
        res = remove_shortcuts()
        for kind, was_removed in res.items():
            print(f"{kind}: {'removed' if was_removed else 'not installed'}")
        return 0

    startup = not args.desktop_only
    desktop = not args.startup_only
    created = install_shortcuts(startup=startup, desktop=desktop)
    for kind, path in created.items():
        print(f"Installed {kind} shortcut at: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

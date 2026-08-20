from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent
LAUNCHER = ROOT / "friday_launcher.py"
PYTHONW = ROOT / ".venv" / "Scripts" / "pythonw.exe"
STARTUP = (
    Path(os.environ["APPDATA"])
    / "Microsoft"
    / "Windows"
    / "Start Menu"
    / "Programs"
    / "Startup"
)
STARTUP_FILE = STARTUP / "FRIDAY Double Clap Launcher.vbs"


def _vbs_quote(path: Path) -> str:
    # VBS uses doubled quotes to embed quotes inside a string.
    return str(path).replace('"', '""')


def install() -> int:
    if not LAUNCHER.exists():
        print(f"ERROR: {LAUNCHER.name} must be in the FRIDAY project root first.")
        return 1
    if not PYTHONW.exists():
        print("ERROR: .venv\\Scripts\\pythonw.exe was not found.")
        print("Activate/create FRIDAY's .venv first, then run this installer again.")
        return 1

    STARTUP.mkdir(parents=True, exist_ok=True)
    root = _vbs_quote(ROOT)
    py = _vbs_quote(PYTHONW)
    launcher = _vbs_quote(LAUNCHER)
    content = (
        'Set shell = CreateObject("WScript.Shell")\r\n'
        f'shell.CurrentDirectory = "{root}"\r\n'
        f'shell.Run """{py}"" ""{launcher}""", 0, False\r\n'
    )
    STARTUP_FILE.write_text(content, encoding="utf-8")

    # Start the silent listener immediately; it will also start automatically
    # at future Windows logins via the Startup VBS file.
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(
        [str(PYTHONW), str(LAUNCHER)],
        cwd=str(ROOT),
        creationflags=creationflags,
        close_fds=True,
    )

    print("FRIDAY double-clap startup launcher installed.")
    print(f"Startup file: {STARTUP_FILE}")
    print("The listener is running now. Close full FRIDAY, wait about 2 seconds, then clap twice.")
    return 0


def remove() -> int:
    STARTUP_FILE.unlink(missing_ok=True)
    print("Removed FRIDAY from Windows Startup.")
    print("If the launcher is already running, sign out/restart Windows or end friday_launcher.py in Task Manager.")
    return 0


if __name__ == "__main__":
    if "--remove" in sys.argv:
        raise SystemExit(remove())
    raise SystemExit(install())

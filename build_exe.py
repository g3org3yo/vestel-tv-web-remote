#!/usr/bin/env python3
"""Build a single-file executable with PyInstaller.

    pip install pyinstaller
    python build_exe.py

Result: dist/vestel-remote.exe (Windows) or dist/vestel-remote (Linux/macOS).
The web UI is embedded, so the binary runs on any machine without Python.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = "vestel-remote"


def main() -> int:
    probe = subprocess.run([sys.executable, "-m", "PyInstaller", "--version"],
                           capture_output=True, text=True)
    if probe.returncode != 0:
        print("PyInstaller is missing. Install it with:  pip install pyinstaller")
        return 1
    print("PyInstaller", probe.stdout.strip())

    sep = ";" if os.name == "nt" else ":"
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--onefile",
        "--clean",
        "--noconfirm",
        "--name", NAME,
        "--add-data", f"{ROOT / 'web'}{sep}web",
        "--hidden-import", "websockets",
        str(ROOT / "vestel_remote.py"),
    ]
    print(" ".join(cmd))
    result = subprocess.run(cmd, cwd=ROOT)
    if result.returncode == 0:
        suffix = ".exe" if os.name == "nt" else ""
        print(f"\nDone: {ROOT / 'dist' / (NAME + suffix)}")
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())

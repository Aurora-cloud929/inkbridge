"""
Build standalone binaries / desktop apps using PyInstaller:
  - Windows : dist/inkbridge.exe (CLI) and dist/InkBridge-GUI.exe (windowed GUI)
  - macOS   : dist/inkbridge (CLI) and dist/InkBridge.app (desktop app)
  - Linux   : dist/inkbridge (CLI) and dist/inkbridge-gui (GUI)

Usage:
  pip install -e ".[dev,onenote]"
  python scripts/build_binary.py [--cli-only | --gui-only]
"""

from __future__ import annotations

import argparse
import platform
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
DIST_DIR = REPO_ROOT / "dist"
BUILD_DIR = REPO_ROOT / "build"


def run(cmd: list[str]) -> None:
    print("+", " ".join(cmd))
    subprocess.run(cmd, check=True, cwd=str(REPO_ROOT))


def build_cli() -> None:
    entry = REPO_ROOT / "scripts" / "_entry_cli.py"
    entry.write_text("from inkbridge.cli import main\nraise SystemExit(main())\n", encoding="utf-8")
    try:
        run(
            [
                sys.executable,
                "-m",
                "PyInstaller",
                "--noconfirm",
                "--clean",
                "--onefile",
                "--name",
                "inkbridge",
                "--paths",
                str(SRC_DIR),
                "--collect-submodules",
                "inkbridge",
                "--collect-data",
                "inkbridge",
                "--collect-submodules",
                "pypdf",
                str(entry),
            ]
        )
    finally:
        entry.unlink(missing_ok=True)


def build_gui() -> None:
    entry = REPO_ROOT / "scripts" / "_entry_gui.py"
    entry.write_text("from inkbridge.gui import main\nraise SystemExit(main())\n", encoding="utf-8")
    sys_name = platform.system()
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--paths",
        str(SRC_DIR),
        "--collect-submodules",
        "inkbridge",
        "--collect-data",
        "inkbridge",
        "--collect-submodules",
        "pypdf",
    ]
    if sys_name == "Darwin":
        cmd += ["--name", "InkBridge-GUI", "--osx-bundle-identifier", "io.github.inkbridge.app"]
    elif sys_name == "Windows":
        cmd += ["--onefile", "--name", "InkBridge-GUI"]
    else:
        cmd += ["--onefile", "--name", "inkbridge-gui"]
    cmd.append(str(entry))
    try:
        run(cmd)
    finally:
        entry.unlink(missing_ok=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli-only", action="store_true")
    ap.add_argument("--gui-only", action="store_true")
    ap.add_argument("--clean", action="store_true")
    args = ap.parse_args()

    if args.clean:
        shutil.rmtree(DIST_DIR, ignore_errors=True)
        shutil.rmtree(BUILD_DIR, ignore_errors=True)

    if not args.gui_only:
        build_cli()
    if not args.cli_only:
        build_gui()
    print(f"Build artifacts ready in: {DIST_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

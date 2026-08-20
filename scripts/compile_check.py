#!/usr/bin/env python3
"""Byte-compile every .py file in the project. Exits non-zero on the first
SyntaxError. This is the minimum sanity check that can run without Windows,
network access, or any of the optional third-party packages installed."""
from __future__ import annotations

import py_compile
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".venv", "venv", "__pycache__", ".git"}


def main() -> int:
    failures = []
    for path in ROOT.rglob("*.py"):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        try:
            py_compile.compile(str(path), doraise=True)
        except py_compile.PyCompileError as exc:
            failures.append((path, str(exc)))

    if failures:
        print(f"{len(failures)} file(s) failed to compile:\n")
        for path, err in failures:
            print(f"--- {path} ---\n{err}\n")
        return 1

    print("All files compiled successfully.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

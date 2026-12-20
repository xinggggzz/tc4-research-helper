"""
main.py - Entry point for TC4 Research Helper (by amer).
"""

from __future__ import annotations

import os
import sys

# Ensure local directory is importable regardless of launch working directory (supports PyInstaller frozen exe)
if getattr(sys, "frozen", False):
    _THIS_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
else:
    _THIS_DIR = os.path.dirname(os.path.abspath(__file__))

if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from win32_bridge import init_dpi_awareness

init_dpi_awareness()

from app import run_app


if __name__ == "__main__":
    run_app()

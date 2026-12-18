#!/usr/bin/env python3
"""Запуск десктопного приложения «Парсер меню кафе» (tkinter).

Из исходников:  python run_gui.py
Собранный .exe: CafeMenuParser.exe в корне проекта (см. build_exe.py).
"""
from __future__ import annotations

import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    ROOT = Path(__file__).resolve().parent
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

from cafeparser.gui.app import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())

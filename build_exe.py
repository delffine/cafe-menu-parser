#!/usr/bin/env python3
"""Сборка десктопного приложения в один файл CafeMenuParser.exe (PyInstaller).

Запуск:  python build_exe.py
Результат: CafeMenuParser.exe в корне проекта (рядом с ним лежат .env, groups.txt и data/).
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = "CafeMenuParser"
ICON = ROOT / "assets" / "app.ico"


def ensure_icon() -> bool:
    """Рисует простую иконку (чашка кофе на оранжевом фоне), если её ещё нет."""
    if ICON.is_file():
        return True
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return False
    ICON.parent.mkdir(parents=True, exist_ok=True)
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    cream = (255, 246, 236, 255)
    draw.rounded_rectangle((10, 10, size - 10, size - 10), radius=52, fill=(200, 100, 42, 255))
    # блюдце и чашка
    draw.ellipse((44, 168, 212, 220), fill=cream)
    draw.rounded_rectangle((74, 104, 172, 176), radius=18, fill=cream)
    draw.ellipse((74, 96, 172, 128), fill=cream)
    draw.ellipse((120, 108, 152, 144), fill=(94, 56, 34, 255))  # кофе
    draw.arc((158, 112, 208, 164), start=280, end=80, fill=cream, width=12)  # ручка
    # пар
    for x in (100, 124, 148):
        draw.line((x, 84, x - 10, 58), fill=cream, width=9)
    img.save(ICON, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
    return True


def main() -> int:
    try:
        import PyInstaller.__main__  # noqa: F401
    except ImportError:
        print("PyInstaller не установлен. Выполните: python -m pip install pyinstaller")
        return 2

    icon_ok = ensure_icon()
    args = [
        str(ROOT / "run_gui.py"),
        "--name", NAME,
        "--onefile",
        "--windowed",
        "--noconfirm",
        "--clean",
        "--distpath", str(ROOT),
        "--workpath", str(ROOT / "build" / "pyinstaller"),
        "--specpath", str(ROOT / "build"),
        "--hidden-import", "PIL._tkinter_finder",
        "--exclude-module", "numpy",
        "--exclude-module", "pytest",
        "--exclude-module", "setuptools",
        "--exclude-module", "pip",
        # PDF рендерится через pypdfium2; тяжёлый PyMuPDF в сборку не включаем
        "--exclude-module", "pymupdf",
        "--exclude-module", "fitz",
    ]
    if icon_ok:
        args += ["--icon", str(ICON)]

    print("Сборка", NAME + ".exe ...")
    import PyInstaller.__main__ as pyi

    pyi.run(args)

    exe = ROOT / f"{NAME}.exe"
    if not exe.is_file():
        print("ОШИБКА: exe не найден после сборки")
        return 1
    print(f"Готово: {exe}  ({exe.stat().st_size / 1024 / 1024:.1f} МБ)")
    # промежуточные файлы сборки больше не нужны
    work = ROOT / "build" / "pyinstaller"
    if work.is_dir():
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

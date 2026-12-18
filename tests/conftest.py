"""Pytest-фикстуры проекта cafe_parser."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from helpers import FakeClock  # noqa: E402
from cafeparser.config import Settings  # noqa: E402


@pytest.fixture
def fake_clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def tmp_settings(tmp_path: Path) -> Settings:
    """Настройки, указывающие на временный каталог проекта."""
    return Settings(project_root=tmp_path, vk_token="test-service-token")


@pytest.fixture(scope="session")
def tk_session():
    """Один корневой Tk на всю сессию: повторные tk.Tk() в одном процессе нестабильны в Tk."""
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError as exc:  # pragma: no cover — нет дисплея
        pytest.skip(f"Tk недоступен: {exc}")
    root.withdraw()
    yield root
    try:
        root.destroy()
    except Exception:  # noqa: BLE001
        pass


@pytest.fixture
def tk_root(tk_session):
    """Отдельное окно (Toplevel) для каждого GUI-теста."""
    tk = pytest.importorskip("tkinter")
    win = tk.Toplevel(tk_session)
    win.withdraw()
    yield win
    try:
        win.destroy()
    except Exception:  # noqa: BLE001
        pass

"""Необязательные «живые» проверки против настоящего VK API.

Запуск:  set CAFE_PARSER_LIVE=1 && python -m pytest tests/test_live.py -v
По умолчанию пропускаются, чтобы обычный прогон тестов не зависел от сети и токена.
"""
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cafeparser.config import load_settings, require_vk_token  # noqa: E402
from cafeparser.runner import make_client  # noqa: E402
from cafeparser.vk_client import VKAuthError, VKError, VKMethodUnavailableError  # noqa: E402

live = pytest.mark.skipif(os.environ.get("CAFE_PARSER_LIVE") != "1", reason="CAFE_PARSER_LIVE=1 не задан")


@live
def test_live_resolve_group():
    settings = load_settings(ROOT)
    client = make_client(settings)
    try:
        require_vk_token(settings)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"нет токена: {exc}")
    group = client.resolve_group("surfcoffee")
    assert group["id"] == 464371
    assert group["screen_name"] == "surfcoffee"


@live
def test_live_market_accessible():
    settings = load_settings(ROOT)
    try:
        require_vk_token(settings)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"нет токена: {exc}")
    client = make_client(settings)
    try:
        page = next(client.iter_market_pages(-464371), None)
    except VKMethodUnavailableError as exc:
        pytest.skip(f"токен не имеет доступа к market.get: {exc}")
    except VKAuthError as exc:
        pytest.skip(f"токен недействителен: {exc}")
    except VKError as exc:
        pytest.skip(f"VK API недоступен: {exc}")
    assert page is not None
    assert isinstance(page.total, int)

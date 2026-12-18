"""Общие помощники для тестов (фейки транспорта, фикстуры-ответы)."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FIXTURES = Path(__file__).parent / "fixtures"

# Минимальные «валидные» сигнатуры изображений для проверки загрузчика.
FAKE_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16 + b"\xff\xd9"
FAKE_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeClock:
    """Управляемые часы: sleep записывается и сдвигает время."""

    def __init__(self) -> None:
        self.t = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


class FakeHTTP:
    """Подмена HTTP-транспорта VK API: маршруты по имени метода."""

    def __init__(self, routes: dict | None = None) -> None:
        self.routes = dict(routes or {})
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, url: str, params: dict, timeout: float) -> dict:
        method = url.rstrip("/").rsplit("/", 1)[-1]
        self.calls.append((method, dict(params)))
        handler = self.routes.get(method)
        if handler is None:
            raise AssertionError(f"Неожиданный вызов VK API: {method} с параметрами {params}")
        if callable(handler):
            return handler(dict(params))
        return handler

    def methods(self) -> list[str]:
        return [method for method, _ in self.calls]

    def calls_of(self, method: str) -> list[dict]:
        return [params for m, params in self.calls if m == method]


def default_routes() -> dict:
    """Маршруты по умолчанию: сообщество surfcoffee с тремя товарами на двух страницах."""
    return {
        "groups.getById": load_fixture("groups_get_by_id.json"),
        "market.getAlbums": load_fixture("market_get_albums.json"),
        "market.get": lambda p: (
            load_fixture("market_get_page1.json")
            if int(p.get("offset", 0)) == 0
            else load_fixture("market_get_page2.json")
        ),
    }


def error_envelope(code: int, message: str = "error") -> dict:
    return {"error": {"error_code": code, "error_msg": message}}


# ---------------------------------------------------------------- этап 2: меню и ИИ-заглушка


def s2_dish(
    id: int,
    title: str,
    price: float | None,
    *,
    description: str = "",
    albums: list[str] | None = None,
    category: str | None = None,
    weight: int | None = None,
    photos: list[dict] | None = None,
    availability: str = "available",
) -> dict:
    """Блюдо в формате JSON этапа 1 для тестов этапа 2."""
    price_text = None
    if price is not None:
        price_text = f"{int(price):,} ₽".replace(",", " ")
    return {
        "id": id,
        "owner_id": -1,
        "title": title,
        "description": description,
        "price": price,
        "old_price": None,
        "currency": "RUB" if price is not None else None,
        "price_text": price_text,
        "availability": availability,
        "category": category,
        "category_id": None,
        "albums": list(albums or []),
        "weight": weight,
        "url": f"https://vk.com/product-1_{id}",
        "photos": list(photos or []),
    }


def s2_photo(width: int, height: int, local_path: str | None = None) -> dict:
    return {
        "url": f"https://x.test/{width}x{height}.jpg",
        "width": width,
        "height": height,
        "local_path": local_path,
        "downloaded": bool(local_path),
    }


def s2_menu(name: str, screen_name: str, dishes: list[dict]) -> dict:
    """Меню заведения в формате JSON этапа 1 для тестов этапа 2."""
    return {
        "schema_version": 1,
        "parsed_at": "2026-01-15T10:00:00+00:00",
        "source": {"api": "vk", "method": "market.get", "api_version": "5.199", "group_input": screen_name},
        "venue": {
            "vk_group_id": 1,
            "owner_id": -1,
            "name": name,
            "screen_name": screen_name,
            "url": f"https://vk.com/{screen_name}",
            "description": "",
            "photo_url": None,
            "members_count": None,
        },
        "albums": [],
        "stats": {},
        "warnings": [],
        "dishes": dishes,
    }


def write_menu_file(menus_dir, screen_name: str, menu: dict) -> None:
    menus_dir = Path(menus_dir)
    menus_dir.mkdir(parents=True, exist_ok=True)
    (menus_dir / f"{screen_name}.json").write_text(
        json.dumps(menu, ensure_ascii=False, indent=2), encoding="utf-8"
    )


class FakeAI:
    """Скриптованный ИИ-клиент для тестов этапа 2 (без сети).

    Тип запроса определяется по маркеру в тексте промпта:
      "balance_score"   → оценка заведения (сбалансированность + описания);
      "common_dishes"   → поиск общих блюд;
      "ОЦЕНИ ПОЗИЦИИ"   → оценка качества описаний позиций.
    """

    def __init__(self, *, venue_scores=None, common_dishes=None, desc_scores=None, fail_on=None):
        from cafeparser.stage2.ai_client import AIUsage

        self.usage = AIUsage()
        self.model = "fake-model"
        self.venue_scores = dict(venue_scores or {})
        self.common_dishes = common_dishes
        self.desc_scores = dict(desc_scores or {})
        self.fail_on = set(fail_on or ())
        self.calls: list[tuple[str, str]] = []

    @staticmethod
    def kind(text: str) -> str:
        if "balance_score" in text:
            return "venue"
        if "common_dishes" in text:
            return "common"
        if "ОЦЕНИ ПОЗИЦИИ" in text:
            return "desc"
        return "unknown"

    def chat(self, messages, *, model=None, temperature=0.0, max_tokens=4000, json_mode=False):
        from cafeparser.stage2.ai_client import AIError

        text = messages[-1]["content"]
        kind = self.kind(text)
        self.calls.append((kind, text))
        self.usage.calls += 1
        if kind in self.fail_on:
            raise AIError(f"fake failure: {kind}")
        if kind == "venue":
            m = re.search(r"Заведение: «(.+?)»", text)
            name = m.group(1) if m else ""
            payload = self.venue_scores.get(
                name,
                {
                    "balance_score": 5,
                    "balance_comment": "средний ассортимент",
                    "description_score": 6,
                    "description_comment": "есть состав",
                },
            )
            if isinstance(payload, Exception):
                raise payload
            if isinstance(payload, str):
                return payload
            return json.dumps(payload, ensure_ascii=False)
        if kind == "common":
            if isinstance(self.common_dishes, Exception):
                raise self.common_dishes
            if isinstance(self.common_dishes, str):
                return self.common_dishes
            return json.dumps({"common_dishes": self.common_dishes or []}, ensure_ascii=False)
        if kind == "desc":
            keys = re.findall(r"\[([^\]\n]+)\] Блюдо:", text)
            out = []
            for key in keys:
                value = self.desc_scores.get(key, 7)
                if isinstance(value, tuple):
                    score, comment = value
                else:
                    score, comment = value, "норм"
                out.append({"key": key, "score": score, "comment": comment})
            return json.dumps({"scores": out}, ensure_ascii=False)
        raise AssertionError(f"неизвестный тип промпта: {text[:80]!r}")


def stage2_menu_set():
    """Три тестовых заведения с общими блюдами (шаурма, пицца, ролл)."""
    alpha = s2_menu(
        "Кафе Альфа",
        "alpha",
        [
            s2_dish(1, "Шаурма с курицей", 300.0, description="Вес: 300 г. Состав: курица, лаваш, соус",
                    albums=["Шаурма"], category="Шаурма", photos=[s2_photo(1600, 1200)]),
            s2_dish(2, "Пицца Пепперони 30см", 600.0, description="Состав: моцарелла, пепперони. Вес: 600 г",
                    albums=["Пицца"], category="Пицца", photos=[s2_photo(1200, 900)]),
            s2_dish(3, "Ролл Филадельфия", 500.0, description="260 г. Лосось, сыр, огурец",
                    albums=["Роллы"], category="Суши и роллы", photos=[s2_photo(1000, 1000)]),
        ],
    )
    beta = s2_menu(
        "Кафе Бета",
        "beta",
        [
            s2_dish(10, "ШАУРМА КЛАССИЧЕСКАЯ С КУРИЦЕЙ", 250.0, description="Вес: 350 г",
                    albums=["Шаурма"], category="Шаурма", photos=[s2_photo(800, 600)]),
            s2_dish(11, "ПЕППЕРОНИ 30см", 550.0, description="Вес: 550 г",
                    albums=["Пицца"], category="Пицца", photos=[s2_photo(640, 480)]),
            s2_dish(12, "Филадельфия", 450.0, description="260 грамм",
                    albums=["Роллы"], category="Суши и роллы", photos=[s2_photo(500, 400)]),
            s2_dish(13, "Картофель фри", 150.0, description="", albums=["Снеки"], category="Картофель фри"),
        ],
    )
    gamma = s2_menu(
        "Кафе Гамма",
        "gamma",
        [
            s2_dish(20, "Шаурма с курицей", 280.0, description="350 г", albums=["Шаурма"], category="Шаурма"),
            s2_dish(21, "Кола", 120.0, description="Напиток 0,5 л", albums=["Напитки"], category="Напитки"),
        ],
    )
    return {"alpha": alpha, "beta": beta, "gamma": gamma}


def default_common_dishes():
    """Ответ ИИ на поиск общих блюд (с дублями и невалидными id для проверки валидации)."""
    return [
        {"name": "Шаурма с курицей", "matches": {"alpha": 1, "beta": 10, "gamma": 20}},
        {"name": "Пицца Пепперони", "matches": {"alpha": 2, "beta": 11, "gamma": 999}},
        {"name": "Ролл Филадельфия", "matches": {"alpha": [3], "beta": 12}},
        {"name": "Несуществующее блюдо", "matches": {"alpha": 777}},
    ]


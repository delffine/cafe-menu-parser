"""Тесты парсинга меню с картинок и PDF через ИИ (офлайн, фейковый ИИ-клиент)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from cafeparser.config import Settings
from cafeparser.menu_file_parser import MenuFileError, parse_menu_files, venue_slug
from cafeparser.runner import run_stage1
from cafeparser.stage2.ai_client import AIError
from helpers import FAKE_JPEG


class FakeAI:
    """Заглушка AIClient.chat: возвращает заранее заданные ответы и записывает вызовы."""

    def __init__(self, responses=None, model: str = "fake-vision"):
        self.responses = list(responses or [])
        self.calls: list[dict] = []
        self.model = model

    def chat(self, messages, *, model=None, temperature=0.0, max_tokens=4000, json_mode=False):
        self.calls.append(
            {"messages": messages, "model": model, "temperature": temperature,
             "max_tokens": max_tokens, "json_mode": json_mode}
        )
        if not self.responses:
            return '{"dishes": []}'
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(messages)
        return item


def make_jpeg(path: Path, size=(800, 500)) -> Path:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, (220, 200, 180)).save(path, "JPEG")
    return path


def make_pdf(path: Path, pages: int = 2) -> Path:
    """Минимальный валидный PDF с N страницами и текстом (без внешних библиотек)."""
    font_id = 3 + 2 * pages
    page_ids = [3 + 2 * index for index in range(pages)]
    children = " ".join(f"{page_id} 0 R" for page_id in page_ids)
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{children}] /Count {pages} >>".encode(),
    ]
    for index in range(pages):
        stream = f"BT /F1 18 Tf 50 780 Td (Menu page {index + 1}) Tj ET".encode()
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            f"/Contents {3 + 2 * index + 1} 0 R /Resources << /Font << /F1 {font_id} 0 R >> >> >>".encode()
        )
        objects.append(
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"
        )
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj_id, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{obj_id} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref_position = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode() + b"0000000000 65535 f \n"
    for offset in offsets[1:]:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_position}\n%%EOF\n"
    ).encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))
    return path


IMAGE_RESPONSE = json.dumps({
    "venue_name": "На Огне",
    "dishes": [
        {"section": "РОЛЛЫ", "title": "Филадельфия", "description": "Лосось, сыр сливочный, огурец",
         "price": 599, "price_text": "599 ₽", "old_price": None, "weight": 210},
        {"section": "РОЛЛЫ", "title": "Калифорния с крабом", "description": "",
         "price": "430 ₽", "price_text": "430 ₽", "old_price": "500 ₽", "weight": "190 г"},
        {"section": "СУПЫ", "title": "", "description": "битая запись без названия", "price": 100},
        {"section": "СУПЫ", "title": "Рамен", "description": "Бульон, куриное филе",
         "price": 399, "weight": "0,35 кг"},
    ],
}, ensure_ascii=False)


# ---------------------------------------------------------------- изображения


def test_parse_menu_image_via_ai(tmp_path: Path):
    root = tmp_path
    make_jpeg(root / "menu_pic" / "menu.jpg")
    ai = FakeAI([IMAGE_RESPONSE])
    events = []
    menu = parse_menu_files(
        ["menu_pic/menu.jpg"],
        project_root=root,
        ai_client=ai,
        on_event=events.append,
    )

    assert menu.venue.name == "На Огне"
    assert menu.venue.screen_name == "na_ogne"
    assert menu.venue.url == ""
    assert menu.to_dict()["source"]["api"] == "ai"
    assert menu.to_dict()["source"]["method"] == "vision"
    assert menu.to_dict()["source"]["model"] == "fake-vision"
    assert menu.to_dict()["source"]["files"] == ["menu_pic/menu.jpg"]
    assert menu.to_dict()["source"]["pages_recognized"] == 1

    dishes = {d.title: d for d in menu.dishes}
    assert set(dishes) == {"Филадельфия", "Калифорния с крабом", "Рамен"}  # запись без названия отброшена

    phila = dishes["Филадельфия"]
    assert phila.price == 599.0 and phila.currency == "RUB" and phila.price_text == "599 ₽"
    assert phila.description == "Лосось, сыр сливочный, огурец"
    assert phila.weight == 210
    assert phila.category == "Роллы" and phila.albums == ["Роллы"]  # КАПС нормализован
    assert phila.photos == [] and phila.url == ""

    california = dishes["Калифорния с крабом"]
    assert california.price == 430.0 and california.old_price == 500.0
    assert california.weight == 190

    ramen = dishes["Рамен"]
    assert ramen.price == 399.0 and ramen.weight == 350  # «0,35 кг» → 350 г
    assert ramen.category == "Супы"

    assert {a["title"]: a["count"] for a in menu.albums} == {"Роллы": 2, "Супы": 1}
    assert menu.stats()["photos_total"] == 0

    # ИИ получил текст промпта и саму картинку в data-URL
    call = ai.calls[0]
    assert call["json_mode"] is True
    assert call["max_tokens"] >= 8000
    user = call["messages"][1]
    assert [part["type"] for part in user["content"]] == ["text", "image_url"]
    assert "JSON" in user["content"][0]["text"]
    image_part = user["content"][1]["image_url"]
    assert image_part["url"].startswith("data:image/jpeg;base64,")
    assert image_part["detail"] == "high"

    kinds = [e.kind for e in events]
    assert kinds[0] == "group_started"
    assert "page" in kinds and "item" in kinds
    assert kinds[-1] == "group_done"


def test_parse_menu_several_images_merges_and_dedupes(tmp_path: Path):
    root = tmp_path
    make_jpeg(root / "menu_pic" / "part1.jpg")
    make_jpeg(root / "menu_pic" / "part2.jpg")
    first = json.dumps({
        "venue_name": None,
        "dishes": [
            {"section": "Пицца", "title": "Маргарита", "price": 450, "description": ""},
            {"section": "Пицца", "title": "Пепперони", "price": 550, "description": ""},
        ],
    }, ensure_ascii=False)
    second = json.dumps({
        "venue_name": "Кафе Дом",
        "dishes": [
            {"section": "Пицца", "title": "Пепперони", "price": 550, "description": "Острая колбаса, сыр"},
            {"section": "Напитки", "title": "Морс", "price": 120, "weight": "0.5 л"},
        ],
    }, ensure_ascii=False)
    ai = FakeAI([first, second])
    menu = parse_menu_files(
        ["menu_pic/part1.jpg", "menu_pic/part2.jpg"], project_root=root, ai_client=ai
    )

    assert menu.venue.name == "Кафе Дом"  # имя взято со второй картинки, раз на первой его нет
    assert menu.venue.screen_name == "kafe_dom"
    assert len(ai.calls) == 2
    by_title = {d.title: d for d in menu.dishes}
    assert set(by_title) == {"Маргарита", "Пепперони", "Морс"}
    assert by_title["Пепперони"].description == "Острая колбаса, сыр"  # дубль объединён
    assert by_title["Морс"].weight == 500  # «0.5 л» → 500 г
    source = menu.to_dict()["source"]
    assert source["files"] == ["menu_pic/part1.jpg", "menu_pic/part2.jpg"]
    assert source["pages_recognized"] == 2


def test_parse_menu_sections_response_shape(tmp_path: Path):
    root = tmp_path
    make_jpeg(root / "menu_pic" / "menu.png")
    response = json.dumps({
        "venue_name": "Кофейня",
        "sections": [
            {"name": "Кофе", "dishes": [
                {"name": "Латте", "price": 250, "weight": 300, "description": "Эспрессо, молоко"},
                {"name": "Капучино", "price": "220 ₽"},
            ]},
            {"name": "Десерты", "dishes": [{"title": "Чизкейк", "price": 320}]},
        ],
    }, ensure_ascii=False)
    menu = parse_menu_files(["menu_pic/menu.png"], project_root=root, ai_client=FakeAI([response]))
    by_title = {d.title: d for d in menu.dishes}
    assert set(by_title) == {"Латте", "Капучино", "Чизкейк"}
    assert by_title["Латте"].category == "Кофе"
    assert by_title["Капучино"].price == 220.0 and by_title["Капучино"].currency == "RUB"
    assert by_title["Капучино"].price_text == "220 ₽"
    assert by_title["Чизкейк"].category == "Десерты"


def test_parse_menu_image_limit(tmp_path: Path):
    root = tmp_path
    make_jpeg(root / "menu_pic" / "menu.jpg")
    ai = FakeAI([IMAGE_RESPONSE])
    menu = parse_menu_files(["menu_pic/menu.jpg"], project_root=root, ai_client=ai, max_items=1)
    assert len(menu.dishes) == 1
    assert menu.dishes[0].title == "Филадельфия"


def test_parse_menu_image_file_not_found(tmp_path: Path):
    with pytest.raises(MenuFileError) as exc_info:
        parse_menu_files(["menu_pic/nope.jpg"], project_root=tmp_path, ai_client=FakeAI())
    assert "не найден" in str(exc_info.value)


def test_parse_menu_image_unsupported_extension(tmp_path: Path):
    (tmp_path / "menu_pic").mkdir()
    (tmp_path / "menu_pic" / "menu.txt").write_text("меню", encoding="utf-8")
    with pytest.raises(MenuFileError) as exc_info:
        parse_menu_files(["menu_pic/menu.txt"], project_root=tmp_path, ai_client=FakeAI())
    assert "неподдерживаем" in str(exc_info.value).lower()


def test_parse_menu_image_ai_returns_garbage(tmp_path: Path):
    root = tmp_path
    make_jpeg(root / "menu_pic" / "menu.jpg")
    with pytest.raises(MenuFileError) as exc_info:
        parse_menu_files(["menu_pic/menu.jpg"], project_root=root, ai_client=FakeAI(["это не JSON"]))
    assert "не удалось распознать" in str(exc_info.value).lower()


def test_parse_menu_image_ai_error_is_reported(tmp_path: Path):
    root = tmp_path
    make_jpeg(root / "menu_pic" / "menu.jpg")
    with pytest.raises(MenuFileError) as exc_info:
        parse_menu_files(["menu_pic/menu.jpg"], project_root=root, ai_client=FakeAI([AIError("HTTP 502: bad gateway")]))
    assert "502" in str(exc_info.value)


def test_parse_menu_second_image_fails_first_succeeds(tmp_path: Path):
    root = tmp_path
    make_jpeg(root / "menu_pic" / "a.jpg")
    make_jpeg(root / "menu_pic" / "b.jpg")
    good = json.dumps({"venue_name": "Кафе", "dishes": [{"title": "Борщ", "price": 300}]}, ensure_ascii=False)
    ai = FakeAI([good, AIError("HTTP 502: timeout")])
    menu = parse_menu_files(["menu_pic/a.jpg", "menu_pic/b.jpg"], project_root=root, ai_client=ai)
    assert [d.title for d in menu.dishes] == ["Борщ"]
    assert menu.warnings and "502" in menu.warnings[0]


# ---------------------------------------------------------------- PDF


def test_parse_menu_pdf_renders_pages_and_merges(tmp_path: Path):
    root = tmp_path
    make_pdf(root / "menu_pic" / "menu.pdf", pages=2)
    page1 = json.dumps({"venue_name": "Ресторан", "dishes": [
        {"section": "Салаты", "title": "Цезарь", "price": 450, "description": "Курица, салат, соус"}
    ]}, ensure_ascii=False)
    page2 = json.dumps({"venue_name": "Ресторан", "dishes": [
        {"section": "Супы", "title": "Борщ", "price": 350, "weight": 300}
    ]}, ensure_ascii=False)
    ai = FakeAI([page1, page2])
    menu = parse_menu_files(["menu_pic/menu.pdf"], project_root=root, ai_client=ai)

    assert len(ai.calls) == 2  # две страницы PDF → два запроса к ИИ
    assert {d.title for d in menu.dishes} == {"Цезарь", "Борщ"}
    source = menu.to_dict()["source"]
    assert source["pages_recognized"] == 2
    image_url_part = ai.calls[0]["messages"][1]["content"][1]["image_url"]["url"]
    assert image_url_part.startswith("data:image/jpeg;base64,")  # страница PDF отрендерена в JPEG


def test_parse_menu_pdf_page_limit(tmp_path: Path):
    root = tmp_path
    make_pdf(root / "menu_pic" / "menu.pdf", pages=3)
    response = json.dumps({"venue_name": "Кафе", "dishes": [{"title": "Блюдо", "price": 100}]}, ensure_ascii=False)
    ai = FakeAI([response])
    menu = parse_menu_files(["menu_pic/menu.pdf"], project_root=root, ai_client=ai, max_pdf_pages=1)
    assert len(ai.calls) == 1
    assert len(menu.dishes) == 1
    assert any("страниц" in w for w in menu.warnings)


# ---------------------------------------------------------------- имя заведения и раннер


def test_venue_slug_transliterates_and_sanitizes():
    assert venue_slug("На Огне") == "na_ogne"
    assert venue_slug("Кафе «Дом» у реки") == "kafe_dom_u_reki"
    assert venue_slug("") == "menu"
    key = venue_slug("Очень длинное название заведения общественного питания " * 3)
    assert len(key) <= 48


def test_run_stage1_menu_file_only_venue(tmp_path: Path):
    settings = Settings(project_root=tmp_path)  # без токена ВК, ИИ передан явно
    make_jpeg(tmp_path / "menu_pic" / "menu.jpg")
    ai = FakeAI([IMAGE_RESPONSE])
    report = run_stage1(
        settings, ["menu_pic/menu.jpg"], download_images=False, ai_client=ai,
    )
    assert (report.ok, report.failed) == (1, 0)
    res = report.results[0]
    assert res.status == "ok"
    assert res.identifier == "menu_pic/menu.jpg"
    assert res.venue_name == "На Огне"
    assert res.screen_name == "na_ogne"
    assert res.menu_file == "na_ogne.json"
    assert res.dishes == 3
    data = json.loads((settings.menus_dir / "na_ogne.json").read_text(encoding="utf-8"))
    assert data["source"]["api"] == "ai"
    assert data["venue"]["screen_name"] == "na_ogne"


def test_run_stage1_menu_file_without_ai_settings_reports_error(tmp_path: Path):
    settings = Settings(project_root=tmp_path)  # PLUSVIBE_* не заданы
    make_jpeg(tmp_path / "menu_pic" / "menu.jpg")
    report = run_stage1(settings, ["menu_pic/menu.jpg"], download_images=False)
    assert (report.ok, report.failed) == (0, 1)
    res = report.results[0]
    assert res.status == "error"
    assert "PLUSVIBE" in res.error or "ИИ" in res.error
    assert not (settings.menus_dir / "na_ogne.json").exists()

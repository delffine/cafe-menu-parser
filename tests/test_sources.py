"""Тесты списка источников: заведение с несколькими источниками (ВК + сайт + картинки/PDF)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from cafeparser.config import Settings
from cafeparser.groups import SourceSpec, VenueTask, parse_groups_text, parse_sources_text
from cafeparser.runner import run_stage1
from cafeparser.stage2.ai_client import AIError
from cafeparser.vk_client import VKClient
from helpers import FAKE_JPEG, FakeClock, FakeHTTP, default_routes
from test_menu_file_parser import IMAGE_RESPONSE, FakeAI, make_jpeg


def make_vk_client(http):
    clock = FakeClock()
    return VKClient("tok", http_get=http, sleep=clock.sleep, clock=clock.clock)


def make_fetcher(pages: dict[str, str]):
    calls: list[str] = []

    def http_get(url, timeout):
        calls.append(url)
        html = pages.get(url)
        if html is None:
            return 404, {"content-type": "text/html; charset=utf-8"}, b"not found"
        return 200, {"content-type": "text/html; charset=utf-8"}, html.encode("utf-8")

    from cafeparser.web import WebFetcher

    return WebFetcher(http_get=http_get, timeout=5.0, interval=0.0, max_retries=1, sleep=lambda s: None), calls


JSONLD_MENU_WEB = """<html><head><title>Кофейня</title>
<script type="application/ld+json">
{"@context": "https://schema.org", "@type": "Menu", "name": "Меню",
 "hasMenuSection": [{"@type": "MenuSection", "name": "Кофе", "hasMenuItem": [
   {"@type": "MenuItem", "name": "Латте", "description": "Эспрессо и молоко",
    "offers": {"@type": "Offer", "price": "250", "priceCurrency": "RUB"}},
   {"@type": "MenuItem", "name": "Капучино", "offers": {"@type": "Offer", "price": "220", "priceCurrency": "RUB"}}
 ]}]}
</script></head><body><h1>Меню</h1></body></html>"""


# ---------------------------------------------------------------- разбор файла источников


def pairs(task: VenueTask) -> list[tuple[str, str]]:
    return [(s.kind, s.value) for s in task.sources]


def test_parse_sources_text_legacy_flat_lines():
    text = (
        "# список\n"
        "https://vk.ru/shef_lavash\n"
        "\n"
        "https://shef-lavash.ru/products\n"
        "menu_pic/na_ogne_1.jpg\n"
    )
    tasks = parse_sources_text(text)
    assert len(tasks) == 3
    assert all(t.name is None for t in tasks)
    assert pairs(tasks[0]) == [("vk", "shef_lavash")]
    assert pairs(tasks[1]) == [("web", "https://shef-lavash.ru/products")]
    assert pairs(tasks[2]) == [("menu", "menu_pic/na_ogne_1.jpg")]
    # совместимость со старым API
    assert parse_groups_text(text) == ["shef_lavash", "https://shef-lavash.ru/products", "menu_pic/na_ogne_1.jpg"]


def test_parse_sources_text_sections_with_all_source_types():
    text = """
# заведения
https://vk.ru/shef_lavash

[На огне]
vk = https://vk.ru/na_ogne
web = https://na-ogne.com/
menu = menu_pic/na_ogne_1.jpg
menu = menu_pic/na_ogne_2.jpg

[Шеф Лаваш]
site: https://shef-lavash.ru/products
image = menu_pic/na_ogne_1.jpg
"""
    tasks = parse_sources_text(text)
    assert [t.name for t in tasks] == [None, "На огне", "Шеф Лаваш"]
    assert tasks[0].name is None
    assert pairs(tasks[0]) == [("vk", "shef_lavash")]
    assert pairs(tasks[1]) == [
        ("vk", "na_ogne"),
        ("web", "https://na-ogne.com/"),
        ("menu", "menu_pic/na_ogne_1.jpg"),
        ("menu", "menu_pic/na_ogne_2.jpg"),
    ]
    assert pairs(tasks[2]) == [
        ("web", "https://shef-lavash.ru/products"),
        ("menu", "menu_pic/na_ogne_1.jpg"),
    ]


def test_parse_sources_text_bare_lines_inside_section_auto_detected():
    text = """
[Кафе]
menu_pic/a.png
vk = surfcoffee
https://kafe.test/menu
menu: menu_pic/b.pdf
file = menu_pic/c.webp
"""
    tasks = parse_sources_text(text)
    assert len(tasks) == 1
    assert pairs(tasks[0]) == [
        ("menu", "menu_pic/a.png"),
        ("vk", "surfcoffee"),
        ("web", "https://kafe.test/menu"),
        ("menu", "menu_pic/b.pdf"),
        ("menu", "menu_pic/c.webp"),
    ]


def test_parse_sources_text_merges_duplicate_sections_and_dedupes_sources():
    text = """
[Кафе]
web = https://a.test/
menu = menu_pic/a.jpg

[кафе]
menu = menu_pic/a.jpg
menu = https://cdn.test/menu.pdf
"""
    tasks = parse_sources_text(text)
    assert len(tasks) == 1
    assert tasks[0].name == "Кафе"
    assert pairs(tasks[0]) == [
        ("web", "https://a.test/"),
        ("menu", "menu_pic/a.jpg"),
        ("menu", "https://cdn.test/menu.pdf"),
    ]


def test_parse_sources_text_handles_quotes_and_windows_paths():
    text = """
[Кафе]
menu = "menu_pic/my menu.jpg"
C:\\menus\\scan.pdf
"""
    tasks = parse_sources_text(text)
    assert pairs(tasks[0]) == [
        ("menu", "menu_pic/my menu.jpg"),
        ("menu", "C:/menus/scan.pdf"),
    ]


def test_parse_sources_text_handles_inline_comments_and_bom():
    text = "\ufeff[Кафе]\r\nweb = https://a.test/ # основной сайт\r\n"
    tasks = parse_sources_text(text)
    assert pairs(tasks[0]) == [("web", "https://a.test/")]


@pytest.mark.parametrize(
    "text, fragment",
    [
        ("[Кафе]\nfoo = bar\n", "ключ"),
        ("[Кафе]\nmenu = menu_pic/menu.txt\n", "поддержива"),
        ("[Кафе]\nvk = https://example.com/x\n", "ВКонтакте"),
        ("[Кафе]\nweb = https://vk.com/surfcoffee\n", "vk"),
        ("[Кафе]\n\n[Бар]\nweb = https://b.test/\n", "Кафе"),
        ("[]\nweb = https://a.test/\n", "название"),
        ("[ ]\nweb = https://a.test/\n", "название"),
    ],
)
def test_parse_sources_text_reports_errors(text, fragment):
    with pytest.raises(ValueError) as exc_info:
        parse_sources_text(text)
    assert fragment.lower() in str(exc_info.value).lower()


def test_source_spec_and_venue_task_helpers():
    task = VenueTask(name="На огне", sources=[SourceSpec("web", "https://na-ogne.com/")])
    assert task.identifier == "На огне"
    assert task.has_kind("web") and not task.has_kind("vk")
    plain = VenueTask(sources=[SourceSpec("menu", "menu_pic/a.jpg")])
    assert plain.identifier == "menu_pic/a.jpg"


# ---------------------------------------------------------------- объединение источников в раннере


def test_run_stage1_merges_vk_web_and_menu_file_into_one_venue(tmp_path: Path):
    make_jpeg(tmp_path / "menu_pic" / "menu.jpg")
    settings = Settings(project_root=tmp_path)
    ai = FakeAI([json.dumps({
        "venue_name": "На Огне",
        "dishes": [
            {"section": "Напитки", "title": "Латте", "price": 250, "description": ""},  # дубль ВК/сайта
            {"section": "Десерты", "title": "Пирожное", "price": 150, "description": "Сливочное"},
        ],
    }, ensure_ascii=False)])
    fetcher, _ = make_fetcher({"https://coffee.test/menu": JSONLD_MENU_WEB})
    task = VenueTask(
        name="Кафе Тест",
        sources=[
            SourceSpec("vk", "surfcoffee"),
            SourceSpec("web", "https://coffee.test/menu"),
            SourceSpec("menu", "menu_pic/menu.jpg"),
        ],
    )

    report = run_stage1(
        settings, [task], download_images=False,
        client=make_vk_client(FakeHTTP(default_routes())),
        web_fetcher=fetcher,
        ai_client=ai,
    )

    assert (report.ok, report.failed) == (1, 0)
    res = report.results[0]
    assert res.status == "ok"
    assert res.venue_name == "Кафе Тест"       # имя из заголовка секции
    assert res.screen_name == "surfcoffee"     # ключ — от сообщества ВК
    assert res.menu_file == "surfcoffee.json"
    # ВК 3 + сайт 2 (Латте дубль) + ИИ 2 (Латте дубль) = 5 уникальных
    assert res.dishes == 5

    data = json.loads((settings.menus_dir / "surfcoffee.json").read_text(encoding="utf-8"))
    assert data["venue"]["name"] == "Кафе Тест"
    assert data["source"]["api"] == "multi"
    assert [s["api"] for s in data["source"]["sources"]] == ["vk", "web", "ai"]

    titles = [d["title"] for d in data["dishes"]]
    assert titles.count("Латте") == 1
    assert set(titles) == {"Латте", "Чизкейк «Нью-Йорк»", "Круассан с миндалём", "Капучино", "Пирожное"}
    assert [d["id"] for d in data["dishes"]] == [1, 2, 3, 4, 5]

    latte = next(d for d in data["dishes"] if d["title"] == "Латте")
    assert latte["description"] == "Эспрессо с подогретым молоком и лёгкой пенкой"  # описание ВК сохранено
    assert set(latte["albums"]) == {"Напитки", "Кофе"}  # разделы источников объединены
    assert latte["photos"]  # фото из ВК сохранено

    cake = next(d for d in data["dishes"] if d["title"] == "Пирожное")
    assert cake["description"] == "Сливочное" and cake["category"] == "Десерты"


def test_run_stage1_multi_source_partial_failure_is_ok_with_warning(tmp_path: Path):
    make_jpeg(tmp_path / "menu_pic" / "menu.jpg")
    settings = Settings(project_root=tmp_path)
    ai = FakeAI([IMAGE_RESPONSE])
    fetcher, _ = make_fetcher({})  # сайт недоступен → 404
    task = VenueTask(
        name="Частично",
        sources=[SourceSpec("web", "https://broken.test/menu"), SourceSpec("menu", "menu_pic/menu.jpg")],
    )
    report = run_stage1(settings, [task], download_images=False, web_fetcher=fetcher, ai_client=ai)
    assert (report.ok, report.failed) == (1, 0)
    res = report.results[0]
    assert res.status == "ok"
    assert res.warnings >= 1
    assert res.dishes == 3
    data = json.loads((settings.menus_dir / (res.menu_file or "")).read_text(encoding="utf-8"))
    # остался один успешный источник — это меню ИИ, а не multi
    assert data["source"]["api"] == "ai"
    assert any("404" in w for w in data["warnings"])


def test_run_stage1_multi_source_all_failed(tmp_path: Path):
    make_jpeg(tmp_path / "menu_pic" / "menu.jpg")
    settings = Settings(project_root=tmp_path)
    ai = FakeAI([AIError("HTTP 502: bad gateway")])
    fetcher, _ = make_fetcher({})
    task = VenueTask(
        name="Пусто",
        sources=[SourceSpec("web", "https://broken.test/menu"), SourceSpec("menu", "menu_pic/menu.jpg")],
    )
    report = run_stage1(settings, [task], download_images=False, web_fetcher=fetcher, ai_client=ai)
    assert (report.ok, report.failed) == (0, 1)
    res = report.results[0]
    assert res.status == "error"
    assert "404" in res.error and "502" in res.error
    menu_files = [p.name for p in settings.menus_dir.glob("*.json")] if settings.menus_dir.exists() else []
    assert menu_files == ["index.json"]


def test_run_stage1_multi_source_respects_limit(tmp_path: Path):
    make_jpeg(tmp_path / "menu_pic" / "menu.jpg")
    settings = Settings(project_root=tmp_path)
    ai = FakeAI([IMAGE_RESPONSE])
    fetcher, _ = make_fetcher({"https://coffee.test/menu": JSONLD_MENU_WEB})
    task = VenueTask(
        sources=[SourceSpec("web", "https://coffee.test/menu"), SourceSpec("menu", "menu_pic/menu.jpg")]
    )
    report = run_stage1(settings, [task], download_images=False, web_fetcher=fetcher, ai_client=ai, limit=2)
    assert report.ok == 1
    assert report.results[0].dishes == 2


def test_run_stage1_web_and_menu_only_uses_web_key(tmp_path: Path):
    make_jpeg(tmp_path / "menu_pic" / "menu.jpg")
    settings = Settings(project_root=tmp_path)
    ai = FakeAI([IMAGE_RESPONSE])
    fetcher, _ = make_fetcher({"https://coffee.test/menu": JSONLD_MENU_WEB})
    task = VenueTask(
        sources=[SourceSpec("web", "https://coffee.test/menu"), SourceSpec("menu", "menu_pic/menu.jpg")]
    )
    report = run_stage1(settings, [task], download_images=False, web_fetcher=fetcher, ai_client=ai)
    res = report.results[0]
    assert res.status == "ok"
    assert res.screen_name == "coffee.test_menu"
    assert res.menu_file == "coffee.test_menu.json"


# ---------------------------------------------------------------- CLI и GUI


def test_cli_multi_source_groups_file(tmp_path: Path, tmp_settings, capsys):
    import sys

    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    import run_stage1 as cli

    make_jpeg(tmp_path / "menu_pic" / "menu.jpg")
    (tmp_path / "groups.txt").write_text(
        "[На огне]\nweb = https://coffee.test/menu\nmenu = menu_pic/menu.jpg\n", encoding="utf-8"
    )
    ai = FakeAI([json.dumps({
        "venue_name": "На Огне",
        "dishes": [{"section": "Напитки", "title": "Коктейль", "price": 350}],
    }, ensure_ascii=False)])
    fetcher, _ = make_fetcher({"https://coffee.test/menu": JSONLD_MENU_WEB})
    code = cli.main(
        [], settings=tmp_settings, web_fetcher=fetcher, ai_client=ai,
        fetch_bytes=lambda url, timeout: (FAKE_JPEG, "image/jpeg"),
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "На огне" in out and "Успешно: 1" in out
    assert (tmp_settings.menus_dir / "coffee.test_menu.json").exists()


def test_cli_menu_source_without_ai_config_returns_2(tmp_path: Path, tmp_settings, capsys):
    import sys

    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    import run_stage1 as cli

    (tmp_path / "groups.txt").write_text("menu = menu_pic/menu.jpg\n", encoding="utf-8")
    code = cli.main([], settings=tmp_settings)  # PLUSVIBE_* не заданы, ai_client не передан
    err = capsys.readouterr().err
    assert code == 2
    assert "PLUSVIBE" in err or "ИИ" in err

"""Смоук-тесты окна приложения (реальный Tk; при отсутствии дисплея пропускаются)."""
import time
from pathlib import Path

import pytest

tk = pytest.importorskip("tkinter")

from cafeparser.gui import app as gui_app  # noqa: E402
from cafeparser.gui import model  # noqa: E402
from cafeparser.models import Dish, Photo, Venue, VenueMenu  # noqa: E402
from cafeparser.storage import save_menu  # noqa: E402
from cafeparser.vk_client import VKClient  # noqa: E402
from helpers import FAKE_JPEG, FakeClock, FakeHTTP, default_routes  # noqa: E402


def make_real_jpeg(path: Path) -> None:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (120, 80), (200, 120, 60)).save(path, "JPEG")


def make_menu_files(settings, with_photo: bool = True) -> None:
    project_root = settings.project_root
    image_rel = "data/images/cafe/101_1.jpg"
    if with_photo:
        make_real_jpeg(project_root / image_rel)
    venue = Venue(group_id=1, name="Кафе Тест", screen_name="cafe", url="https://vk.com/cafe", members_count=10)
    dishes = [
        Dish(id=101, owner_id=-1, title="Латте", description="Эспрессо с молоком", price=250.0, currency="RUB",
             price_text="250 ₽", category="Кофе", albums=["Напитки"], weight=300,
             url="https://vk.com/product-1_101",
             photos=[Photo(url="https://x.test/a.jpg", width=120, height=80, local_path=image_rel, downloaded=True)]),
        Dish(id=102, owner_id=-1, title="Чизкейк", description="", price=320.0, currency="RUB", price_text="320 ₽",
             category="Десерты", albums=["Десерты"], old_price=400.0, url="https://vk.com/product-1_102"),
        Dish(id=103, owner_id=-1, title="Вода", description="Без газа", price=100.0, currency="RUB",
             price_text="100 ₽", category="Напитки", albums=[], url="https://vk.com/product-1_103"),
    ]
    menu = VenueMenu(venue=venue, dishes=dishes, albums=[], parsed_at="2026-01-15T10:00:00+00:00",
                     api_version="5.199", group_input="cafe", items_total=3, photos_total=1, photos_downloaded=1)
    save_menu(menu, settings.menus_dir)


def make_fake_client():
    clock = FakeClock()
    return VKClient("tok", http_get=FakeHTTP(default_routes()), sleep=clock.sleep, clock=clock.clock)


def pump_until(root, predicate, timeout=10.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        root.update()
        if predicate():
            return True
        time.sleep(0.02)
    return False


def find_iid(app, kind: str) -> str | None:
    return next((iid for iid, (k, _) in app._tree_items.items() if k == kind), None)


def test_app_builds_tree_and_shows_dish_details(tk_root, tmp_settings):
    make_menu_files(tmp_settings)
    app = gui_app.CafeParserApp(tk_root, tmp_settings)
    tk_root.update()

    venue = app._venues[0]
    assert venue.name == "Кафе Тест"
    assert [c.title for c in venue.categories] == ["Десерты", "Напитки", model.NO_ALBUM_TITLE]
    categories = [i for i, (kind, _) in app._tree_items.items() if kind == "category"]
    assert len(categories) == 3
    dish_iids = [i for i, (kind, _) in app._tree_items.items() if kind == "dish"]
    assert len(dish_iids) == 3  # Вода без подборки попала в «Без подборки»

    latte_iid = next(i for i, (k, d) in app._tree_items.items() if k == "dish" and d["title"] == "Латте")
    app.tree.selection_set(latte_iid)
    app._on_tree_select()

    assert app._current_dish["title"] == "Латте"
    assert app.title_var.get() == "Латте"
    assert app.price_var.get() == "250 ₽"
    meta = app.meta_var.get()
    assert "Категория: Кофе" in meta and "Подборки: Напитки" in meta and "Вес: 300 г" in meta
    assert "Ссылка ВК: https://vk.com/product-1_101" in meta
    assert app.desc_text.get("1.0", "end").strip() == "Эспрессо с молоком"
    assert app._photo_image is not None
    assert app.photo_counter_var.get() == "Фото 1 из 1"
    assert str(app.link_button.cget("state")) == "normal"


def test_app_shows_old_price_and_missing_description(tk_root, tmp_settings):
    make_menu_files(tmp_settings)
    app = gui_app.CafeParserApp(tk_root, tmp_settings)
    cheesecake_iid = next(i for i, (k, d) in app._tree_items.items() if k == "dish" and d["title"] == "Чизкейк")
    app.tree.selection_set(cheesecake_iid)
    app._on_tree_select()
    assert app.price_var.get() == "320 ₽    (было 400 ₽)"
    assert app.desc_text.get("1.0", "end").strip() == "Описание отсутствует"
    assert app._photo_image is None
    assert app.photo_label.cget("text") == "Фото отсутствует"


def test_app_grouping_switch_and_search(tk_root, tmp_settings):
    make_menu_files(tmp_settings)
    app = gui_app.CafeParserApp(tk_root, tmp_settings)
    app.group_mode_var.set(model.GROUP_MODE_LABELS[model.GROUP_CATEGORIES])
    app._rebuild_hierarchy()
    cats = [p.title for k, p in app._tree_items.values() if k == "category"]
    assert cats == ["Десерты", "Кофе", "Напитки"]

    app.search_var.set("лат")
    app._refresh_tree()
    dish_titles = [p["title"] for k, p in app._tree_items.values() if k == "dish"]
    assert dish_titles == ["Латте"]

    app.search_var.set("нет такого")
    app._refresh_tree()
    assert "placeholder" in app.tree.get_children("")


def test_app_empty_menus_shows_placeholder(tk_root, tmp_settings):
    app = gui_app.CafeParserApp(tk_root, tmp_settings)
    assert len(app.tree.get_children("")) == 1
    placeholder = app.tree.get_children("")[0]
    assert placeholder == "placeholder"


def test_app_runs_parsing_and_logs_progress(tk_root, tmp_settings):
    (tmp_settings.project_root / "groups.txt").write_text("surfcoffee\n", encoding="utf-8")
    app = gui_app.CafeParserApp(
        tk_root, tmp_settings, client_factory=make_fake_client,
        fetch_bytes=lambda url, timeout: (FAKE_JPEG, "image/jpeg"),
    )
    assert app.groups_text.get("1.0", "end").strip() == "surfcoffee"

    app.start_parsing()
    assert pump_until(tk_root, lambda: app._worker is None, timeout=15.0), "парсинг не завершился"
    tk_root.update()

    log_text = app.log_text.get("1.0", "end")
    assert "Запуск парсинга" in log_text
    assert "surfcoffee" in log_text and "Surf Coffee®" in log_text
    assert "ИТОГ:" in log_text
    assert "Успешно: 1, с ошибками: 0" in log_text
    assert "Товар: Латте" in log_text
    assert "Готово: успешно 1" in app.status_var.get()
    assert str(app.start_button.cget("state")) == "normal"
    assert str(app.stop_button.cget("state")) == "disabled"
    # меню после парсинга загрузилось в дерево
    assert (tmp_settings.menus_dir / "surfcoffee.json").exists()
    assert any(v.name == "Surf Coffee®" for v in app._venues)
    assert (tmp_settings.logs_dir / "parser.log").exists()


def test_app_parsing_reports_bad_groups_text(tk_root, tmp_settings, monkeypatch):
    app = gui_app.CafeParserApp(tk_root, tmp_settings)
    shown = {}
    monkeypatch.setattr(gui_app.messagebox, "showerror", lambda title, msg: shown.setdefault("err", msg))
    app.groups_text.delete("1.0", "end")
    app.groups_text.insert("1.0", "плохое имя\n")
    app.start_parsing()
    assert "err" in shown
    assert "Ошибка в списке групп" in app.log_text.get("1.0", "end")
    assert app._worker is None


def test_app_refuses_to_start_without_token(tk_root, tmp_path, monkeypatch):
    from cafeparser.config import Settings

    settings = Settings(project_root=tmp_path)  # без токена
    app = gui_app.CafeParserApp(tk_root, settings)
    shown = {}
    monkeypatch.setattr(gui_app.messagebox, "showerror", lambda title, msg: shown.setdefault("err", msg))
    app.groups_text.delete("1.0", "end")
    app.groups_text.insert("1.0", "surfcoffee\n")
    app.start_parsing()
    assert "токен" in shown["err"].lower()
    assert app._worker is None


def test_self_test_writes_report(tk_root, tmp_settings):
    make_menu_files(tmp_settings)
    report_path = tmp_settings.project_root / "self_test_report.json"
    code = gui_app.run_self_test(tmp_settings, report_path, root=tk_root)
    assert code == 0
    import json

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["ok"] is True
    assert report["venues"] == 1
    assert report["dish_rows"] == 3
    assert report["selected_dish"] in ("Вода", "Латте", "Чизкейк")
    assert report["photo_loaded"] is (report["selected_dish"] == "Латте")


def test_app_parses_website_without_vk_token(tk_root, tmp_path):
    from cafeparser.config import Settings
    from cafeparser.web import WebFetcher

    settings = Settings(project_root=tmp_path)  # без токена ВК
    html = (
        '<html><head><title>Кофейня</title>'
        '<script type="application/ld+json">{"@context": "https://schema.org", "@type": "Menu", '
        '"hasMenuSection": [{"@type": "MenuSection", "name": "Кофе", "hasMenuItem": ['
        '{"@type": "MenuItem", "name": "Латте", "offers": {"price": "250", "priceCurrency": "RUB"}}'
        ']}]}</script></head><body><h1>Меню</h1></body></html>'
    )

    def http_get(url, timeout):
        return 200, {"content-type": "text/html; charset=utf-8"}, html.encode("utf-8")

    def fetcher_factory():
        return WebFetcher(http_get=http_get, timeout=5.0, interval=0.0, max_retries=1, sleep=lambda s: None)

    app = gui_app.CafeParserApp(tk_root, settings, web_fetcher_factory=fetcher_factory)
    app.groups_text.delete("1.0", "end")
    app.groups_text.insert("1.0", "https://coffee.test/menu\n")
    app.start_parsing()
    assert pump_until(tk_root, lambda: app._worker is None, timeout=15.0), "парсинг сайта не завершился"
    tk_root.update()

    log = app.log_text.get("1.0", "end")
    assert "ИТОГ:" in log and "Успешно: 1" in log
    assert (settings.menus_dir / "coffee.test_menu.json").exists()
    assert any(v.name == "Кофейня" for v in app._venues)

    dish_iid = next(i for i, (k, _d) in app._tree_items.items() if k == "dish")
    app.tree.selection_set(dish_iid)
    app._on_tree_select()
    assert "Ссылка: https://coffee.test/menu" in app.meta_var.get()
    assert app.link_button.cget("text") == "Открыть на сайте"
    assert str(app.link_button.cget("state")) == "normal"


def test_app_parses_menu_image_with_ai(tk_root, tmp_path):
    from cafeparser.config import Settings
    from PIL import Image

    (tmp_path / "menu_pic").mkdir()
    Image.new("RGB", (600, 400), (210, 200, 190)).save(tmp_path / "menu_pic" / "menu.jpg", "JPEG")

    class FakeAI:
        model = "fake-vision"

        def __init__(self):
            self.calls = 0

        def chat(self, messages, **kwargs):
            self.calls += 1
            return ('{"venue_name": "Кафе Пик", "dishes": ['
                    '{"section": "Супы", "title": "Борщ", "price": 300, "weight": 350}]}')

    settings = Settings(project_root=tmp_path)  # без токена ВК
    ai = FakeAI()
    app = gui_app.CafeParserApp(tk_root, settings, ai_client_factory=lambda: ai)
    app.groups_text.delete("1.0", "end")
    app.groups_text.insert("1.0", "[Кафе Пик]\nmenu = menu_pic/menu.jpg\n")
    app.start_parsing()
    assert pump_until(tk_root, lambda: app._worker is None, timeout=15.0), "парсинг картинки не завершился"
    tk_root.update()

    log = app.log_text.get("1.0", "end")
    assert "ИТОГ:" in log and "Успешно: 1" in log and "Кафе Пик" in log
    assert ai.calls == 1
    assert (settings.menus_dir / "kafe_pik.json").exists()
    assert any(v.name == "Кафе Пик" for v in app._venues)


def test_app_refuses_menu_source_without_ai_config(tk_root, tmp_path, monkeypatch):
    from cafeparser.config import Settings

    settings = Settings(project_root=tmp_path)  # PLUSVIBE_* не заданы
    app = gui_app.CafeParserApp(tk_root, settings)
    shown = {}
    monkeypatch.setattr(gui_app.messagebox, "showerror", lambda title, msg: shown.setdefault("err", msg))
    app.groups_text.delete("1.0", "end")
    app.groups_text.insert("1.0", "menu = menu_pic/menu.jpg\n")
    app.start_parsing()
    assert "PLUSVIBE" in shown["err"] or "ИИ" in shown["err"]
    assert app._worker is None


def test_app_switches_source_files(tk_root, tmp_settings):
    (tmp_settings.project_root / "groups.txt").write_text("surfcoffee\n", encoding="utf-8")
    (tmp_settings.project_root / "groups_2.txt").write_text("https://coffee.test/menu\n", encoding="utf-8")
    app = gui_app.CafeParserApp(tk_root, tmp_settings)
    assert list(app.groups_file_combo["values"]) == ["groups.txt", "groups_2.txt"]
    assert app.groups_file_var.get() == "groups.txt"
    assert app.groups_text.get("1.0", "end").strip() == "surfcoffee"

    app.groups_file_var.set("groups_2.txt")
    app._on_groups_file_selected()
    assert app.groups_text.get("1.0", "end").strip() == "https://coffee.test/menu"
    assert "groups_2.txt" in app.save_groups_button.cget("text")

    app.groups_text.insert("end", "\nhttps://second.test/menu\n")
    app.save_groups_file()
    saved = (tmp_settings.project_root / "groups_2.txt").read_text(encoding="utf-8")
    assert "https://second.test/menu" in saved
    # groups.txt не изменился
    assert (tmp_settings.project_root / "groups.txt").read_text(encoding="utf-8").strip() == "surfcoffee"
    app._refresh_groups_files()
    assert app.groups_file_var.get() == "groups_2.txt"


def test_app_full_cycle_parses_then_builds_rating(tk_root, tmp_path):
    from cafeparser.config import Settings
    from cafeparser.web import WebFetcher
    from helpers import FakeAI

    def page(title: str, price: str) -> str:
        return (
            f'<html><head><title>{title}</title>'
            '<script type="application/ld+json">{"@context": "https://schema.org", "@type": "Menu", '
            '"hasMenuSection": [{"@type": "MenuSection", "name": "Кофе", "hasMenuItem": ['
            f'{{"@type": "MenuItem", "name": "Латте", "offers": {{"price": "{price}", "priceCurrency": "RUB"}}}}'
            ']}]}</script></head><body><h1>Меню</h1></body></html>'
        )

    pages = {"https://a.test/menu": page("Кафе А", "250"), "https://b.test/menu": page("Кафе Б", "300")}

    def http_get(url, timeout):
        body = pages.get(url)
        if body is None:
            return 404, {"content-type": "text/html; charset=utf-8"}, b"not found"
        return 200, {"content-type": "text/html; charset=utf-8"}, body.encode("utf-8")

    def fetcher_factory():
        return WebFetcher(http_get=http_get, timeout=5.0, interval=0.0, max_retries=1, sleep=lambda s: None)

    ai = FakeAI(common_dishes=[{"name": "Латте", "matches": {"a.test_menu": 1, "b.test_menu": 1}}])
    settings = Settings(project_root=tmp_path)
    app = gui_app.CafeParserApp(
        tk_root, settings, web_fetcher_factory=fetcher_factory, ai_client_factory=lambda: ai
    )
    app.groups_text.delete("1.0", "end")
    app.groups_text.insert("1.0", "https://a.test/menu\nhttps://b.test/menu\n")
    app.start_full_cycle()
    assert pump_until(
        tk_root,
        lambda: app._worker is None and app._stage2_worker is None and not app._full_cycle_active,
        timeout=30.0,
    ), "полный цикл не завершился"
    tk_root.update()

    log = app.log_text.get("1.0", "end")
    assert "Полный цикл" in log
    assert "Полный цикл завершён" in log
    assert "Успешно: 2" in log
    # этап 1 сохранил меню
    assert (settings.menus_dir / "a.test_menu.json").exists()
    assert (settings.menus_dir / "b.test_menu.json").exists()
    # этап 2 запустился автоматически и построил рейтинг
    assert (settings.reports_dir / "stage2_latest.json").is_file()
    assert len(app.stage2_tree.get_children("")) == 2
    assert len(app.price_tree.get_children("")) >= 1
    assert app.status_var.get().startswith("Полный цикл завершён")
    assert str(app.start_button.cget("state")) == "normal"
    assert str(app.full_cycle_button.cget("state")) == "normal"
    assert str(app.stop_button.cget("state")) == "disabled"


def test_top_tab_renamed_to_rating(tk_root, tmp_settings):
    app = gui_app.CafeParserApp(tk_root, tmp_settings)
    assert app.notebook.tab(app.tab_top, "text").strip() == "Рейтинг"
    assert app.notebook.tab(app.tab_prices, "text").strip() == "Цены"

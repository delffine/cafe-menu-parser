import json
from pathlib import Path

from cafeparser.gui import model
from cafeparser.menu_parser import ProgressEvent


def dish(id=1, title="Латте", price=250.0, price_text="250 ₽", currency="RUB", old_price=None,
         category="Кофе", albums=None, availability="available", weight=None, url="https://vk.com/product-1_1",
         description="Эспрессо с молоком", photos=None):
    return {
        "id": id, "owner_id": -1, "title": title, "description": description, "price": price,
        "old_price": old_price, "currency": currency, "price_text": price_text,
        "availability": availability, "category": category, "category_id": 1,
        "albums": albums if albums is not None else ["Напитки"], "weight": weight, "url": url,
        "photos": photos or [],
    }


def menu(name="Кафе", screen_name="cafe", dishes=None):
    return {
        "venue": {"vk_group_id": 1, "owner_id": -1, "name": name, "screen_name": screen_name,
                  "url": f"https://vk.com/{screen_name}"},
        "parsed_at": "2026-01-15T10:00:00+00:00",
        "dishes": dishes or [],
    }


# ---------- цена и строки ----------


def test_format_price_uses_price_text_then_formats_value():
    assert model.format_price(dish(price=250.0, price_text="250 ₽")) == "250 ₽"
    assert model.format_price(dish(price=1400.0, price_text=None)) == "1 400 ₽"
    assert model.format_price(dish(price=2055.0, price_text=None, currency="RUB")) == "2 055 ₽"
    assert model.format_price(dish(price=250.5, price_text=None)) == "250.50 ₽"
    assert model.format_price(dish(price=10.0, price_text=None, currency="USD")) == "10 $"
    assert model.format_price(dish(price=10.0, price_text=None, currency="XYZ")) == "10 XYZ"
    assert model.format_price(dish(price=None, price_text=None)) == "цена не указана"
    assert model.format_price(dish(price=None, price_text="бесплатно")) == "бесплатно"


def test_format_old_price():
    assert model.format_old_price(dish(old_price=None)) == ""
    assert model.format_old_price(dish(price=320.0, price_text="320 ₽", old_price=400.0)) == "было 400 ₽"


def test_dish_line_marks_unavailable_items():
    assert model.dish_line(dish(title="Латте", price_text="250 ₽")) == "Латте — 250 ₽"
    assert "удалён" in model.dish_line(dish(title="Снят", availability="removed"))
    assert "недоступен" in model.dish_line(dish(title="Скрыт", availability="unavailable"))
    assert model.dish_line({"title": None, "price": None}) == "Без названия — цена не указана"


# ---------- иерархия ----------


def test_build_hierarchy_by_albums_places_dishes_and_sorts():
    menus = [menu(dishes=[
        dish(id=1, title="Чизкейк", albums=["Десерты"]),
        dish(id=2, title="Латте", albums=["Напитки"]),
        dish(id=3, title="Американо", albums=["Напитки", "Хиты"]),
        dish(id=4, title="Суп", albums=[]),
    ])]
    venues = model.build_hierarchy(menus, model.GROUP_ALBUMS)
    assert len(venues) == 1
    venue = venues[0]
    assert venue.name == "Кафе" and venue.dishes_total == 4
    assert [c.title for c in venue.categories] == ["Десерты", "Напитки", "Хиты", model.NO_ALBUM_TITLE]
    by_title = {c.title: [d["title"] for d in c.dishes] for c in venue.categories}
    assert by_title["Напитки"] == ["Американо", "Латте"]
    assert by_title["Хиты"] == ["Американо"]
    assert by_title[model.NO_ALBUM_TITLE] == ["Суп"]


def test_build_hierarchy_by_categories():
    menus = [menu(dishes=[
        dish(id=1, title="Пицца А", category="Пицца"),
        dish(id=2, title="Ролл", category="Суши и роллы"),
        dish(id=3, title="Пицца Б", category="Пицца"),
        dish(id=4, title="Без категории", category=None),
    ])]
    venues = model.build_hierarchy(menus, model.GROUP_CATEGORIES)
    assert [c.title for c in venues[0].categories] == ["Пицца", "Суши и роллы", model.NO_CATEGORY_TITLE]
    assert [d["title"] for d in venues[0].categories[0].dishes] == ["Пицца А", "Пицца Б"]


def test_filter_hierarchy_by_dish_title():
    menus = [
        menu(name="Кафе А", dishes=[dish(id=1, title="Латте"), dish(id=2, title="Чизкейк")]),
        menu(name="Кафе Б", screen_name="b", dishes=[dish(id=3, title="Латте-раф", category="Кофе", albums=["Напитки"])]),
    ]
    venues = model.build_hierarchy(menus, model.GROUP_ALBUMS)
    filtered = model.filter_hierarchy(venues, "  ЛАТТЕ ")
    assert [v.name for v in filtered] == ["Кафе А", "Кафе Б"]
    assert [d["title"] for d in filtered[0].categories[0].dishes] == ["Латте"]
    assert filtered[0].dishes_total == 1
    assert model.filter_hierarchy(venues, "нет такого") == []
    assert model.filter_hierarchy(venues, "") is venues
    assert model.filter_hierarchy(venues, "   ") is venues


# ---------- детали блюда ----------


def test_dish_details_contains_all_fields():
    rows = dict(model.dish_details(dish(weight=300, old_price=300.0, albums=["Напитки", "Хиты"])))
    assert rows["Название"] == "Латте"
    assert rows["Цена"] == "250 ₽"
    assert rows["Старая цена"] == "было 300 ₽"
    assert rows["Категория"] == "Кофе"
    assert rows["Подборки"] == "Напитки, Хиты"
    assert rows["Вес"] == "300 г"
    assert rows["Наличие"] == "в продаже"
    assert rows["Ссылка ВК"] == "https://vk.com/product-1_1"
    assert rows["ID товара"] == "1"


def test_dish_details_minimal_dish():
    rows = dict(model.dish_details({"id": 5, "title": "Вода"}))
    assert rows["Цена"] == "цена не указана"
    assert rows["Категория"] == "не указана"
    assert rows["Подборки"] == "нет"
    assert "Вес" not in rows
    assert rows["Наличие"] == "в продаже"
    assert rows["Ссылка ВК"] == "—"


def test_category_price_range():
    dishes = [dish(price=30.0, price_text="30 ₽"), dish(price=2055.0, price_text="2 055 ₽"), dish(price=None)]
    assert model.category_price_range(dishes) == "Цены: от 30 ₽ до 2 055 ₽"
    assert model.category_price_range([dish(price=100.0, price_text="100 ₽")]) == "Цена: 100 ₽"
    assert model.category_price_range([dish(price=None)]) == ""
    assert model.category_price_range([]) == ""


# ---------- загрузка меню с диска ----------


def test_load_venues_reads_json_files_and_skips_broken(tmp_path: Path):
    menus_dir = tmp_path / "menus"
    menus_dir.mkdir()
    (menus_dir / "b.json").write_text(json.dumps(menu(name="Яблоко"), ensure_ascii=False), encoding="utf-8")
    (menus_dir / "a.json").write_text(json.dumps(menu(name="арбуз"), ensure_ascii=False), encoding="utf-8")
    (menus_dir / "index.json").write_text("{}", encoding="utf-8")
    (menus_dir / "broken.json").write_text("{не json", encoding="utf-8")
    (menus_dir / "other.json").write_text('{"foo": 1}', encoding="utf-8")

    menus, warnings = model.load_venues(menus_dir)
    assert [m["venue"]["name"] for m in menus] == ["арбуз", "Яблоко"]
    assert [m["_file"] for m in menus] == ["a.json", "b.json"]
    assert len(warnings) == 2
    assert any("broken.json" in w for w in warnings)
    assert any("other.json" in w for w in warnings)


def test_load_venues_missing_dir(tmp_path: Path):
    assert model.load_venues(tmp_path / "nope") == ([], [])


# ---------- форматирование событий парсера ----------


def test_format_event_styles_and_text():
    text, style = model.format_event(ProgressEvent("group_started", "surfcoffee", "[1/3] Группа «surfcoffee»"), "12:00:01")
    assert style == "head" and "12:00:01" in text and "surfcoffee" in text
    text, style = model.format_event(ProgressEvent("item", "surfcoffee", "Товар: Латте"), "12:00:02")
    assert style == "info" and "Латте" in text
    text, style = model.format_event(ProgressEvent("group_finished", "surfcoffee", "Готово"), "12:00:03")
    assert style == "ok" and "Готово" in text
    text, style = model.format_event(ProgressEvent("group_error", "x", "Access denied"), "12:00:04")
    assert style == "error" and "Access denied" in text
    text, style = model.format_event(ProgressEvent("fatal", "x", "boom"), "12:00:05")
    assert style == "error"


# ---------- таблица цен на общие блюда ----------


def price_report():
    return {
        "venues": [
            {"rank": 1, "name": "Кафе Бета", "screen_name": "beta"},
            {"rank": 2, "name": "Кафе Альфа", "screen_name": "alpha"},
            {"rank": 3, "name": "Кафе Гамма", "screen_name": "gamma"},
        ],
        "common_dishes": [
            {"name": "Шаурма с курицей", "matches": {
                "alpha": {"title": "Шаурма", "price": 300.0, "price_text": "300 ₽", "weight_grams": 300},
                "beta": {"title": "ШАУРМА КЛАССИЧЕСКАЯ", "price": 250.0, "price_text": "250 ₽", "weight_grams": 350},
                "gamma": {"title": "Шаурма", "price": 280.0, "price_text": "280 ₽", "weight_grams": None},
            }},
            {"name": "Пицца Пепперони", "matches": {
                "alpha": {"title": "Пепперони", "price": 600.0, "price_text": "600 ₽", "weight_grams": 600},
                "beta": {"title": "ПЕППЕРОНИ", "price": 550.0, "price_text": "550 ₽", "weight_grams": 550},
            }},
            {"name": "Кола", "matches": {
                "gamma": {"title": "Кола", "price": None, "price_text": None, "weight_grams": 500},
            }},
        ],
    }


def test_format_price_cell_combines_price_and_weight():
    assert model.format_price_cell(250.0, 350, "250 ₽") == "250 ₽ (350 г)"
    assert model.format_price_cell(280.0, None, "280 ₽") == "280 ₽"
    assert model.format_price_cell(150.0, None, None) == "150 ₽"
    assert model.format_price_cell(None, 300, "300 ₽") == "—"
    assert model.format_price_cell(None, None, None) == "—"
    assert model.format_price_cell(1200.0, "100", None) == "1 200 ₽ (100 г)"


def test_build_price_table_default_order_cells_and_average():
    table = model.build_price_table(price_report())
    assert [v["key"] for v in table["venues"]] == ["beta", "alpha", "gamma"]
    assert [v["name"] for v in table["venues"]] == ["Кафе Бета", "Кафе Альфа", "Кафе Гамма"]
    assert table["sort_by"] is None

    rows = {r["name"]: r for r in table["rows"]}
    assert list(rows) == ["Шаурма с курицей", "Пицца Пепперони", "Кола"]
    assert rows["Шаурма с курицей"]["cells"] == {
        "beta": "250 ₽ (350 г)",
        "alpha": "300 ₽ (300 г)",
        "gamma": "280 ₽",
    }
    assert rows["Шаурма с курицей"]["average"] == 276.67
    assert rows["Шаурма с курицей"]["average_text"] == "276.67 ₽"

    assert rows["Пицца Пепперони"]["cells"]["gamma"] == "—"
    assert rows["Пицца Пепперони"]["average"] == 575.0
    assert rows["Пицца Пепперони"]["average_text"] == "575 ₽"

    assert rows["Кола"]["cells"] == {"beta": "—", "alpha": "—", "gamma": "—"}
    assert rows["Кола"]["average"] is None and rows["Кола"]["average_text"] == "—"


def test_build_price_table_sorts_venues_by_dish_price_ascending():
    table = model.build_price_table(price_report(), sort_by="Шаурма с курицей")
    assert [v["key"] for v in table["venues"]] == ["beta", "gamma", "alpha"]  # 250, 280, 300
    assert table["sort_by"] == "Шаурма с курицей"
    row = next(r for r in table["rows"] if r["name"] == "Шаурма с курицей")
    assert row["average"] == 276.67  # средняя не зависит от сортировки

    # у «Пиццы Пепперони» нет цены у Гаммы — она в конце
    table = model.build_price_table(price_report(), sort_by="Пицца Пепперони")
    assert [v["key"] for v in table["venues"]] == ["beta", "alpha", "gamma"]

    # сортировка по названию без учёта регистра
    table = model.build_price_table(price_report(), sort_by="  шаурма С КУРИЦЕЙ ")
    assert table["sort_by"] == "Шаурма с курицей"
    assert [v["key"] for v in table["venues"]] == ["beta", "gamma", "alpha"]

    # неизвестное блюдо — порядок по умолчанию
    table = model.build_price_table(price_report(), sort_by="Нет такого")
    assert [v["key"] for v in table["venues"]] == ["beta", "alpha", "gamma"]
    assert table["sort_by"] is None


def test_build_price_table_handles_empty_and_foreign_venues():
    empty = {"venues": [], "rows": [], "sort_by": None, "mode": "price", "average_header": "Средняя цена"}
    assert model.build_price_table(None) == empty
    assert model.build_price_table({"venues": [], "common_dishes": []}) == empty
    # заведение только в matches (нет в venues отчёта) добавляется колонкой
    table = model.build_price_table({
        "venues": [{"name": "Кафе", "screen_name": "cafe"}],
        "common_dishes": [{"name": "Борщ", "matches": {
            "cafe": {"price": 300.0, "price_text": "300 ₽", "weight_grams": None},
            "extra": {"price": 250.0, "price_text": "250 ₽", "weight_grams": 350},
        }}],
    })
    assert [v["key"] for v in table["venues"]] == ["cafe", "extra"]
    assert table["venues"][1]["name"] == "extra"
    row = table["rows"][0]
    assert row["cells"] == {"cafe": "300 ₽", "extra": "250 ₽ (350 г)"}
    assert row["average"] == 275.0


def test_format_per_gram_cell():
    assert model.format_per_gram_cell(1.455) == "1,455 ₽/г"
    assert model.format_per_gram_cell(2.0) == "2,000 ₽/г"
    assert model.format_per_gram_cell(0.7142857) == "0,714 ₽/г"
    assert model.format_per_gram_cell(None) == ""
    assert model.format_per_gram_cell("abc") == ""


def test_build_price_table_per_gram_mode():
    table = model.build_price_table(price_report(), mode=model.PRICE_MODE_PER_GRAM)
    assert table["mode"] == "per_gram"
    assert table["average_header"] == "Средняя цена/г"
    assert [v["key"] for v in table["venues"]] == ["beta", "alpha", "gamma"]
    rows = {r["name"]: r for r in table["rows"]}

    shawarma = rows["Шаурма с курицей"]
    # beta: 250/350 ≈ 0,714; alpha: 300/300 = 1,000; gamma — вес не указан → не выводится
    assert shawarma["cells"] == {"beta": "0,714 ₽/г", "alpha": "1,000 ₽/г", "gamma": ""}
    assert shawarma["per_grams"]["gamma"] is None
    assert shawarma["average"] == 0.857
    assert shawarma["average_text"] == "0,857 ₽/г"

    pizza = rows["Пицца Пепперони"]
    assert pizza["cells"] == {"beta": "1,000 ₽/г", "alpha": "1,000 ₽/г", "gamma": ""}
    assert pizza["average"] == 1.0 and pizza["average_text"] == "1,000 ₽/г"

    cola = rows["Кола"]  # цена не указана — не участвует
    assert cola["cells"] == {"beta": "", "alpha": "", "gamma": ""}
    assert cola["average"] is None and cola["average_text"] == "—"


def test_build_price_table_per_gram_sorting_differs_from_absolute():
    # абсолютная цена: beta 250 → gamma 280 → alpha 300
    absolute = model.build_price_table(price_report(), sort_by="Шаурма с курицей")
    assert [v["key"] for v in absolute["venues"]] == ["beta", "gamma", "alpha"]
    assert absolute["mode"] == "price"

    # цена за грамм: beta 0,714 → alpha 1,000 → gamma без веса в конце
    relative = model.build_price_table(
        price_report(), sort_by="Шаурма с курицей", mode=model.PRICE_MODE_PER_GRAM
    )
    assert [v["key"] for v in relative["venues"]] == ["beta", "alpha", "gamma"]
    assert relative["sort_by"] == "Шаурма с курицей"

    # неизвестный режим — как абсолютные цены
    fallback = model.build_price_table(price_report(), mode="unknown")
    assert fallback["mode"] == "price" and fallback["average_header"] == "Средняя цена"


def test_list_source_files_orders_groups_and_numbered(tmp_path):
    assert model.list_source_files(tmp_path) == ["groups.txt"]
    for name in ("groups_10.txt", "groups_2.txt", "groups.txt", "other.txt"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    assert model.list_source_files(tmp_path) == ["groups.txt", "groups_2.txt", "groups_10.txt"]

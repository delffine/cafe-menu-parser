"""Тесты вкладки «Цены»: таблица цен на общие блюда и сортировка заведений по блюду."""
import json

import pytest

tk = pytest.importorskip("tkinter")

from cafeparser.gui import app as gui_app  # noqa: E402
from cafeparser.gui import model  # noqa: E402


def make_report():
    return {
        "generated_at": "2026-01-15T10:00:00+00:00",
        "model": "fake",
        "venues": [
            {"rank": 1, "name": "Кафе Бета", "screen_name": "beta"},
            {"rank": 2, "name": "Кафе Альфа", "screen_name": "alpha"},
            {"rank": 3, "name": "Кафе Гамма", "screen_name": "gamma"},
        ],
        "common_dishes": [
            {"name": "Шаурма с курицей", "matches": {
                "alpha": {"price": 300.0, "price_text": "300 ₽", "weight_grams": 300},
                "beta": {"price": 250.0, "price_text": "250 ₽", "weight_grams": 350},
                "gamma": {"price": 280.0, "price_text": "280 ₽", "weight_grams": None},
            }},
            {"name": "Пицца Пепперони", "matches": {
                "alpha": {"price": 600.0, "price_text": "600 ₽", "weight_grams": 600},
                "beta": {"price": 550.0, "price_text": "550 ₽", "weight_grams": 550},
            }},
        ],
    }


def write_report(settings, report=None):
    settings.reports_dir.mkdir(parents=True, exist_ok=True)
    (settings.reports_dir / "stage2_latest.json").write_text(
        json.dumps(report or make_report(), ensure_ascii=False), encoding="utf-8"
    )


def displayed(app):
    """(заголовки в порядке отображения, значения строки по заголовкам)."""
    tree = app.price_tree

    def headers():
        display = tree["displaycolumns"]
        if display in ("#all", ("#all",)):
            display = tree["columns"]
        return [tree.heading(col, "text") for col in display]

    def row_values(iid):
        by_column = dict(zip(tree["columns"], tree.item(iid, "values")))
        display = tree["displaycolumns"]
        if display in ("#all", ("#all",)):
            display = tree["columns"]
        return [by_column[col] for col in display]

    return headers(), row_values


def test_prices_tab_empty_state(tk_root, tmp_settings):
    app = gui_app.CafeParserApp(tk_root, tmp_settings)
    assert app.price_tree.get_children("") == ()
    assert "общие блюда" in app.price_hint_var.get()
    assert list(app.price_sort_combo["values"]) == [model.NO_SORT_LABEL]


def test_prices_tab_no_common_dishes_hint(tk_root, tmp_settings):
    write_report(tmp_settings, {"venues": [{"name": "Кафе", "screen_name": "cafe"}], "common_dishes": []})
    app = gui_app.CafeParserApp(tk_root, tmp_settings)
    assert app.price_tree.get_children("") == ()
    assert "нет общих блюд" in app.price_hint_var.get()


def test_prices_tab_builds_table_with_average_column_last(tk_root, tmp_settings):
    write_report(tmp_settings)
    app = gui_app.CafeParserApp(tk_root, tmp_settings)
    rows = app.price_tree.get_children("")
    assert len(rows) == 2
    headers, row_values = displayed(app)

    # порядок колонок по умолчанию — как заведения в отчёте; средняя цена всегда последняя
    assert headers == ["Блюдо", "Кафе Бета", "Кафе Альфа", "Кафе Гамма", "Средняя цена"]
    assert row_values(rows[0]) == [
        "Шаурма с курицей", "250 ₽ (350 г)", "300 ₽ (300 г)", "280 ₽", "276.67 ₽",
    ]
    assert row_values(rows[1]) == [
        "Пицца Пепперони", "550 ₽ (550 г)", "600 ₽ (600 г)", "—", "575 ₽",
    ]
    assert list(app.price_sort_combo["values"]) == [
        model.NO_SORT_LABEL, "Шаурма с курицей", "Пицца Пепперони",
    ]
    assert "Кликните" in app.price_hint_var.get()


def test_prices_tab_sort_venues_by_selected_dish(tk_root, tmp_settings):
    write_report(tmp_settings)
    app = gui_app.CafeParserApp(tk_root, tmp_settings)
    rows = app.price_tree.get_children("")

    # выбираем блюдо «Шаурма с курицей» → заведения от дешёвого к дорогому: Бета, Гамма, Альфа
    app.price_tree.selection_set(rows[0])
    app._on_price_select()
    headers, row_values = displayed(app)
    assert headers == ["Блюдо", "Кафе Бета", "Кафе Гамма", "Кафе Альфа", "Средняя цена"]
    assert row_values(rows[0]) == [
        "Шаурма с курицей", "250 ₽ (350 г)", "280 ₽", "300 ₽ (300 г)", "276.67 ₽",
    ]
    assert app.price_sort_var.get() == "Шаурма с курицей"
    assert "Шаурма с курицей" in app.price_hint_var.get()
    # выделение осталось на той же строке
    assert app.price_tree.selection() == (rows[0],)

    # выбираем «Пиццу Пепперони»: Гамма без цены — в конце, средняя всё ещё последняя
    rows = app.price_tree.get_children("")
    pizza_iid = next(i for i in rows if app._price_dish_by_iid[i] == "Пицца Пепперони")
    app.price_tree.selection_set(pizza_iid)
    app._on_price_select()
    headers, row_values = displayed(app)
    assert headers == ["Блюдо", "Кафе Бета", "Кафе Альфа", "Кафе Гамма", "Средняя цена"]
    assert row_values(pizza_iid) == [
        "Пицца Пепперони", "550 ₽ (550 г)", "600 ₽ (600 г)", "—", "575 ₽",
    ]
    assert app.price_sort_var.get() == "Пицца Пепперони"

    # сброс сортировки из списка → порядок колонок как в отчёте
    app.price_sort_var.set(model.NO_SORT_LABEL)
    app._on_price_sort_selected()
    headers, _ = displayed(app)
    assert headers == ["Блюдо", "Кафе Бета", "Кафе Альфа", "Кафе Гамма", "Средняя цена"]
    assert app.price_sort_var.get() == model.NO_SORT_LABEL
    assert "Кликните" in app.price_hint_var.get()


def test_prices_tab_reload_picks_up_new_report(tk_root, tmp_settings):
    app = gui_app.CafeParserApp(tk_root, tmp_settings)
    assert app.price_tree.get_children("") == ()
    write_report(tmp_settings)
    app.reload_prices()
    assert len(app.price_tree.get_children("")) == 2
    assert list(app.price_sort_combo["values"])[1:] == ["Шаурма с курицей", "Пицца Пепперони"]


def test_prices_tab_columns_fit_window_for_many_venues(tk_root, tmp_settings):
    report = make_report()
    report["venues"] = [
        {"rank": i + 1, "name": f"Кафе {i + 1}", "screen_name": f"v{i}"} for i in range(8)
    ]
    report["common_dishes"] = [{
        "name": "Борщ",
        "matches": {
            f"v{i}": {"price": float(300 + i), "price_text": f"{300 + i} ₽", "weight_grams": 300}
            for i in range(8)
        },
    }]
    write_report(tmp_settings, report)
    app = gui_app.CafeParserApp(tk_root, tmp_settings)
    tree = app.price_tree
    widths = [int(tree.column(col, "width")) for col in tree["columns"]]
    # таблица из 8 заведений помещается в окно 1300 px: средняя цена видна без прокрутки
    assert sum(widths) <= 1260
    headers, row_values = displayed(app)
    assert headers[0] == "Блюдо" and headers[-1] == "Средняя цена"
    assert row_values(app.price_tree.get_children("")[0])[-1] == "303.50 ₽"


def test_prices_tab_switches_to_per_gram_mode(tk_root, tmp_settings):
    write_report(tmp_settings)
    app = gui_app.CafeParserApp(tk_root, tmp_settings)
    rows = app.price_tree.get_children("")
    headers, row_values = displayed(app)
    assert headers == ["Блюдо", "Кафе Бета", "Кафе Альфа", "Кафе Гамма", "Средняя цена"]
    assert row_values(rows[0]) == [
        "Шаурма с курицей", "250 ₽ (350 г)", "300 ₽ (300 г)", "280 ₽", "276.67 ₽",
    ]

    # переключаем на цену за грамм
    app.price_mode_var.set(model.PRICE_MODE_PER_GRAM)
    app._on_price_mode_changed()
    headers, row_values = displayed(app)
    assert headers == ["Блюдо", "Кафе Бета", "Кафе Альфа", "Кафе Гамма", "Средняя цена/г"]
    rows = app.price_tree.get_children("")
    assert row_values(rows[0]) == [
        "Шаурма с курицей", "0,714 ₽/г", "1,000 ₽/г", "", "0,857 ₽/г",
    ]
    assert row_values(rows[1]) == [
        "Пицца Пепперони", "1,000 ₽/г", "1,000 ₽/г", "", "1,000 ₽/г",
    ]
    assert "за грамм" in app.price_hint_var.get()

    # обратно на абсолютные цены
    app.price_mode_var.set(model.PRICE_MODE_PRICE)
    app._on_price_mode_changed()
    headers, _ = displayed(app)
    assert headers[-1] == "Средняя цена"


def test_prices_tab_sorting_follows_mode(tk_root, tmp_settings):
    write_report(tmp_settings)
    app = gui_app.CafeParserApp(tk_root, tmp_settings)
    rows = app.price_tree.get_children("")

    # сортировка по абсолютной цене: Бета 250 → Гамма 280 → Альфа 300
    app.price_tree.selection_set(rows[0])
    app._on_price_select()
    headers, _ = displayed(app)
    assert headers == ["Блюдо", "Кафе Бета", "Кафе Гамма", "Кафе Альфа", "Средняя цена"]

    # переключаем на цену за грамм — сортировка по относительной цене: Бета 0,714 → Альфа 1,000 → Гамма без веса
    app.price_mode_var.set(model.PRICE_MODE_PER_GRAM)
    app._on_price_mode_changed()
    headers, row_values = displayed(app)
    assert headers == ["Блюдо", "Кафе Бета", "Кафе Альфа", "Кафе Гамма", "Средняя цена/г"]
    assert app.price_sort_var.get() == "Шаурма с курицей"
    rows = app.price_tree.get_children("")
    assert row_values(rows[0]) == [
        "Шаурма с курицей", "0,714 ₽/г", "1,000 ₽/г", "", "0,857 ₽/г",
    ]
    assert "за грамм" in app.price_hint_var.get()

    # обратно на абсолютные — порядок снова по абсолютной цене
    app.price_mode_var.set(model.PRICE_MODE_PRICE)
    app._on_price_mode_changed()
    headers, _ = displayed(app)
    assert headers == ["Блюдо", "Кафе Бета", "Кафе Гамма", "Кафе Альфа", "Средняя цена"]
    assert app.price_sort_var.get() == "Шаурма с курицей"

"""Тесты вкладки «Рейтинг» (этап 2) в десктопном приложении."""
import json
import time
from pathlib import Path

import pytest

tk = pytest.importorskip("tkinter")

from cafeparser.gui import app as gui_app  # noqa: E402
from cafeparser.stage2 import report as report_mod  # noqa: E402
from cafeparser.stage2.comparator import run_stage2  # noqa: E402
from helpers import (  # noqa: E402
    FakeAI,
    default_common_dishes,
    stage2_menu_set,
    write_menu_file,
)

VENUE_SCORES = {
    "Кафе Альфа": {"balance_score": 7, "balance_comment": "разнообразно", "description_score": 8, "description_comment": "подробно"},
    "Кафе Бета": {"balance_score": 3, "balance_comment": "пицца и роллы", "description_score": 5, "description_comment": "коротко"},
    "Кафе Гамма": {"balance_score": 2, "balance_comment": "только шаурма", "description_score": 4, "description_comment": "мало"},
}


def prepare_menus(settings):
    for key, menu in stage2_menu_set().items():
        write_menu_file(settings.menus_dir, key, menu)


def make_ai():
    return FakeAI(common_dishes=default_common_dishes(), venue_scores=VENUE_SCORES)


def pump_until(root, predicate, timeout=20.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        root.update()
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_stage2_tab_empty_state(tk_root, tmp_settings):
    app = gui_app.CafeParserApp(tk_root, tmp_settings)
    assert app.stage2_tree.get_children("") == ()
    assert "Отчёт" in app.stage2_details_text.get("1.0", "end")


def test_stage2_tab_runs_comparison_and_populates_table(tk_root, tmp_settings):
    prepare_menus(tmp_settings)
    ai = make_ai()
    app = gui_app.CafeParserApp(tk_root, tmp_settings, ai_client_factory=lambda: ai)
    app.start_stage2()
    assert pump_until(tk_root, lambda: app._stage2_worker is None and app._stage2_report is not None)
    tk_root.update()

    rows = app.stage2_tree.get_children("")
    assert len(rows) == 3
    first = app.stage2_tree.item(rows[0], "values")
    # колонки: место, заведение, итог, расчёт, сбалансированность, ...
    assert first[0] == "1"
    assert first[1] == "Кафе Бета"
    assert first[2] not in ("", "—")
    assert app.stage2_tree.item(rows[2], "values")[1] == "Кафе Гамма"

    app.stage2_tree.selection_set(rows[0])
    app._on_stage2_select()
    details = app.stage2_details_text.get("1.0", "end")
    assert "Кафе Бета" in details
    assert "Сбалансированность" in details
    assert "Шаурма с курицей" in details

    assert (tmp_settings.reports_dir / "stage2_latest.json").is_file()
    assert (tmp_settings.reports_dir / "stage2_latest.md").is_file()
    log = app.stage2_log_text.get("1.0", "end")
    assert "Запуск сравнения" in log
    assert "Готово" in log
    assert str(app.stage2_start_button.cget("state")) == "normal"
    assert str(app.stage2_stop_button.cget("state")) == "disabled"


def test_stage2_tab_runs_without_ai(tk_root, tmp_settings):
    prepare_menus(tmp_settings)
    app = gui_app.CafeParserApp(tk_root, tmp_settings)
    app.stage2_use_ai_var.set(False)
    app.start_stage2()
    assert pump_until(tk_root, lambda: app._stage2_worker is None and app._stage2_report is not None)
    rows = app.stage2_tree.get_children("")
    assert len(rows) == 3
    # без ИИ рейтинг возглавляет «Кафе Альфа» (лучшие расчётные показатели)
    assert app.stage2_tree.item(rows[0], "values")[1] == "Кафе Альфа"
    rep = json.loads((tmp_settings.reports_dir / "stage2_latest.json").read_text(encoding="utf-8"))
    assert rep["ai_used"] is False


def test_stage2_tab_loads_saved_report_on_start(tk_root, tmp_settings):
    prepare_menus(tmp_settings)
    rep = run_stage2(tmp_settings, ai_client=make_ai())
    report_mod.save_report(rep, tmp_settings.reports_dir, stamp="20260115-120000")

    app = gui_app.CafeParserApp(tk_root, tmp_settings)
    rows = app.stage2_tree.get_children("")
    assert len(rows) == 3
    assert app.stage2_tree.item(rows[0], "values")[1] == "Кафе Бета"
    assert app._stage2_report is not None
    app.stage2_tree.selection_set(rows[1])
    app._on_stage2_select()
    assert "Кафе Альфа" in app.stage2_details_text.get("1.0", "end")


def test_stage2_tab_reports_failure(tk_root, tmp_settings, monkeypatch):
    # меню нет → run_stage2 бросает Stage2Error, вкладка пишет ошибку в журнал
    app = gui_app.CafeParserApp(tk_root, tmp_settings)
    app.stage2_use_ai_var.set(False)
    app.start_stage2()
    assert pump_until(tk_root, lambda: app._stage2_worker is None)
    log = app.stage2_log_text.get("1.0", "end")
    assert "ОШИБКА" in log or "Ошибка" in log
    assert str(app.stage2_start_button.cget("state")) == "normal"

"""Тесты этапа 2: сопоставление общих блюд, скоринг, отчёт и оркестратор run_stage2."""
import json
from pathlib import Path

import pytest

from cafeparser.config import Settings
from cafeparser.stage2 import comparator, report as report_mod
from cafeparser.stage2.comparator import Stage2Error, Stage2Event, Stage2Options, run_stage2
from cafeparser.stage2.common import relative_scores
from helpers import (
    FakeAI,
    default_common_dishes,
    s2_dish,
    s2_menu,
    stage2_menu_set,
    write_menu_file,
)


def prepare_menus(tmp_path: Path) -> Path:
    menus_dir = tmp_path / "data" / "menus"
    for key, menu in stage2_menu_set().items():
        write_menu_file(menus_dir, key, menu)
    return menus_dir


def make_ai(**kwargs) -> FakeAI:
    params = {"common_dishes": default_common_dishes()}
    params.update(kwargs)
    return FakeAI(**params)


VENUE_SCORES = {
    "Кафе Альфа": {"balance_score": 7, "balance_comment": "разнообразно", "description_score": 8, "description_comment": "подробно"},
    "Кафе Бета": {"balance_score": 3, "balance_comment": "пицца и роллы", "description_score": 5, "description_comment": "коротко"},
    "Кафе Гамма": {"balance_score": 2, "balance_comment": "только шаурма", "description_score": 4, "description_comment": "мало"},
}


# ---------- относительные оценки ----------


def test_relative_scores_lower_is_better():
    scores = relative_scores({"a": 100, "b": 200, "c": 300})
    assert scores == {"a": 10.0, "b": 5.5, "c": 1.0}


def test_relative_scores_higher_is_better():
    scores = relative_scores({"a": 100, "b": 200, "c": 300}, lower_is_better=False)
    assert scores == {"a": 1.0, "b": 5.5, "c": 10.0}


def test_relative_scores_equal_values_get_equal_best_score():
    assert relative_scores({"a": 5, "b": 5, "c": 5}) == {"a": 10.0, "b": 10.0, "c": 10.0}
    assert relative_scores({"a": 5}) == {"a": 10.0}
    assert relative_scores({}) == {}


def test_relative_scores_ties_at_best_and_worst():
    scores = relative_scores({"a": 200, "b": 200, "c": 300})
    assert scores == {"a": 10.0, "b": 10.0, "c": 1.0}


# ---------- полный прогон с ИИ-заглушкой ----------


def test_run_stage2_full_report_with_ai(tmp_settings):
    prepare_menus(tmp_settings.project_root)
    ai = make_ai(venue_scores=VENUE_SCORES)
    ai.desc_scores = {"0:alpha": 9, "0:beta": (5, "мало деталей")}
    events = []

    rep = run_stage2(tmp_settings, options=Stage2Options(batch_size=3), on_event=events.append, ai_client=ai)

    assert rep["schema_version"] == 1
    assert rep["ai_used"] is True
    assert rep["model"] == "fake-model"
    assert rep["venues_count"] == 3
    assert rep["common_dishes_count"] == 3
    assert rep["generated_at"]

    # ранжирование: бета 6.46 > альфа 6.28 > гамма 4.68
    order = [(v["rank"], v["screen_name"]) for v in rep["venues"]]
    assert order == [(1, "beta"), (2, "alpha"), (3, "gamma")]

    by_key = {v["screen_name"]: v for v in rep["venues"]}

    # итог = средневзвешенное доступных критериев (веса по умолчанию равные)
    for venue in rep["venues"]:
        available = [v for v in venue["scores"].values() if v is not None]
        assert venue["total_score"] == round(sum(available) / len(available), 2)

    # показатели без ИИ
    alpha = by_key["alpha"]
    assert alpha["computed"]["metrics"]["dishes_total"] == 3
    assert alpha["computed"]["metrics"]["sections_count"] == 3
    assert alpha["computed"]["metrics"]["dishes_with_description"] == 3
    assert alpha["computed"]["metrics"]["weight_share"] == 1.0
    assert alpha["computed"]["scores"]["dishes"] == 7.5
    assert alpha["computed"]["scores"]["sections"] == 7.5
    assert alpha["computed"]["scores"]["description_share"] == 10.0
    assert alpha["computed"]["scores"]["photo_resolution"] == 8.61
    assert by_key["beta"]["computed"]["scores"]["dishes"] == 10.0
    assert by_key["beta"]["computed"]["scores"]["composition_share"] == 0.0
    assert by_key["gamma"]["computed"]["scores"]["photo_share"] == 0.0

    # оценки ИИ заведений
    assert alpha["ai"]["balance"] == {"score": 7, "comment": "разнообразно"}
    assert alpha["ai"]["description_detail"] == {"score": 8, "comment": "подробно"}
    assert by_key["gamma"]["ai"]["balance"]["score"] == 2
    assert alpha["scores"]["balance"] == 7
    assert alpha["scores"]["description_detail"] == 8

    # общие блюда: валидация, порядок, покрытие
    common = rep["common_dishes"]
    assert [c["name"] for c in common] == ["Шаурма с курицей", "Пицца Пепперони", "Ролл Филадельфия"]
    assert [c["coverage"] for c in common] == [3, 2, 2]
    shaurma = common[0]
    assert set(shaurma["matches"]) == {"alpha", "beta", "gamma"}

    m_alpha = shaurma["matches"]["alpha"]
    assert m_alpha["dish_id"] == 1
    assert m_alpha["title"] == "Шаурма с курицей"
    assert m_alpha["price"] == 300.0
    assert m_alpha["weight_grams"] == 300
    assert m_alpha["weight_source"] == "description_weight"
    assert m_alpha["price_per_gram"] == 1.0
    assert m_alpha["photo_quality"] == 9.2
    assert m_alpha["photo_size"] == [1600, 1200]
    assert m_alpha["description_quality"] == {"score": 9, "comment": "норм"}
    assert m_alpha["scores"] == {"price": 1.0, "price_per_gram": 1.0, "description_quality": 9, "photo_quality": 9.2}

    m_beta = shaurma["matches"]["beta"]
    assert m_beta["dish_id"] == 10
    assert m_beta["weight_grams"] == 350
    assert m_beta["price_per_gram"] == round(250 / 350, 3)
    assert m_beta["photo_quality"] == 6.0
    assert m_beta["description_quality"] == {"score": 5, "comment": "мало деталей"}
    assert m_beta["scores"]["price"] == 10.0
    assert m_beta["scores"]["price_per_gram"] == 10.0

    m_gamma = shaurma["matches"]["gamma"]
    assert m_gamma["weight_grams"] == 350
    assert m_gamma["price_per_gram"] == 0.8
    assert m_gamma["photo_quality"] is None
    assert m_gamma["scores"]["price"] == 4.6
    assert m_gamma["scores"]["price_per_gram"] == 7.3
    assert m_gamma["scores"]["description_quality"] == 7
    assert m_gamma["scores"]["photo_quality"] is None

    # пицца: у beta невалидный id gamma отброшен, цены за грамм равны → по 10
    pizza = common[1]
    assert set(pizza["matches"]) == {"alpha", "beta"}
    assert pizza["matches"]["alpha"]["scores"]["price"] == 1.0
    assert pizza["matches"]["beta"]["scores"]["price"] == 10.0
    assert pizza["matches"]["alpha"]["scores"]["price_per_gram"] == 10.0
    assert pizza["matches"]["beta"]["scores"]["price_per_gram"] == 10.0

    # ролл: список id [3] в ответе ИИ нормализован
    roll = common[2]
    assert roll["matches"]["alpha"]["dish_id"] == 3
    assert roll["matches"]["beta"]["dish_id"] == 12
    assert roll["matches"]["alpha"]["scores"]["price_per_gram"] == 1.0
    assert roll["matches"]["beta"]["scores"]["price_per_gram"] == 10.0

    # агрегаты по заведениям
    assert alpha["common"] == {
        "matched": 3, "price": 1.0, "price_per_gram": 4.0,
        "description_quality": round((9 + 7 + 7) / 3, 2), "photo_quality": round((9.2 + 8.0 + 8.5) / 3, 2),
    }
    assert by_key["beta"]["common"]["price"] == 10.0
    assert by_key["beta"]["common"]["price_per_gram"] == 10.0
    assert by_key["gamma"]["common"] == {
        "matched": 1, "price": 4.6, "price_per_gram": 7.3,
        "description_quality": 7.0, "photo_quality": None,
    }
    assert alpha["scores"] == {
        "computed": alpha["computed"]["scores"]["average"], "balance": 7, "description_detail": 8,
        "price": 1.0, "price_per_gram": 4.0,
        "description_quality": round((9 + 7 + 7) / 3, 2), "photo_quality": round((9.2 + 8.0 + 8.5) / 3, 2),
    }
    # гамма без фото: критерий None не участвует в итоге
    assert by_key["gamma"]["scores"]["photo_quality"] is None
    assert by_key["gamma"]["total_score"] == round(
        (by_key["gamma"]["scores"]["computed"] + 2 + 4 + 4.6 + 7.3 + 7.0) / 6, 2
    )

    # расход токенов и события прогресса
    assert rep["ai_usage"]["calls"] == ai.usage.calls >= 7
    kinds = [e.kind for e in events]
    assert kinds[0] == "start"
    assert kinds[-1] == "done"
    assert kinds.count("ai_venue") == 3
    assert "metrics" in kinds and "matching" in kinds and "descriptions" in kinds
    assert all(isinstance(e, Stage2Event) for e in events)
    assert rep["warnings"] == []


def test_run_stage2_ranking_totals_values(tmp_settings):
    prepare_menus(tmp_settings.project_root)
    ai = make_ai(venue_scores=VENUE_SCORES)
    ai.desc_scores = {"0:alpha": 9, "0:beta": 5}
    rep = run_stage2(tmp_settings, ai_client=ai)
    by_key = {v["screen_name"]: v for v in rep["venues"]}
    assert by_key["alpha"]["total_score"] == pytest.approx(6.28, abs=0.01)
    assert by_key["beta"]["total_score"] == pytest.approx(6.46, abs=0.01)
    assert by_key["gamma"]["total_score"] == pytest.approx(4.68, abs=0.01)
    assert [v["rank"] for v in rep["venues"]] == [1, 2, 3]


def test_run_stage2_without_ai_ranks_by_computed_and_skips_ai_calls(tmp_settings):
    prepare_menus(tmp_settings.project_root)
    ai = make_ai()
    rep = run_stage2(tmp_settings, options=Stage2Options(use_ai=False), ai_client=ai)

    assert rep["ai_used"] is False
    assert rep["common_dishes"] == []
    assert ai.calls == []  # ИИ не вызывался
    assert [v["screen_name"] for v in rep["venues"]] == ["alpha", "beta", "gamma"]
    for venue in rep["venues"]:
        assert venue["total_score"] == venue["computed"]["scores"]["average"]
        assert venue["scores"]["balance"] is None
        assert venue["scores"]["price"] is None
        assert venue["scores"]["photo_quality"] is None
        assert venue["ai"] == {}
    assert rep["venues"][0]["scores"]["computed"] == 7.71


def test_run_stage2_without_ai_token_adds_warning(tmp_settings):
    prepare_menus(tmp_settings.project_root)
    rep = run_stage2(tmp_settings)  # токена PlusVibe в настройках нет
    assert rep["ai_used"] is False
    assert any("ИИ-шлюз не настроен" in w for w in rep["warnings"])


def test_run_stage2_clamps_ai_scores(tmp_settings):
    prepare_menus(tmp_settings.project_root)
    ai = make_ai(venue_scores={
        "Кафе Альфа": {"balance_score": 12, "balance_comment": "x", "description_score": "abc", "description_comment": "y"},
        "Кафе Бета": {"balance_score": 0, "description_score": "8"},
        "Кафе Гамма": "не json",
    })
    rep = run_stage2(tmp_settings, ai_client=ai)
    by_key = {v["screen_name"]: v for v in rep["venues"]}
    assert by_key["alpha"]["ai"]["balance"]["score"] == 10  # 12 → 10
    assert by_key["alpha"]["ai"]["description_detail"]["score"] is None  # "abc" → None
    assert by_key["beta"]["ai"]["balance"]["score"] == 1  # 0 → 1
    assert by_key["beta"]["ai"]["description_detail"]["score"] == 8  # строка "8" → 8
    assert by_key["gamma"]["ai"]["balance"]["score"] is None  # невалидный JSON → None + предупреждение
    assert any("Кафе Гамма" in w for w in rep["warnings"])


def test_run_stage2_survives_venue_ai_failure(tmp_settings):
    prepare_menus(tmp_settings.project_root)
    from cafeparser.stage2.ai_client import AIError

    ai = make_ai(venue_scores={**VENUE_SCORES, "Кафе Бета": AIError("timeout")})
    rep = run_stage2(tmp_settings, ai_client=ai)
    by_key = {v["screen_name"]: v for v in rep["venues"]}
    assert by_key["beta"]["ai"]["balance"]["score"] is None
    assert by_key["beta"]["scores"]["balance"] is None
    assert by_key["alpha"]["scores"]["balance"] == 7
    assert any("Кафе Бета" in w for w in rep["warnings"])
    # итог беты считается по оставшимся критериям
    available = [v for v in by_key["beta"]["scores"].values() if v is not None]
    assert by_key["beta"]["total_score"] == round(sum(available) / len(available), 2)


def test_run_stage2_survives_common_matching_failure(tmp_settings):
    prepare_menus(tmp_settings.project_root)
    from cafeparser.stage2.ai_client import AIError

    ai = make_ai(venue_scores=VENUE_SCORES, common_dishes=AIError("gateway down"))
    rep = run_stage2(tmp_settings, ai_client=ai)
    assert rep["common_dishes"] == []
    assert rep["venues_count"] == 3
    assert all(v["common"]["matched"] == 0 for v in rep["venues"])
    assert any("общие блюда" in w for w in rep["warnings"])
    assert any(v["scores"]["balance"] == 7 for v in rep["venues"])


def test_run_stage2_min_coverage_and_max_common(tmp_settings):
    prepare_menus(tmp_settings.project_root)
    rep = run_stage2(tmp_settings, options=Stage2Options(min_coverage=3), ai_client=make_ai(venue_scores=VENUE_SCORES))
    assert [c["name"] for c in rep["common_dishes"]] == ["Шаурма с курицей"]

    rep = run_stage2(tmp_settings, options=Stage2Options(max_common=1), ai_client=make_ai(venue_scores=VENUE_SCORES))
    assert [c["name"] for c in rep["common_dishes"]] == ["Шаурма с курицей"]


def test_run_stage2_custom_weights_change_total(tmp_settings):
    prepare_menus(tmp_settings.project_root)
    ai = make_ai(venue_scores=VENUE_SCORES)
    rep = run_stage2(tmp_settings, options=Stage2Options(weights={"computed": 0.0}), ai_client=ai)
    for venue in rep["venues"]:
        vals = [v for k, v in venue["scores"].items() if k != "computed" and v is not None]
        assert venue["total_score"] == round(sum(vals) / len(vals), 2)

    rep = run_stage2(tmp_settings, options=Stage2Options(weights={"computed": 1.0, "balance": 0.0, "description_detail": 0.0,
                                                                  "price": 0.0, "price_per_gram": 0.0,
                                                                  "description_quality": 0.0, "photo_quality": 0.0}),
                     ai_client=ai)
    for venue in rep["venues"]:
        assert venue["total_score"] == venue["scores"]["computed"]


def test_run_stage2_empty_menus_dir_raises(tmp_settings):
    with pytest.raises(Stage2Error) as exc_info:
        run_stage2(tmp_settings, ai_client=make_ai())
    assert "меню" in str(exc_info.value).lower()


def test_run_stage2_malformed_common_response_ignored_with_warning(tmp_settings):
    prepare_menus(tmp_settings.project_root)
    ai = make_ai(common_dishes=[{"name": "", "matches": {"alpha": 1}}, {"bad": "entry"}], venue_scores=VENUE_SCORES)
    rep = run_stage2(tmp_settings, ai_client=ai)
    assert rep["common_dishes"] == []


# ---------- сохранение и Markdown-отчёт ----------


def test_save_report_writes_json_and_markdown(tmp_settings):
    prepare_menus(tmp_settings.project_root)
    ai = make_ai(venue_scores=VENUE_SCORES)
    ai.desc_scores = {"0:alpha": 9}
    rep = run_stage2(tmp_settings, ai_client=ai)

    paths = report_mod.save_report(rep, tmp_settings.reports_dir, stamp="20260115-120000")

    assert paths["json"].name == "stage2_20260115-120000.json"
    assert paths["latest_json"].name == "stage2_latest.json"
    assert paths["markdown"].name == "stage2_latest.md"
    for p in paths.values():
        assert p.is_file()
    loaded = json.loads(paths["latest_json"].read_text(encoding="utf-8"))
    assert loaded == rep
    assert json.loads(paths["json"].read_text(encoding="utf-8")) == rep

    md = paths["markdown"].read_text(encoding="utf-8")
    assert "#" in md and "Топ заведений" in md
    assert "Кафе Бета" in md and "Кафе Альфа" in md and "Кафе Гамма" in md
    assert "Шаурма с курицей" in md
    assert "Сбалансированность" in md and "Цена за грамм" in md
    assert "Показатели без ИИ" in md
    assert not list(tmp_settings.reports_dir.glob("*.tmp"))


def test_render_markdown_handles_no_ai_report(tmp_settings):
    prepare_menus(tmp_settings.project_root)
    rep = run_stage2(tmp_settings, options=Stage2Options(use_ai=False))
    md = report_mod.render_markdown(rep)
    assert "Кафе Альфа" in md
    assert "без ии" in md.lower()

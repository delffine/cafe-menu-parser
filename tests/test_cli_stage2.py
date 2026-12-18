"""Тесты CLI этапа 2 (run_stage2.py)."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_stage2 as cli  # noqa: E402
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


def test_cli_no_ai_writes_reports_and_prints_ranking(tmp_settings, capsys):
    prepare_menus(tmp_settings)
    code = cli.main(["--no-ai"], settings=tmp_settings)
    out = capsys.readouterr().out
    assert code == 0
    assert "ИТОГОВЫЙ РЕЙТИНГ" in out
    assert "Кафе Альфа" in out and "Кафе Бета" in out
    assert "Место" in out and "Заведение" in out
    assert (tmp_settings.reports_dir / "stage2_latest.json").is_file()
    assert (tmp_settings.reports_dir / "stage2_latest.md").is_file()
    rep = json.loads((tmp_settings.reports_dir / "stage2_latest.json").read_text(encoding="utf-8"))
    assert rep["ai_used"] is False


def test_cli_with_ai_client(tmp_settings, capsys):
    prepare_menus(tmp_settings)
    ai = make_ai()
    code = cli.main([], settings=tmp_settings, ai_client=ai)
    out = capsys.readouterr().out
    assert code == 0
    assert "ИТОГОВЫЙ РЕЙТИНГ" in out
    rep = json.loads((tmp_settings.reports_dir / "stage2_latest.json").read_text(encoding="utf-8"))
    assert rep["ai_used"] is True
    assert rep["common_dishes_count"] == 3
    assert rep["venues"][0]["screen_name"] == "beta"
    assert ai.calls  # ИИ вызывался
    # в stdout напечатаны пути к отчётам
    assert "stage2_latest.md" in out


def test_cli_max_common_and_min_coverage(tmp_settings, capsys):
    prepare_menus(tmp_settings)
    code = cli.main(["--no-ai", "--max-common", "1", "--quiet"], settings=tmp_settings)
    assert code == 0
    code = cli.main(["--min-coverage", "3", "--quiet"], settings=tmp_settings, ai_client=make_ai())
    assert code == 0
    rep = json.loads((tmp_settings.reports_dir / "stage2_latest.json").read_text(encoding="utf-8"))
    assert [c["name"] for c in rep["common_dishes"]] == ["Шаурма с курицей"]


def test_cli_empty_menus_returns_2(tmp_settings, capsys):
    code = cli.main(["--no-ai"], settings=tmp_settings)
    err = capsys.readouterr().err
    assert code == 2
    assert "меню" in err.lower()


def test_cli_invalid_args_return_2(tmp_settings, capsys):
    prepare_menus(tmp_settings)
    assert cli.main(["--max-common", "0"], settings=tmp_settings) == 2
    assert cli.main(["--min-coverage", "1"], settings=tmp_settings) == 2
    assert "Ошибка" in capsys.readouterr().err


def test_cli_reports_ai_warnings(tmp_settings, capsys):
    prepare_menus(tmp_settings)
    from cafeparser.stage2.ai_client import AIError

    ai = FakeAI(venue_scores=VENUE_SCORES, common_dishes=AIError("gateway down"))
    code = cli.main([], settings=tmp_settings, ai_client=ai)
    assert code == 0
    out = capsys.readouterr().out
    assert "Предупреждения" in out
    assert "общие блюда" in out

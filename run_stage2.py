#!/usr/bin/env python3
"""Этап 2: сравнение меню заведений по критериям и топ.

Примеры запуска:
    python run_stage2.py                 # полный анализ с ИИ (PlusVibe) по data/menus → data/reports
    python run_stage2.py --no-ai         # только расчётные показатели без ИИ
    python run_stage2.py --max-common 15 --min-coverage 2
    python run_stage2.py --model glm-5.3-flash:free
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cafeparser.config import Settings, load_settings  # noqa: E402
from cafeparser.logsetup import setup_logging  # noqa: E402
from cafeparser.stage2.comparator import (  # noqa: E402
    CRITERIA,
    Stage2Error,
    Stage2Event,
    Stage2Options,
    run_stage2,
)
from cafeparser.stage2.report import SHORT_LABELS, save_report  # noqa: E402


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Сравнение меню заведений и топ (этап 2)")
    parser.add_argument("--no-ai", action="store_true", help="не использовать ИИ (только расчётные показатели)")
    parser.add_argument("--model", metavar="NAME", default=None, help="модель ИИ-шлюза (по умолчанию PLUSVIBE_MODEL)")
    parser.add_argument("--max-common", type=int, default=20, metavar="N", help="сколько общих блюд искать (по умолчанию 20)")
    parser.add_argument("--min-coverage", type=int, default=2, metavar="K", help="минимум заведений, где есть общее блюдо (по умолчанию 2)")
    parser.add_argument("--menus-dir", metavar="DIR", default=None, help="каталог с JSON меню (по умолчанию data/menus)")
    parser.add_argument("--quiet", action="store_true", help="не печатать ход выполнения")
    return parser


def _f(value, digits: int = 2) -> str:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    return f"{float(value):.{digits}f}"


def format_ranking(report: dict) -> str:
    """Текстовая таблица итогового рейтинга."""
    headers = ["Место", "Заведение", "Итог"] + [SHORT_LABELS.get(k, k) for k in CRITERIA]
    rows = []
    for v in report.get("venues") or []:
        scores = v.get("scores") or {}
        rows.append(
            [str(v.get("rank", "")), str(v.get("name") or v.get("screen_name")), _f(v.get("total_score"))]
            + [_f(scores.get(k)) for k in CRITERIA]
        )
    widths = [max(len(headers[i]), *(len(r[i]) for r in rows)) if rows else len(headers[i]) for i in range(len(headers))]
    lines = ["  ".join(cell.ljust(widths[i]) for i, cell in enumerate(headers)).rstrip()]
    lines.append("  ".join("-" * w for w in widths))
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip())
    return "\n".join(lines)


def make_progress_printer(quiet: bool):
    def printer(event: Stage2Event) -> None:
        if quiet:
            return
        prefix = "  "
        if event.kind == "start":
            print(f"\n▶ {event.message}")
        elif event.kind == "done":
            print(f"  ✔ {event.message}")
        else:
            print(f"{prefix}{event.message}")

    return printer


def main(argv: list[str] | None = None, *, settings: Settings | None = None, ai_client=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:  # noqa: BLE001
            pass
    args = build_arg_parser().parse_args(argv)

    if args.max_common < 1:
        print("Ошибка: --max-common должен быть положительным числом", file=sys.stderr)
        return 2
    if args.min_coverage < 2:
        print("Ошибка: --min-coverage должен быть не меньше 2 (сравнивать блюдо можно минимум в двух заведениях)", file=sys.stderr)
        return 2

    settings = settings or load_settings(ROOT)
    try:
        setup_logging(settings)
    except OSError as exc:
        print(f"Предупреждение: не удалось открыть лог-файл: {exc}", file=sys.stderr)

    options = Stage2Options(
        use_ai=not args.no_ai,
        model=args.model,
        max_common=args.max_common,
        min_coverage=args.min_coverage,
    )
    print("Сравнение меню заведений (этап 2)")
    print(f"  ИИ: {'выкл' if args.no_ai else 'вкл'}, модель: {args.model or settings.plusvibe_model or 'не настроена'}")
    try:
        report = run_stage2(
            settings,
            menus_dir=Path(args.menus_dir) if args.menus_dir else None,
            options=options,
            on_event=make_progress_printer(args.quiet),
            ai_client=ai_client,
        )
    except Stage2Error as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2

    paths = save_report(report, settings.reports_dir)

    print("\nИТОГОВЫЙ РЕЙТИНГ:")
    print(format_ranking(report))
    print(
        f"\nИтоговый балл = средневзвешенное доступных критериев (веса равные); расчёт без ИИ: "
        f"{'да' if report.get('ai_used') else 'нет'}. Общих блюд: {report.get('common_dishes_count', 0)}."
    )
    usage = report.get("ai_usage")
    if usage:
        print(f"ИИ-шлюз: вызовов {usage.get('calls', 0)}, токенов {usage.get('prompt_tokens', 0)}+{usage.get('completion_tokens', 0)}.")
    warnings = report.get("warnings") or []
    if warnings:
        print("\nПредупреждения:")
        for warning in warnings:
            print(f"  - {warning}")
    print("\nОтчёты:")
    print(f"  JSON:     {paths['latest_json']}")
    print(f"  Копия:    {paths['json']}")
    print(f"  Markdown: {paths['markdown']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Отчёт этапа 2: сохранение JSON и человекочитаемый Markdown."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from ..storage import write_json_atomic

CRITERIA_DESCRIPTIONS = [
    ("computed", "Расчётные показатели (без ИИ)", "среднее восьми показателей: число блюд, число разделов, доля блюд с описанием, средняя длина описания, доля блюд с фото, разрешение фото, доля блюд с граммовкой, доля описаний с составом/калориями."),
    ("balance", "Сбалансированность ассортимента (ИИ, 1–10)", "1 — узкая специализация (меню сосредоточено на одной группе блюд), 5 — средний ассортимент, 10 — большое разнообразие групп блюд."),
    ("description_detail", "Подробность описаний блюд (ИИ, 1–10)", "состав, граммовки, калории/БЖУ, понятность описаний."),
    ("price", "Цена общих блюд (1–10)", "сравнение цен на одинаковые блюда: самое дешёвое заведение получает 10, самое дорогое — 1."),
    ("price_per_gram", "Цена за грамм (1–10)", "то же для цены за грамм (вес берётся из поля товара, названия или описания)."),
    ("description_quality", "Качество описания общих блюд (ИИ, 1–10)", "подробность описания конкретного блюда."),
    ("photo_quality", "Качество фото общих блюд (1–10)", "по разрешению фотографии: меньшая сторона 150 px → 1, 1440 px и выше → 10."),
]

SHORT_LABELS = {
    "computed": "Расчёт",
    "balance": "Сбаланс.",
    "description_detail": "Описан.",
    "price": "Цена",
    "price_per_gram": "Цена/г",
    "description_quality": "Кач. описания",
    "photo_quality": "Кач. фото",
}


def _f(value: Any, digits: int = 2) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    return f"{float(value):.{digits}f}"


def _pct(value: Any) -> str:
    if not isinstance(value, (int, float)):
        return "—"
    return f"{float(value) * 100:.0f}%"


def render_markdown(report: dict[str, Any]) -> str:
    """Markdown-отчёт: топ, критерии, показатели без ИИ, оценки ИИ, общие блюда."""
    venues = report.get("venues") or []
    common = report.get("common_dishes") or []
    names = {v.get("screen_name"): str(v.get("name") or v.get("screen_name")) for v in venues}
    lines: list[str] = []
    add = lines.append

    add("# Сравнение меню заведений (этап 2)")
    add("")
    add(f"- Сформировано: {report.get('generated_at', '—')}")
    add(f"- Модель ИИ: {report.get('model') or 'не использовалась'}")
    add(f"- Заведений: {report.get('venues_count', len(venues))}; общих блюд: {report.get('common_dishes_count', len(common))}")
    if not report.get("ai_used"):
        add("- Режим: без ИИ (только расчётные показатели)")
    add("")

    add("## Топ заведений")
    add("")
    header = ["Место", "Заведение", "Итог"] + [SHORT_LABELS.get(k, k) for k in SHORT_LABELS]
    add("| " + " | ".join(header) + " |")
    add("|---:|---|---:|" + "---:|" * len(SHORT_LABELS))
    for v in venues:
        scores = v.get("scores") or {}
        cells = [str(v.get("rank", "")), str(v.get("name") or v.get("screen_name")), _f(v.get("total_score"))]
        cells += [_f(scores.get(k)) for k in SHORT_LABELS]
        add("| " + " | ".join(cells) + " |")
    add("")

    add("## Критерии оценки")
    add("")
    for key, title, description in CRITERIA_DESCRIPTIONS:
        add(f"- **{title}** — {description}")
    weights = (report.get("criteria") or {}).get("weights") or {}
    if weights:
        add("- Итоговый балл — средневзвешенное доступных критериев; веса: "
            + ", ".join(f"{SHORT_LABELS.get(k, k)} = {w:g}" for k, w in weights.items()) + ".")
    add("")

    add("## Показатели без ИИ")
    add("")
    add("| Показатель | " + " | ".join(str(v.get("name") or v.get("screen_name")) for v in venues) + " |")
    add("|---|" + "---:|" * len(venues))
    metrics_rows: list[tuple[str, Any]] = [
        ("Всего блюд", lambda m: str(m.get("dishes_total", 0))),
        ("В продаже", lambda m: str(m.get("dishes_available", 0))),
        ("Разделов меню (подборок)", lambda m: str(m.get("sections_count", 0))),
        ("Категорий ВК", lambda m: str(m.get("categories_count", 0))),
        ("Блюд с описанием", lambda m: f"{m.get('dishes_with_description', 0)} ({_pct(m.get('description_share'))})"),
        ("Средняя длина описания, символов", lambda m: _f(m.get("avg_description_length"), 1)),
        ("Блюд с составом/калориями в описании", lambda m: f"{m.get('dishes_with_composition', 0)} ({_pct(m.get('composition_share'))})"),
        ("Блюд с граммовкой", lambda m: f"{m.get('dishes_with_weight', 0)} ({_pct(m.get('weight_share'))})"),
        ("Блюд с фото", lambda m: f"{m.get('dishes_with_photo', 0)} ({_pct(m.get('photo_share'))})"),
        ("Среднее разрешение фото (мин. сторона), px", lambda m: _f(m.get("avg_photo_min_side"), 1)),
        ("Средняя цена блюда, ₽", lambda m: _f(m.get("price_avg"))),
        ("Мин. / макс. цена, ₽", lambda m: f"{_f(m.get('price_min'))} / {_f(m.get('price_max'))}"),
        ("Средняя цена за грамм, ₽/г", lambda m: _f(m.get("avg_price_per_gram"), 3)),
        ("Блюд в разделе (в среднем)", lambda m: _f(m.get("avg_dishes_per_section"), 1)),
        ("Средний расчётный балл (0–10)", lambda m: _f(((m.get("scores") or {}).get("average"))) ),
    ]
    for label, getter in metrics_rows:
        cells = [getter((v.get("computed") or {}).get("metrics") or {}) for v in venues]
        add(f"| {label} | " + " | ".join(cells) + " |")
    add("")

    add("## Оценки ИИ по заведениям")
    add("")
    for v in venues:
        ai = v.get("ai") or {}
        add(f"### {v.get('name') or v.get('screen_name')} — {v.get('rank')} место, итог {_f(v.get('total_score'))}")
        if ai:
            balance = ai.get("balance") or {}
            detail = ai.get("description_detail") or {}
            add(f"- Сбалансированность: {balance.get('score') if balance.get('score') is not None else '—'}/10"
                + (f" — {balance.get('comment')}" if balance.get("comment") else ""))
            add(f"- Подробность описаний: {detail.get('score') if detail.get('score') is not None else '—'}/10"
                + (f" — {detail.get('comment')}" if detail.get("comment") else ""))
        else:
            add("- ИИ не оценивал заведение" + (" (режим без ИИ)" if not report.get("ai_used") else ""))
        add("")

    add(f"## Общие блюда ({len(common)})")
    add("")
    if not common:
        add("Общие блюда не определены.")
        add("")
    for index, concept in enumerate(common, start=1):
        add(f"### {index}. {concept.get('name')} — есть в {concept.get('coverage')} из {len(venues)} заведений")
        add("")
        add("| Заведение | Блюдо | Цена | Вес, г | ₽/г | Цена (балл) | ₽/г (балл) | Описание (балл) | Фото (балл) |")
        add("|---|---|---:|---:|---:|---:|---:|---:|---:|")
        for key, match in (concept.get("matches") or {}).items():
            scores = match.get("scores") or {}
            weight = match.get("weight_grams")
            ppg = match.get("price_per_gram")
            photo_size = match.get("photo_size")
            photo_cell = _f(scores.get("photo_quality"), 1)
            if photo_size:
                photo_cell += f" ({photo_size[0]}×{photo_size[1]})"
            add(
                "| " + " | ".join([
                    names.get(key, key),
                    str(match.get("title") or ""),
                    str(match.get("price_text") or _f(match.get("price"))),
                    str(weight) if weight else "—",
                    _f(ppg, 2) if ppg is not None else "—",
                    _f(scores.get("price"), 1),
                    _f(scores.get("price_per_gram"), 1),
                    _f(scores.get("description_quality"), 1),
                    photo_cell,
                ]) + " |"
            )
        add("")

    warnings = report.get("warnings") or []
    if warnings:
        add("## Предупреждения")
        add("")
        for w in warnings:
            add(f"- {w}")
        add("")

    return "\n".join(lines).rstrip() + "\n"


def save_report(report: dict[str, Any], reports_dir: Path, stamp: str | None = None) -> dict[str, Path]:
    """Сохраняет отчёт: stage2_<штамп>.json (копия), stage2_latest.json, stage2_latest.md."""
    reports_dir = Path(reports_dir)
    reports_dir.mkdir(parents=True, exist_ok=True)
    if not stamp:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    json_path = write_json_atomic(reports_dir / f"stage2_{stamp}.json", report)
    latest_json = write_json_atomic(reports_dir / "stage2_latest.json", report)
    latest_md = reports_dir / "stage2_latest.md"
    latest_md.write_text(render_markdown(report), encoding="utf-8")
    return {"json": json_path, "latest_json": latest_json, "markdown": latest_md}

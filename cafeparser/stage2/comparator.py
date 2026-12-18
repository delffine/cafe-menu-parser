"""Оркестратор этапа 2: показатели без ИИ + оценки ИИ + сравнение общих блюд → отчёт и топ."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ..config import Settings
from ..storage import load_menus
from .ai_client import AIClient, AIError, parse_json_response
from .common import (
    ai_match_common_dishes,
    clamp_score,
    relative_scores,
    score_descriptions,
    venue_key_of,
    venue_name_of,
)
from .metrics import (
    best_dish_photo,
    compute_metrics,
    computed_scores,
    extract_weight_grams,
    photo_quality_score,
)
from .prompts import venue_eval_messages

CRITERIA = (
    "computed",
    "balance",
    "description_detail",
    "price",
    "price_per_gram",
    "description_quality",
    "photo_quality",
)
DEFAULT_WEIGHTS: dict[str, float] = {key: 1.0 for key in CRITERIA}
COMMON_CRITERIA = ("price", "price_per_gram", "description_quality", "photo_quality")


class Stage2Error(Exception):
    """Этап 2 невозможно выполнить (нет меню и т. п.)."""


@dataclass
class Stage2Event:
    """Событие хода сравнения (для CLI и GUI)."""

    kind: str  # start | metrics | ai_venue | matching | descriptions | done
    message: str
    current: int = 0
    total: int = 0


Stage2Callback = Callable[[Stage2Event], None]


def emit_stage2(on_event: Stage2Callback | None, kind: str, message: str, current: int = 0, total: int = 0) -> None:
    if on_event is not None:
        on_event(Stage2Event(kind=kind, message=message, current=current, total=total))


@dataclass
class Stage2Options:
    use_ai: bool = True
    model: str | None = None
    max_common: int = 20
    min_coverage: int = 2
    batch_size: int = 8
    weights: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))


def build_venue_block(menu: dict[str, Any], metrics: dict[str, Any], *, max_descriptions: int = 25) -> str:
    """Текст с описанием меню заведения для промпта оценки ИИ."""
    venue = menu.get("venue") or {}
    dishes = [d for d in (menu.get("dishes") or []) if isinstance(d, dict)]
    lines = [
        f"Заведение: «{venue.get('name') or venue_key_of(menu)}»",
        f"Блюд: {metrics.get('dishes_total', len(dishes))}; разделов (подборок): {metrics.get('sections_count', 0)}; "
        f"категорий ВК: {metrics.get('categories_count', 0)}",
    ]
    sections = metrics.get("sections") or []
    if sections:
        lines.append("Разделы: " + ", ".join(str(s) for s in sections))

    by_section: dict[str, list[str]] = {}
    for dish in dishes:
        albums = [str(a).strip() for a in (dish.get("albums") or []) if str(a).strip()] or ["Без подборки"]
        for album in albums:
            by_section.setdefault(album, []).append(str(dish.get("title") or ""))
    if by_section:
        lines.append("Состав разделов:")
        for album, titles in by_section.items():
            lines.append(f"- {album} ({len(titles)}): " + "; ".join(titles[:80]))

    described = [d for d in dishes if str(d.get("description") or "").strip()]
    if described:
        step = max(1, len(described) // max_descriptions)
        sample = described[::step][:max_descriptions]
        lines.append(f"Примеры описаний ({len(sample)} из {len(described)}):")
        for dish in sample:
            text = " ".join(str(dish.get("description") or "").split())[:300]
            lines.append(f"- «{dish.get('title')}»: «{text}»")
    return "\n".join(lines)


def _evaluate_venue_ai(ai: Any, block: str, model: str | None) -> dict[str, dict[str, Any]]:
    """Оценка заведения ИИ: сбалансированность и подробность описаний. Может выбросить AIError/ValueError."""
    content = ai.chat(venue_eval_messages(block), model=model, json_mode=True, max_tokens=4000)
    data = parse_json_response(content)
    if not isinstance(data, dict):
        raise ValueError("ответ модели — не JSON-объект")
    return {
        "balance": {
            "score": clamp_score(data.get("balance_score")),
            "comment": str(data.get("balance_comment") or "").strip(),
        },
        "description_detail": {
            "score": clamp_score(data.get("description_score")),
            "comment": str(data.get("description_comment") or "").strip(),
        },
    }


def _weighted_total(scores: dict[str, float | None], weights: dict[str, float]) -> float | None:
    numerator = 0.0
    denominator = 0.0
    for crit, value in scores.items():
        weight = float(weights.get(crit, 0.0))
        if value is None or weight <= 0:
            continue
        numerator += weight * float(value)
        denominator += weight
    if denominator == 0:
        return None
    return round(numerator / denominator, 2)


def run_stage2(
    settings: Settings,
    *,
    menus_dir: Path | None = None,
    options: Stage2Options | None = None,
    on_event: Stage2Callback | None = None,
    ai_client: Any | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Выполняет сравнение меню и возвращает отчёт (dict), готовый к сохранению в JSON."""
    options = options or Stage2Options()
    menus_dir = Path(menus_dir) if menus_dir is not None else settings.menus_dir
    warnings: list[str] = []

    emit_stage2(on_event, "start", f"Загрузка меню из {menus_dir}…")
    menus, load_warnings = load_menus(menus_dir)
    warnings.extend(load_warnings)
    if not menus:
        raise Stage2Error(f"не найдено ни одного меню в {menus_dir} — сначала выполните парсинг (run_stage1.py)")

    keys = [venue_key_of(m) for m in menus]
    menus_by_key = {venue_key_of(m): m for m in menus}
    names = {venue_key_of(m): venue_name_of(m) for m in menus}
    total = len(menus)

    # 1. Показатели без ИИ
    emit_stage2(on_event, "metrics", f"Расчёт показателей без ИИ: {total} заведений", 0, total)
    metrics: dict[str, dict[str, Any]] = {}
    for key, menu in zip(keys, menus):
        metrics[key] = compute_metrics(menu)
    all_metrics = [metrics[key] for key in keys]
    for key in keys:
        metrics[key]["scores"] = computed_scores(metrics[key], all_metrics)

    # 2. Выбор ИИ-клиента
    ai: Any | None = None
    if options.use_ai:
        if ai_client is not None:
            ai = ai_client
        elif settings.plusvibe_token and settings.plusvibe_base_url and settings.plusvibe_model:
            ai = AIClient.from_settings(settings)
        else:
            warnings.append(
                "ИИ-шлюз не настроен (PLUSVIBE_BASE_URL / PLUSVIBE_TOKEN / PLUSVIBE_MODEL) — выполнен только расчёт без ИИ"
            )

    # 3. Оценки ИИ по заведениям
    ai_eval: dict[str, dict[str, Any]] = {}
    common_dishes: list[dict[str, Any]] = []
    if ai is not None:
        for index, key in enumerate(keys, start=1):
            name = names[key]
            emit_stage2(on_event, "ai_venue", f"ИИ: оценка меню «{name}» ({index} из {total})", index, total)
            try:
                block = build_venue_block(menus_by_key[key], metrics[key])
                ai_eval[key] = _evaluate_venue_ai(ai, block, options.model)
            except (AIError, ValueError, TypeError, AttributeError) as exc:
                warnings.append(f"ИИ: не удалось оценить «{name}»: {exc}")
                ai_eval[key] = {
                    "balance": {"score": None, "comment": ""},
                    "description_detail": {"score": None, "comment": ""},
                }

        # 4. Общие блюда: поиск ИИ + валидация
        emit_stage2(on_event, "matching", "ИИ: поиск общих блюд…")
        concepts: list[dict[str, Any]] = []
        try:
            concepts = ai_match_common_dishes(ai, menus, max_common=options.max_common, model=options.model)
        except (AIError, ValueError, TypeError) as exc:
            warnings.append(f"ИИ: не удалось сопоставить общие блюда: {exc}")
        if not concepts:
            warnings.append("ИИ: общие блюда не определены (ответ пуст или некорректен)")
        concepts = [c for c in concepts if c["coverage"] >= max(2, int(options.min_coverage))]
        concepts.sort(key=lambda c: (-c["coverage"], c["name"].lower()))
        concepts = concepts[: max(1, int(options.max_common))]

        # 5. Качество описаний общих блюд (ИИ, батчами)
        items: list[dict[str, Any]] = []
        for ci, concept in enumerate(concepts):
            for key, dish_id in concept["matches"].items():
                dish = next(
                    (d for d in (menus_by_key[key].get("dishes") or []) if isinstance(d, dict) and d.get("id") == dish_id),
                    None,
                )
                items.append(
                    {
                        "key": f"{ci}:{key}",
                        "dish": str((dish or {}).get("title") or concept["name"]),
                        "venue": names[key],
                        "description": str((dish or {}).get("description") or ""),
                    }
                )
        desc_scores: dict[str, dict[str, Any]] = {}
        if items:
            emit_stage2(on_event, "descriptions", f"ИИ: оценка описаний общих блюд ({len(items)} позиций)…", 0, len(items))
            desc_scores, desc_warnings = score_descriptions(
                ai,
                items,
                batch_size=options.batch_size,
                model=options.model,
                on_progress=lambda done, tot: emit_stage2(
                    on_event, "descriptions", f"ИИ: оценка описаний — {done} из {tot}", done, tot
                ),
            )
            warnings.extend(desc_warnings)

        # 6. Сборка общих блюд: веса, цена за грамм, качество фото, относительные баллы
        for ci, concept in enumerate(concepts):
            matches: dict[str, dict[str, Any]] = {}
            prices: dict[str, float] = {}
            per_gram: dict[str, float] = {}
            for key, dish_id in concept["matches"].items():
                dish = next(
                    (d for d in (menus_by_key[key].get("dishes") or []) if isinstance(d, dict) and d.get("id") == dish_id),
                    None,
                )
                if dish is None:
                    continue
                price = dish.get("price") if isinstance(dish.get("price"), (int, float)) else None
                grams, weight_source = extract_weight_grams(dish)
                ppg = round(float(price) / grams, 3) if (price is not None and grams) else None
                photo = best_dish_photo(dish)
                photo_size = [photo.get("width"), photo.get("height")] if photo else None
                photo_score = photo_quality_score(*photo_size) if photo_size else None
                dq = desc_scores.get(f"{ci}:{key}") or {"score": None, "comment": ""}
                matches[key] = {
                    "dish_id": dish_id,
                    "title": str(dish.get("title") or ""),
                    "price": float(price) if price is not None else None,
                    "price_text": dish.get("price_text"),
                    "weight_grams": grams,
                    "weight_source": weight_source,
                    "price_per_gram": ppg,
                    "description": str(dish.get("description") or ""),
                    "description_quality": {"score": dq.get("score"), "comment": dq.get("comment") or ""},
                    "photo_size": photo_size,
                    "photo_quality": photo_score,
                    "scores": {},
                }
                if price is not None:
                    prices[key] = float(price)
                if ppg is not None:
                    per_gram[key] = ppg

            price_scores = relative_scores(prices) if len(prices) >= 2 else {}
            ppg_scores = relative_scores(per_gram) if len(per_gram) >= 2 else {}
            for key, match in matches.items():
                match["scores"] = {
                    "price": price_scores.get(key),
                    "price_per_gram": ppg_scores.get(key),
                    "description_quality": match["description_quality"]["score"],
                    "photo_quality": match["photo_quality"],
                }
            common_dishes.append({"name": concept["name"], "coverage": len(matches), "matches": matches})

    # 7. Агрегаты по заведениям и итоговый балл
    # Не указанные в options.weights критерии получают вес по умолчанию (1.0); 0 — критерий исключён.
    weights = {key: float(options.weights.get(key, DEFAULT_WEIGHTS[key])) for key in CRITERIA}
    common_agg: dict[str, dict[str, Any]] = {}
    for key in keys:
        values: dict[str, list[float]] = {crit: [] for crit in COMMON_CRITERIA}
        matched = 0
        for concept in common_dishes:
            match = concept["matches"].get(key)
            if not match:
                continue
            matched += 1
            for crit in COMMON_CRITERIA:
                value = (match.get("scores") or {}).get(crit)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    values[crit].append(float(value))
        common_agg[key] = {"matched": matched}
        for crit in COMMON_CRITERIA:
            common_agg[key][crit] = round(sum(values[crit]) / len(values[crit]), 2) if values[crit] else None

    venue_entries: list[dict[str, Any]] = []
    for key in keys:
        ai_info = ai_eval.get(key) or {}
        scores: dict[str, float | None] = {
            "computed": metrics[key]["scores"]["average"],
            "balance": (ai_info.get("balance") or {}).get("score"),
            "description_detail": (ai_info.get("description_detail") or {}).get("score"),
            "price": common_agg[key]["price"],
            "price_per_gram": common_agg[key]["price_per_gram"],
            "description_quality": common_agg[key]["description_quality"],
            "photo_quality": common_agg[key]["photo_quality"],
        }
        venue_entries.append(
            {
                "screen_name": key,
                "name": names[key],
                "url": (menus_by_key[key].get("venue") or {}).get("url"),
                "file": menus_by_key[key].get("_file"),
                "total_score": _weighted_total(scores, weights),
                "scores": scores,
                "computed": {"metrics": metrics[key], "scores": metrics[key]["scores"]},
                "ai": ai_info,
                "common": common_agg[key],
            }
        )

    venue_entries.sort(
        key=lambda v: (v["total_score"] is None, -(v["total_score"] or 0.0), v["name"].lower(), v["screen_name"])
    )
    for rank, entry in enumerate(venue_entries, start=1):
        entry["rank"] = rank

    generated_at = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    report = {
        "schema_version": 1,
        "generated_at": generated_at,
        "model": (options.model or getattr(ai, "model", None)) if ai is not None else None,
        "ai_used": ai is not None,
        "venues_count": len(menus),
        "common_dishes_count": len(common_dishes),
        "criteria": {"keys": list(CRITERIA), "weights": weights},
        "ai_usage": ai.usage.to_dict() if ai is not None and hasattr(ai, "usage") else None,
        "warnings": warnings,
        "venues": venue_entries,
        "common_dishes": common_dishes,
    }
    emit_stage2(on_event, "done", f"Сравнение завершено: заведений {len(menus)}, общих блюд {len(common_dishes)}")
    return report

"""Общие блюда этапа 2: сопоставление через ИИ, относительные оценки цен, оценка описаний."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from .ai_client import AIError, parse_json_response
from .prompts import common_dishes_messages, description_scores_messages


def venue_key_of(menu: dict[str, Any]) -> str:
    """Ключ заведения для сопоставлений: screen_name или имя файла без расширения."""
    venue = menu.get("venue") or {}
    screen_name = str(venue.get("screen_name") or "").strip()
    if screen_name:
        return screen_name
    return Path(str(menu.get("_file") or "venue")).stem


def venue_name_of(menu: dict[str, Any]) -> str:
    venue = menu.get("venue") or {}
    return str(venue.get("name") or venue_key_of(menu))


def clamp_score(value: Any) -> int | None:
    """Приводит оценку ИИ к целому 1–10; нечисловое значение → None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = int(round(float(value)))
    elif isinstance(value, str):
        try:
            number = int(round(float(value.strip().replace(",", "."))))
        except ValueError:
            return None
    else:
        return None
    return max(1, min(10, number))


def relative_scores(values: dict[str, float], *, lower_is_better: bool = True) -> dict[str, float]:
    """Относительные баллы 1–10 внутри одного блюда: лучшее значение → 10, худшее → 1.

    Промежуточные значения — линейно; при равных значениях все получают 10.
    """
    if not values:
        return {}
    lo, hi = min(values.values()), max(values.values())
    if hi == lo:
        return {key: 10.0 for key in values}
    result: dict[str, float] = {}
    for key, value in values.items():
        if lower_is_better:
            score = 10 - 9 * (value - lo) / (hi - lo)
        else:
            score = 1 + 9 * (value - lo) / (hi - lo)
        result[key] = round(score, 1)
    return result


def _price_text(dish: dict[str, Any]) -> str:
    text = dish.get("price_text")
    if text:
        return str(text)
    price = dish.get("price")
    if isinstance(price, (int, float)):
        return f"{price:g} ₽"
    return "—"


def build_common_block(menus: list[dict[str, Any]]) -> str:
    """Компактный список блюд всех заведений для промпта: «id|название|цена»."""
    lines: list[str] = []
    for menu in menus:
        dishes = [d for d in (menu.get("dishes") or []) if isinstance(d, dict)]
        lines.append(f"[{venue_key_of(menu)}] «{venue_name_of(menu)}» — блюд: {len(dishes)}")
        for d in dishes:
            title = str(d.get("title") or "").replace("|", "/").replace("\n", " ").strip()
            lines.append(f"{d.get('id')}|{title}|{_price_text(d)}")
        lines.append("")
    return "\n".join(lines).strip()


def parse_common_matches(
    data: Any, menus_by_key: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Проверяет ответ ИИ: оставляет только существующие id, нормализует одиночные id и списки."""
    entries = data.get("common_dishes") if isinstance(data, dict) else data
    concepts: list[dict[str, Any]] = []
    seen: set[str] = set()
    if not isinstance(entries, list):
        return concepts
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        raw_matches = entry.get("matches")
        if not name or not isinstance(raw_matches, dict):
            continue
        key_norm = name.lower()
        if key_norm in seen:
            continue
        matches: dict[str, int] = {}
        for venue_key, raw_ids in raw_matches.items():
            menu = menus_by_key.get(venue_key)
            if menu is None:
                continue
            dish_ids = {
                int(d["id"]) for d in (menu.get("dishes") or [])
                if isinstance(d, dict) and d.get("id") is not None
            }
            candidates = raw_ids if isinstance(raw_ids, list) else [raw_ids]
            for candidate in candidates:
                try:
                    dish_id = int(candidate)
                except (TypeError, ValueError):
                    continue
                if dish_id in dish_ids:
                    matches[venue_key] = dish_id
                    break
        if matches:
            seen.add(key_norm)
            concepts.append({"name": name, "matches": matches, "coverage": len(matches)})
    return concepts


def ai_match_common_dishes(
    ai: Any,
    menus: list[dict[str, Any]],
    *,
    max_common: int = 20,
    model: str | None = None,
) -> list[dict[str, Any]]:
    """Просит ИИ выделить общие блюда и проверяет результат.

    Может выбросить AIError (шлюз) или ValueError (ответ не JSON) — обрабатывает вызывающий код.
    """
    menus_by_key = {venue_key_of(m): m for m in menus}
    messages = common_dishes_messages(build_common_block(menus), max_common)
    content = ai.chat(messages, model=model, json_mode=True, max_tokens=8000)
    data = parse_json_response(content)
    return parse_common_matches(data, menus_by_key)


def score_descriptions(
    ai: Any,
    items: list[dict[str, Any]],
    *,
    batch_size: int = 8,
    model: str | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Оценивает качество описаний позиций батчами. Возвращает (оценки по ключам, предупреждения)."""
    scores: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    batch_size = max(1, int(batch_size))
    total = len(items)
    done = 0
    for start in range(0, total, batch_size):
        batch = items[start:start + batch_size]
        block_lines = []
        for it in batch:
            description = str(it.get("description") or "").strip().replace("\n", " ")[:600] or "нет описания"
            block_lines.append(
                f"[{it['key']}] Блюдо: «{it.get('dish') or ''}» (заведение: {it.get('venue') or ''}). "
                f"Описание: «{description}»"
            )
        try:
            content = ai.chat(
                description_scores_messages("\n".join(block_lines)), model=model, json_mode=True, max_tokens=6000
            )
            data = parse_json_response(content)
            entries = data.get("scores") if isinstance(data, dict) else data
            if not isinstance(entries, list):
                raise ValueError("в ответе нет списка scores")
            by_key = {str(e.get("key")): e for e in entries if isinstance(e, dict)}
            for it in batch:
                entry = by_key.get(str(it["key"]))
                if not entry:
                    continue
                score = clamp_score(entry.get("score"))
                if score is None:
                    continue
                scores[str(it["key"])] = {"score": score, "comment": str(entry.get("comment") or "").strip()}
        except (AIError, ValueError) as exc:
            warnings.append(
                f"ИИ: не удалось оценить описания (позиции {start + 1}–{start + len(batch)}): {exc}"
            )
        done += len(batch)
        if on_progress is not None:
            on_progress(done, total)
    return scores, warnings

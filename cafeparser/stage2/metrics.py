"""Расчётные показатели этапа 2 (без ИИ): граммовки, качество фото, метрики меню и баллы."""
from __future__ import annotations

import re
import statistics
from typing import Any

# --- извлечение веса (граммовки) -------------------------------------------------

_N = r"(\d{1,4}(?:[.,]\d+)?)"
_RANGE_SEP = r"\s*[-–—]\s*"
_G = r"(?:г|гр|г\.|грамм(?:ов|а|ы)?)\b"
_KG = r"(\d+(?:[.,]\d+)?)\s*кг\b"

_TITLE_GR = re.compile(_N + r"(?:" + _RANGE_SEP + r"(\d{1,4}))?\s*" + _G, re.I)
_TITLE_KG = re.compile(_KG, re.I)
_DESC_WEIGHT_GR = re.compile(r"(?:вес|weight)[^\d]{0,20}?" + _N + r"(?:" + _RANGE_SEP + r"(\d{1,4}))?\s*" + _G, re.I)
_DESC_WEIGHT_KG = re.compile(r"(?:вес|weight)[^\d]{0,20}?" + _KG, re.I)
_DESC_GR = re.compile(_N + r"(?:" + _RANGE_SEP + r"(\d{1,4}))?\s*" + _G, re.I)
_DESC_KG = re.compile(_KG, re.I)
_SIZE_IN_TITLE = re.compile(r"(\d{2})\s*см\b", re.I)
_DESC_SIZE_WEIGHT = re.compile(
    r"(\d{2})\s*см\s*[-–—]?\s*(?:более\s+|от\s+)?(\d{1,4}(?:[.,]\d+)?)"
    r"(?:" + _RANGE_SEP + r"(\d{1,4}(?:[.,]\d+)?))?\s*(кг|г|гр|грамм\w*)?",
    re.I,
)

MIN_GRAMS = 10
MAX_GRAMS = 15000


def _num(raw: str) -> float:
    return float(str(raw).replace(",", "."))


def _range_avg(first: str, second: str | None) -> float:
    a = _num(first)
    if second:
        return (a + _num(second)) / 2
    return a


def _valid(grams: float | None) -> int | None:
    if grams is None:
        return None
    if MIN_GRAMS <= grams <= MAX_GRAMS:
        return int(round(grams))
    return None


def _weight_from_size(description: str, title: str) -> int | None:
    """Вес по размеру из названия: «Пицца 30см» + «ВЕС: 25СМ - 350-400Г, 30СМ - 600-650Г» → 625."""
    size_match = _SIZE_IN_TITLE.search(title or "")
    if not size_match or not description:
        return None
    size = size_match.group(1)
    for m in _DESC_SIZE_WEIGHT.finditer(description):
        if m.group(1) != size:
            continue
        value = _range_avg(m.group(2), m.group(3))
        unit = (m.group(4) or "г").lower()
        if unit.startswith("кг"):
            value *= 1000
        grams = _valid(value)
        if grams is not None:
            return grams
    return None


def extract_weight_grams(dish: dict[str, Any]) -> tuple[int | None, str | None]:
    """Вес блюда в граммах и источник: title | description_size | description_weight | vk_field | description | description_kg."""
    title = str(dish.get("title") or "")
    description = str(dish.get("description") or "")

    m = _TITLE_GR.search(title)
    if m:
        grams = _valid(_range_avg(m.group(1), m.group(2)))
        if grams is not None:
            return grams, "title"
    m = _TITLE_KG.search(title)
    if m:
        grams = _valid(_num(m.group(1)) * 1000)
        if grams is not None:
            return grams, "title"

    grams = _weight_from_size(description, title)
    if grams is not None:
        return grams, "description_size"

    m = _DESC_WEIGHT_GR.search(description)
    if m:
        grams = _valid(_range_avg(m.group(1), m.group(2)))
        if grams is not None:
            return grams, "description_weight"
    m = _DESC_WEIGHT_KG.search(description)
    if m:
        grams = _valid(_num(m.group(1)) * 1000)
        if grams is not None:
            return grams, "description_weight"

    field = dish.get("weight")
    if isinstance(field, (int, float)) and not isinstance(field, bool):
        grams = _valid(float(field))
        if grams is not None:
            return grams, "vk_field"

    m = _DESC_GR.search(description)
    if m:
        grams = _valid(_range_avg(m.group(1), m.group(2)))
        if grams is not None:
            return grams, "description"
    m = _DESC_KG.search(description)
    if m:
        grams = _valid(_num(m.group(1)) * 1000)
        if grams is not None:
            return grams, "description_kg"

    return None, None


# --- качество фото по разрешению -------------------------------------------------

# (меньшая сторона, px) → балл 1–10; между точками — линейная интерполяция.
_PHOTO_POINTS: list[tuple[int, float]] = [
    (150, 1.0), (300, 3.0), (480, 5.0), (720, 7.0), (1000, 8.5), (1440, 10.0),
]


def photo_quality_score(width: Any, height: Any) -> float | None:
    """Оценка качества фото 1–10 по меньшей стороне изображения (150 px → 1, 1440+ px → 10)."""
    try:
        w, h = int(width), int(height)
    except (TypeError, ValueError):
        return None
    if w <= 0 or h <= 0:
        return None
    side = min(w, h)
    if side <= _PHOTO_POINTS[0][0]:
        return _PHOTO_POINTS[0][1]
    if side >= _PHOTO_POINTS[-1][0]:
        return 10.0
    for (x0, y0), (x1, y1) in zip(_PHOTO_POINTS, _PHOTO_POINTS[1:]):
        if x0 <= side <= x1:
            return round(y0 + (y1 - y0) * (side - x0) / (x1 - x0), 1)
    return 10.0


def best_dish_photo(dish: dict[str, Any]) -> dict[str, Any] | None:
    """Самое крупное фото блюда (по площади) из списка photos."""
    best = None
    best_area = -1
    for photo in dish.get("photos") or []:
        if not isinstance(photo, dict):
            continue
        area = (photo.get("width") or 0) * (photo.get("height") or 0)
        if best is None or area > best_area:
            best, best_area = photo, area
    return best


# --- показатели меню без ИИ ------------------------------------------------------

_COMPOSITION_RE = re.compile(r"состав|ингредиент|ккал|калор|белк|жир|углевод|бжу", re.I)


def compute_metrics(menu: dict[str, Any]) -> dict[str, Any]:
    """Считает показатели меню заведения, не требующие ИИ."""
    dishes = [d for d in (menu.get("dishes") or []) if isinstance(d, dict)]
    total = len(dishes)

    def share(n: int) -> float:
        return round(n / total, 3) if total else 0.0

    available = sum(1 for d in dishes if str(d.get("availability") or "available") == "available")
    sections = sorted({str(a).strip() for d in dishes for a in (d.get("albums") or []) if str(a).strip()})
    categories = sorted({str(d.get("category")).strip() for d in dishes if str(d.get("category") or "").strip()})

    with_desc = [d for d in dishes if str(d.get("description") or "").strip()]
    desc_lengths = [len(str(d.get("description") or "").strip()) for d in with_desc]
    with_comp = [d for d in dishes if _COMPOSITION_RE.search(str(d.get("description") or ""))]

    weights = [extract_weight_grams(d) for d in dishes]
    known_weights = [w for w, _src in weights if w]

    with_photo = [d for d in dishes if d.get("photos")]
    photo_sides: list[int] = []
    hd = 0
    for d in dishes:
        photo = best_dish_photo(d)
        if photo and photo.get("width") and photo.get("height"):
            side = min(int(photo["width"]), int(photo["height"]))
            photo_sides.append(side)
            if side >= 800:
                hd += 1

    priced = [float(d["price"]) for d in dishes if isinstance(d.get("price"), (int, float)) and not isinstance(d.get("price"), bool)]
    per_gram = [
        float(d["price"]) / w
        for d, (w, _src) in zip(dishes, weights)
        if w and isinstance(d.get("price"), (int, float)) and not isinstance(d.get("price"), bool) and d["price"] > 0
    ]

    return {
        "dishes_total": total,
        "dishes_available": available,
        "sections_count": len(sections),
        "sections": sections,
        "categories_count": len(categories),
        "dishes_with_description": len(with_desc),
        "description_share": share(len(with_desc)),
        "avg_description_length": round(sum(desc_lengths) / len(desc_lengths), 1) if desc_lengths else 0.0,
        "dishes_with_composition": len(with_comp),
        "composition_share": share(len(with_comp)),
        "dishes_with_weight": len(known_weights),
        "weight_share": share(len(known_weights)),
        "dishes_with_photo": len(with_photo),
        "photo_share": share(len(with_photo)),
        "avg_photo_min_side": round(sum(photo_sides) / len(photo_sides), 1) if photo_sides else None,
        "dishes_with_hd_photo": hd,
        "avg_dishes_per_section": round(total / len(sections), 1) if sections else None,
        "price_min": round(min(priced), 2) if priced else None,
        "price_max": round(max(priced), 2) if priced else None,
        "price_avg": round(sum(priced) / len(priced), 2) if priced else None,
        "price_median": round(float(statistics.median(priced)), 2) if priced else None,
        "avg_price_per_gram": round(sum(per_gram) / len(per_gram), 3) if per_gram else None,
    }


def computed_scores(metrics: dict[str, Any], all_metrics: list[dict[str, Any]]) -> dict[str, float]:
    """Переводит расчётные показатели в баллы 0–10 и считает средний расчётный балл."""
    max_dishes = max((m.get("dishes_total") or 0 for m in all_metrics), default=0) or 1
    max_sections = max((m.get("sections_count") or 0 for m in all_metrics), default=0) or 1

    def clamp(value: float) -> float:
        return round(max(0.0, min(10.0, float(value))), 2)

    avg_side = metrics.get("avg_photo_min_side") or 0
    scores = {
        "dishes": clamp(10 * (metrics.get("dishes_total") or 0) / max_dishes),
        "sections": clamp(10 * (metrics.get("sections_count") or 0) / max_sections),
        "description_share": clamp(10 * (metrics.get("description_share") or 0)),
        "description_length": clamp((metrics.get("avg_description_length") or 0) / 25),
        "photo_share": clamp(10 * (metrics.get("photo_share") or 0)),
        "photo_resolution": clamp(avg_side / 120),
        "weight_share": clamp(10 * (metrics.get("weight_share") or 0)),
        "composition_share": clamp(10 * (metrics.get("composition_share") or 0)),
    }
    scores["average"] = round(sum(scores.values()) / len(scores), 2)
    return scores

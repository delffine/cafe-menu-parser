"""Логика представления меню для GUI: загрузка меню, иерархия и форматирование (без Tk)."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..menu_parser import ProgressEvent


def list_source_files(project_root: Path | str) -> list[str]:
    """Файлы источников в корне проекта: groups.txt, groups_2.txt, groups_3.txt …

    groups.txt всегда первый (даже если файла ещё нет — его можно создать сохранением);
    остальные groups*.txt сортируются естественно по номеру.
    """
    root = Path(project_root)
    names = [p.name for p in root.glob("groups*.txt") if p.is_file()] if root.is_dir() else []

    def sort_key(name: str) -> tuple[int, int, str]:
        if name == "groups.txt":
            return (0, 0, name.lower())
        match = re.fullmatch(r"groups[_-]?(\d+)\.txt", name, re.I)
        if match:
            return (1, int(match.group(1)), name.lower())
        return (2, 0, name.lower())

    result = sorted(set(names), key=sort_key)
    if "groups.txt" not in result:
        result.insert(0, "groups.txt")
    return result

GROUP_ALBUMS = "albums"          # группировка по подборкам («разделам меню» сообщества)
GROUP_CATEGORIES = "categories"  # группировка по категориям товаров ВКонтакте
NO_ALBUM_TITLE = "Без подборки"
NO_CATEGORY_TITLE = "Без категории"

GROUP_MODE_LABELS = {
    GROUP_ALBUMS: "Подборки (разделы меню)",
    GROUP_CATEGORIES: "Категории ВК",
}

CURRENCY_SIGNS = {"RUB": "₽", "USD": "$", "EUR": "€", "KZT": "₸", "BYN": "Br", "UAH": "₴", "GBP": "£"}
AVAILABILITY_LABELS = {
    "available": "в продаже",
    "removed": "удалён из продажи",
    "unavailable": "недоступен",
    "unknown": "неизвестно",
}

# Стили строк журнала для виджета лога.
EVENT_STYLES = {
    "group_started": "head",
    "group_resolved": "info",
    "page": "info",
    "item": "info",
    "group_done": "ok",
    "group_finished": "ok",
    "group_error": "error",
    "fatal": "error",
    "info": "info",
}


@dataclass
class CategoryNode:
    title: str
    dishes: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class VenueNode:
    name: str
    screen_name: str
    parsed_at: str
    file: str
    dishes_total: int
    categories: list[CategoryNode] = field(default_factory=list)


def load_venues(menus_dir: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Загружает все data/menus/*.json (кроме index.json).

    Возвращает (список меню, отсортированный по названию заведения; предупреждения о битых файлах).
    """
    from ..storage import load_menus

    return load_menus(menus_dir)


def format_price(dish: dict[str, Any]) -> str:
    """Строка цены блюда: price_text из VK («1 400 ₽»), иначе формат из price и currency."""
    price = dish.get("price")
    if price is None:
        return dish.get("price_text") or "цена не указана"
    text = dish.get("price_text")
    if text:
        return str(text)
    try:
        value = float(price)
    except (TypeError, ValueError):
        return str(price)
    if value.is_integer():
        number = f"{int(value):,}".replace(",", " ")
    else:
        number = f"{value:,.2f}".replace(",", " ")
    sign = CURRENCY_SIGNS.get(dish.get("currency") or "", dish.get("currency") or "")
    return f"{number} {sign}".strip()


def format_old_price(dish: dict[str, Any]) -> str:
    """Строка старой цены («было 400 ₽») или пустая строка, если скидки нет."""
    old = dish.get("old_price")
    if not old:
        return ""
    return f"было {format_price({'price': old, 'currency': dish.get('currency')})}"


def dish_line(dish: dict[str, Any]) -> str:
    """Строка блюда в дереве меню: «Название — цена»."""
    line = f"{dish.get('title') or 'Без названия'} — {format_price(dish)}"
    availability = str(dish.get("availability") or "available")
    if availability in ("removed", "unavailable"):
        line += f"  ({AVAILABILITY_LABELS[availability]})"
    return line


def build_hierarchy(menus: list[dict[str, Any]], mode: str = GROUP_ALBUMS) -> list[VenueNode]:
    """Строит иерархию заведение → категории → блюда.

    mode == GROUP_ALBUMS: категории — подборки сообщества; блюдо без подборки попадает
    в «Без подборки», блюдо из нескольких подборок показывается в каждой.
    mode == GROUP_CATEGORIES: категории — поле category товара ВК.
    """
    venues: list[VenueNode] = []
    for menu in menus:
        venue = menu.get("venue") or {}
        dishes = [d for d in (menu.get("dishes") or []) if isinstance(d, dict)]
        buckets: dict[str, list[dict[str, Any]]] = {}

        if mode == GROUP_CATEGORIES:
            for dish in dishes:
                title = str(dish.get("category") or "").strip() or NO_CATEGORY_TITLE
                buckets.setdefault(title, []).append(dish)
        else:
            for dish in dishes:
                albums = [str(a).strip() for a in (dish.get("albums") or []) if str(a).strip()]
                for title in albums or [NO_ALBUM_TITLE]:
                    buckets.setdefault(title, []).append(dish)

        categories: list[CategoryNode] = []
        for title in sorted(buckets, key=lambda t: (t in (NO_ALBUM_TITLE, NO_CATEGORY_TITLE), t.lower())):
            cat_dishes = sorted(
                buckets[title],
                key=lambda d: (str(d.get("title") or "").lower(), int(d.get("id") or 0)),
            )
            categories.append(CategoryNode(title=title, dishes=cat_dishes))

        venues.append(
            VenueNode(
                name=str(venue.get("name") or venue.get("screen_name") or menu.get("_file") or "?"),
                screen_name=str(venue.get("screen_name") or ""),
                parsed_at=str(menu.get("parsed_at") or ""),
                file=str(menu.get("_file") or ""),
                dishes_total=len(dishes),
                categories=categories,
            )
        )
    return venues


def filter_hierarchy(venues: list[VenueNode], query: str) -> list[VenueNode]:
    """Фильтр по подстроке в названии блюда (без учёта регистра). Пустой запрос — без фильтра."""
    q = (query or "").strip().lower()
    if not q:
        return venues
    result: list[VenueNode] = []
    for venue in venues:
        cats: list[CategoryNode] = []
        for cat in venue.categories:
            dishes = [d for d in cat.dishes if q in str(d.get("title") or "").lower()]
            if dishes:
                cats.append(CategoryNode(title=cat.title, dishes=dishes))
        if cats:
            result.append(
                VenueNode(
                    name=venue.name,
                    screen_name=venue.screen_name,
                    parsed_at=venue.parsed_at,
                    file=venue.file,
                    dishes_total=sum(len(c.dishes) for c in cats),
                    categories=cats,
                )
            )
    return result


def dish_details(dish: dict[str, Any]) -> list[tuple[str, str]]:
    """Пары (подпись, значение) для панели описания блюда."""
    rows: list[tuple[str, str]] = [
        ("Название", str(dish.get("title") or "Без названия")),
        ("Цена", format_price(dish)),
    ]
    old = format_old_price(dish)
    if old:
        rows.append(("Старая цена", old))
    rows.append(("Категория", str(dish.get("category") or "не указана")))
    rows.append(("Подборки", ", ".join(str(a) for a in (dish.get("albums") or [])) or "нет"))
    if dish.get("weight"):
        rows.append(("Вес", f"{dish['weight']} г"))
    availability = str(dish.get("availability") or "available")
    rows.append(("Наличие", AVAILABILITY_LABELS.get(availability, availability)))
    url = str(dish.get("url") or "")
    is_vk_url = "vk.com/" in url or "vk.ru/" in url
    rows.append(("Ссылка ВК" if (not url or is_vk_url) else "Ссылка", url or "—"))
    if dish.get("id") is not None:
        rows.append(("ID товара", str(dish.get("id"))))
    return rows


def category_price_range(dishes: list[dict[str, Any]]) -> str:
    """«Цены: от 30 ₽ до 2 655 ₽» для категории (или пустая строка, если цен нет)."""
    priced = [d for d in dishes if isinstance(d.get("price"), (int, float))]
    if not priced:
        return ""
    lo = min(priced, key=lambda d: float(d["price"]))
    hi = max(priced, key=lambda d: float(d["price"]))
    if float(lo["price"]) == float(hi["price"]):
        return f"Цена: {format_price(lo)}"
    return f"Цены: от {format_price(lo)} до {format_price(hi)}"


def format_event(event: ProgressEvent, timestamp: str) -> tuple[str, str]:
    """Превращает событие парсера в строку журнала и имя стиля (тега) для лога."""
    style = EVENT_STYLES.get(event.kind, "info")
    if event.kind == "group_started":
        body = f"▶ {event.message}"
    elif event.kind in ("group_error", "fatal"):
        body = f"✖ {event.message}"
    elif event.kind in ("group_done", "group_finished"):
        body = f"  ✔ {event.message}"
    elif event.kind == "item":
        body = f"      · {event.message}"
    else:
        body = f"  {event.message}"
    return f"{timestamp}  {body}", style


# ====================================================================== этап 2: «Рейтинг»

# Критерии этапа 2: ключ → (короткая подпись для таблицы, полная подпись для расшифровки).
CRITERIA_LABELS: dict[str, tuple[str, str]] = {
    "computed": ("Расчёт", "Расчётные показатели (без ИИ)"),
    "balance": ("Сбаланс.", "Сбалансированность ассортимента (ИИ)"),
    "description_detail": ("Описан.", "Подробность описаний: состав, граммовки, калории (ИИ)"),
    "price": ("Цена", "Цена общих блюд (дешевле — выше балл)"),
    "price_per_gram": ("Цена/г", "Цена за грамм общих блюд (дешевле — выше балл)"),
    "description_quality": ("Кач. опис.", "Качество описания общих блюд (ИИ)"),
    "photo_quality": ("Кач. фото", "Качество фото общих блюд (по разрешению)"),
}
STAGE2_CRITERIA = list(CRITERIA_LABELS)

_COMPUTED_SCORE_LABELS = [
    ("dishes", "Широта меню (число блюд)"),
    ("sections", "Число разделов меню"),
    ("description_share", "Доля блюд с описанием"),
    ("description_length", "Средняя длина описания"),
    ("photo_share", "Доля блюд с фото"),
    ("photo_resolution", "Разрешение фото"),
    ("weight_share", "Доля блюд с граммовкой"),
    ("composition_share", "Доля описаний с составом/калориями"),
    ("average", "Средний расчётный балл"),
]


def load_stage2_report(reports_dir: Path) -> dict[str, Any] | None:
    """Читает последний отчёт этапа 2 (data/reports/stage2_latest.json) или возвращает None."""
    path = Path(reports_dir) / "stage2_latest.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and isinstance(data.get("venues"), list):
        return data
    return None


def fmt_score(value: Any, digits: int = 2) -> str:
    """Число с запятой как разделителем дробной части; None/не число → «—»."""
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    return f"{float(value):.{digits}f}".replace(".", ",")


def stage2_table_rows(report: dict[str, Any]) -> list[dict[str, str]]:
    """Строки таблицы топа для Treeview: место, заведение, итог и баллы по критериям."""
    rows: list[dict[str, str]] = []
    for venue in report.get("venues") or []:
        scores = venue.get("scores") or {}
        key = str(venue.get("screen_name") or venue.get("rank") or "")
        row: dict[str, str] = {
            "iid": key,
            "rank": str(venue.get("rank") or ""),
            "venue": str(venue.get("name") or key),
            "total": fmt_score(venue.get("total_score")),
        }
        for crit in STAGE2_CRITERIA:
            digits = 1 if crit in ("balance", "description_detail") else 2
            row[crit] = fmt_score(scores.get(crit), digits)
        rows.append(row)
    return rows


# ====================================================================== вкладка «Цены»: общие блюда

PRICE_NONE = "—"
NO_SORT_LABEL = "— без сортировки —"
PRICE_MODE_PRICE = "price"
PRICE_MODE_PER_GRAM = "per_gram"
PRICE_MODES = (PRICE_MODE_PRICE, PRICE_MODE_PER_GRAM)
AVERAGE_HEADERS = {PRICE_MODE_PRICE: "Средняя цена", PRICE_MODE_PER_GRAM: "Средняя цена/г"}


def format_per_gram_cell(value: Any) -> str:
    """Текст ячейки «цена за грамм»: «1,455 ₽/г»; без значения — пустая строка (не выводится)."""
    if value is None or isinstance(value, bool):
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    return f"{fmt_score(number, 3)} ₽/г"


def _to_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def format_price_cell(price: Any, weight: Any = None, price_text: Any = None) -> str:
    """Текст ячейки таблицы цен: «250 ₽ (350 г)»; без цены — «—»."""
    if price is None or isinstance(price, bool):
        return PRICE_NONE
    try:
        value = float(price)
    except (TypeError, ValueError):
        return PRICE_NONE
    text = str(price_text).strip() if price_text else ""
    if not text:
        text = format_price({"price": value, "currency": "RUB"})
    if weight not in (None, ""):
        try:
            grams = int(round(float(weight)))
        except (TypeError, ValueError):
            grams = None
        if grams is not None and grams > 0:
            text += f" ({grams} г)"
    return text


def build_price_table(
    report: dict[str, Any] | None,
    sort_by: str | None = None,
    mode: str = PRICE_MODE_PRICE,
) -> dict[str, Any]:
    """Таблица цен на общие блюда из отчёта этапа 2.

    Режимы: mode == "price" — абсолютные цены («250 ₽ (350 г)», средняя цена);
    mode == "per_gram" — цены за грамм («1,455 ₽/г», средняя цена за грамм); блюда без
    указанного веса (или без цены) в этом режиме не выводятся (пустая ячейка) и не участвуют
    в средней и сортировке.

    Возвращает {"venues": [{"key", "name"}], "rows": [{"name", "cells", "prices",
    "per_grams", "average", "average_text"}], "sort_by", "mode", "average_header"}.
    Заведения упорядочены как в отчёте (по рейтингу); при sort_by — по выбранной метрике
    (цене или цене за грамм) по возрастанию (без значения — в конце, исходный порядок
    сохраняется).
    """
    if mode not in PRICE_MODES:
        mode = PRICE_MODE_PRICE
    empty = {
        "venues": [], "rows": [], "sort_by": None,
        "mode": mode, "average_header": AVERAGE_HEADERS[mode],
    }
    if not isinstance(report, dict):
        return empty
    venues: list[dict[str, str]] = []
    seen: set[str] = set()
    for venue in report.get("venues") or []:
        if not isinstance(venue, dict):
            continue
        key = str(venue.get("screen_name") or "").strip()
        if not key or key in seen:
            continue
        seen.add(key)
        venues.append({"key": key, "name": str(venue.get("name") or key)})
    concepts = [item for item in (report.get("common_dishes") or []) if isinstance(item, dict)]
    for concept in concepts:
        matches = concept.get("matches")
        if not isinstance(matches, dict):
            continue
        for raw_key in matches:
            key = str(raw_key).strip()
            if key and key not in seen:
                seen.add(key)
                venues.append({"key": key, "name": key})

    per_gram_mode = mode == PRICE_MODE_PER_GRAM
    rows: list[dict[str, Any]] = []
    for concept in concepts:
        name = str(concept.get("name") or "").strip() or "Без названия"
        matches = concept.get("matches") if isinstance(concept.get("matches"), dict) else {}
        cells: dict[str, str] = {}
        prices: dict[str, float | None] = {}
        per_grams: dict[str, float | None] = {}
        known: list[float] = []
        for venue in venues:
            key = venue["key"]
            match = matches.get(key)
            price: float | None = None
            weight: float | None = None
            if isinstance(match, dict):
                price = _to_number(match.get("price"))
                weight = _to_number(match.get("weight_grams"))
            per_gram = price / weight if (price is not None and weight is not None and weight > 0) else None
            prices[key] = price
            per_grams[key] = per_gram
            if per_gram_mode:
                cells[key] = format_per_gram_cell(per_gram)  # без веса/цены — пусто (не выводится)
                if per_gram is not None:
                    known.append(per_gram)
            else:
                cells[key] = (
                    format_price_cell(price, match.get("weight_grams"), match.get("price_text"))
                    if isinstance(match, dict) else PRICE_NONE
                )
                if price is not None:
                    known.append(price)
        if known:
            if per_gram_mode:
                average: float | None = round(sum(known) / len(known), 3)
                average_text = format_per_gram_cell(average)
            else:
                average = round(sum(known) / len(known), 2)
                average_text = format_price_cell(average)
        else:
            average = None
            average_text = PRICE_NONE
        rows.append(
            {
                "name": name,
                "cells": cells,
                "prices": prices,
                "per_grams": per_grams,
                "average": average,
                "average_text": average_text,
            }
        )

    ordered = list(venues)
    sort_name: str | None = None
    if sort_by:
        wanted = str(sort_by).strip().lower()
        target = next((row for row in rows if row["name"].strip().lower() == wanted), None)
        if target is not None:
            sort_name = target["name"]
            metric = target["per_grams"] if per_gram_mode else target["prices"]
            indexed = list(enumerate(venues))
            indexed.sort(
                key=lambda pair: (
                    metric.get(pair[1]["key"]) is None,
                    metric.get(pair[1]["key"]) if metric.get(pair[1]["key"]) is not None else 0.0,
                    pair[0],
                )
            )
            ordered = [venue for _index, venue in indexed]
    return {
        "venues": ordered,
        "rows": rows,
        "sort_by": sort_name,
        "mode": mode,
        "average_header": AVERAGE_HEADERS[mode],
    }


def stage2_venue_details(report: dict[str, Any], screen_name: str) -> str:
    """Подробная расшифровка отчёта по одному заведению (для панели справа)."""
    venues = report.get("venues") or []
    venue = next((v for v in venues if str(v.get("screen_name")) == str(screen_name)), None)
    if venue is None:
        return ""
    common_dishes = report.get("common_dishes") or []
    scores = venue.get("scores") or {}
    ai = venue.get("ai") or {}
    common = venue.get("common") or {}
    computed = venue.get("computed") or {}
    metrics = computed.get("metrics") or {}
    cscores = computed.get("scores") or {}

    lines: list[str] = []
    lines.append(
        f"{venue.get('name') or screen_name} — {venue.get('rank')} место, "
        f"итоговый балл {fmt_score(venue.get('total_score'))} из 10"
    )
    lines.append("")
    lines.append("ОЦЕНКИ ПО КРИТЕРИЯМ (1–10)")
    for crit in STAGE2_CRITERIA:
        line = f"  {CRITERIA_LABELS[crit][1]}: {fmt_score(scores.get(crit))}"
        if crit in ("balance", "description_detail"):
            comment = str(((ai.get(crit) or {}).get("comment")) or "").strip()
            if comment:
                line += f" — {comment}"
        lines.append(line)

    lines.append("")
    lines.append(f"ОБЩИЕ БЛЮДА (учтено {common.get('matched', 0)} из {len(common_dishes)})")
    if common.get("matched"):
        lines.append(
            f"  Средние баллы: цена {fmt_score(common.get('price'))} · цена за грамм {fmt_score(common.get('price_per_gram'))}"
            f" · качество описания {fmt_score(common.get('description_quality'))}"
            f" · качество фото {fmt_score(common.get('photo_quality'))}"
        )
        number = 0
        for concept in common_dishes:
            match = (concept.get("matches") or {}).get(screen_name)
            if not match:
                continue
            number += 1
            price_text = match.get("price_text")
            if not price_text and match.get("price") is not None:
                price_text = f"{fmt_score(match.get('price'))} ₽"
            weight = match.get("weight_grams")
            weight_text = f"{weight} г" if weight else "вес не указан"
            ppg = match.get("price_per_gram")
            ppg_text = f"{fmt_score(ppg, 3)} ₽/г" if ppg is not None else "—"
            mscores = match.get("scores") or {}
            lines.append(
                f"  {number}. {concept.get('name')} — «{match.get('title')}»: {price_text or 'цена не указана'}, "
                f"{weight_text}, {ppg_text}"
            )
            lines.append(
                f"       баллы: цена {fmt_score(mscores.get('price'), 1)} · цена/г {fmt_score(mscores.get('price_per_gram'), 1)}"
                f" · описание {fmt_score(mscores.get('description_quality'), 1)} · фото {fmt_score(mscores.get('photo_quality'), 1)}"
            )
    else:
        lines.append("  нет данных (сравнение общих блюд не выполнялось)")

    lines.append("")
    lines.append("ПОКАЗАТЕЛИ БЕЗ ИИ")
    lines.append(f"  Всего блюд: {metrics.get('dishes_total', 0)} (в продаже {metrics.get('dishes_available', 0)})")
    lines.append(f"  Разделов меню (подборок): {metrics.get('sections_count', 0)}")
    lines.append(f"  Категорий ВК: {metrics.get('categories_count', 0)}")
    share = lambda value: fmt_score((value or 0) * 100, 0)  # noqa: E731
    lines.append(f"  Блюд с описанием: {metrics.get('dishes_with_description', 0)} ({share(metrics.get('description_share'))}%)")
    lines.append(f"  Средняя длина описания: {fmt_score(metrics.get('avg_description_length'), 1)} симв.")
    lines.append(
        f"  Блюд с составом/калориями в описании: {metrics.get('dishes_with_composition', 0)} "
        f"({share(metrics.get('composition_share'))}%)"
    )
    lines.append(f"  Блюд с граммовкой: {metrics.get('dishes_with_weight', 0)} ({share(metrics.get('weight_share'))}%)")
    lines.append(f"  Блюд с фото: {metrics.get('dishes_with_photo', 0)} ({share(metrics.get('photo_share'))}%)")
    if metrics.get("avg_photo_min_side") is not None:
        lines.append(f"  Среднее разрешение фото (мин. сторона): {fmt_score(metrics.get('avg_photo_min_side'), 0)} px")
    lines.append(
        f"  Средняя цена блюда: {fmt_score(metrics.get('price_avg'))} ₽ "
        f"(мин. {fmt_score(metrics.get('price_min'))}, макс. {fmt_score(metrics.get('price_max'))})"
    )
    if metrics.get("avg_price_per_gram") is not None:
        lines.append(f"  Средняя цена за грамм: {fmt_score(metrics.get('avg_price_per_gram'), 3)} ₽/г")
    lines.append("")
    lines.append("РАСЧЁТНЫЕ БАЛЛЫ (0–10)")
    for key, label in _COMPUTED_SCORE_LABELS:
        lines.append(f"  {label}: {fmt_score(cscores.get(key))}")
    return "\n".join(lines)


STAGE2_EVENT_STYLES = {
    "start": "head",
    "metrics": "info",
    "ai_venue": "info",
    "matching": "info",
    "descriptions": "info",
    "done": "ok",
    "error": "error",
    "warning": "warn",
}


def format_stage2_event(event: Any, timestamp: str) -> tuple[str, str]:
    """Строка журнала сравнения и стиль (тег) для лога."""
    kind = str(getattr(event, "kind", ""))
    style = STAGE2_EVENT_STYLES.get(kind, "info")
    message = str(getattr(event, "message", ""))
    if kind == "start":
        body = f"▶ {message}"
    elif kind == "done":
        body = f"  ✔ {message}"
    else:
        body = f"  {message}"
    return f"{timestamp}  {body}", style

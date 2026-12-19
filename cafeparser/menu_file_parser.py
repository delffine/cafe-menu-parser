"""Парсинг меню по картинке или PDF: рендер страниц и распознавание блюд через ИИ (vision)."""
from __future__ import annotations

import base64
import io
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from .groups import IMAGE_EXTENSIONS, MENU_EXTENSIONS, PDF_EXTENSIONS
from .menu_parser import ProgressCallback, emit_event
from .models import Dish, Venue, VenueMenu
from .stage2.ai_client import AIClient, AIError, parse_json_response
from .stage2.prompts import menu_image_messages
from .web.extract import RawDish, clean_text, extract_price, format_price_text, merge_dishes, parse_weight_grams

MIME_BY_EXT = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
    ".gif": "image/gif", ".bmp": "image/bmp", ".tif": "image/tiff", ".tiff": "image/tiff",
}
MAX_RAW_IMAGE_BYTES = 4_000_000
MAX_IMAGE_SIDE = 2400
PDF_RENDER_DPI = 160


class MenuFileError(Exception):
    """Не удалось прочитать файл меню (картинку/PDF) или распознать блюда."""


@dataclass
class MenuPage:
    """Страница меню, готовая к отправке в модель (data-URL изображения)."""

    source: str
    label: str
    mime: str
    data_url: str
    page: int = 1
    page_count: int = 1


# ---------------------------------------------------------------- ключ заведения


_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z",
    "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r",
    "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh",
    "щ": "shch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def venue_slug(name: str) -> str:
    """Безопасный ключ заведения из названия: «На Огне» → «na_ogne»."""
    text = str(name or "").strip().lower()
    parts: list[str] = []
    for char in text:
        if char in _TRANSLIT:
            parts.append(_TRANSLIT[char])
        elif char.isascii() and char.isalnum():
            parts.append(char)
        else:
            parts.append("_")
    slug = re.sub(r"_+", "_", "".join(parts)).strip("_")
    if len(slug) > 48:
        slug = slug[:48].rstrip("_")
    return slug or "menu"


# ---------------------------------------------------------------- подготовка изображений


def _data_url(data: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _prepare_image_bytes(data: bytes, mime: str, *, force_jpeg: bool = False) -> tuple[bytes, str]:
    """Готовит картинку к отправке: крупные PNG/WebP/фото переводятся в JPEG разумного размера."""
    if not data:
        raise MenuFileError("пустой файл изображения")
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:  # pragma: no cover — pillow в зависимостях
        raise MenuFileError("для работы с изображениями нужна библиотека pillow") from exc
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
            fmt = (img.format or "").upper()
            width, height = img.size
            orientation = 1
            try:
                orientation = int(img.getexif().get(274, 1) or 1)
            except Exception:  # noqa: BLE001 — EXIF может отсутствовать/быть битым
                orientation = 1
            keep_original = (
                not force_jpeg
                and mime in ("image/jpeg", "image/png")
                and fmt in ("JPEG", "PNG")
                and len(data) <= MAX_RAW_IMAGE_BYTES
                and max(width, height) <= MAX_IMAGE_SIDE
                and orientation == 1
            )
            if keep_original:
                return data, mime
            working = ImageOps.exif_transpose(img) if orientation != 1 else img
            if working.mode not in ("RGB", "L"):
                working = working.convert("RGB")
            w, h = working.size
            if max(w, h) > MAX_IMAGE_SIDE:
                scale = MAX_IMAGE_SIDE / float(max(w, h))
                working = working.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
            buffer = io.BytesIO()
            working.save(buffer, format="JPEG", quality=88, optimize=True)
            return buffer.getvalue(), "image/jpeg"
    except MenuFileError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise MenuFileError(f"не удалось открыть изображение: {exc}") from exc


def _render_pdf_pages(data: bytes, source: str, label: str, max_pages: int) -> tuple[list[MenuPage], int]:
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:  # pragma: no cover
        raise MenuFileError("для чтения PDF нужна библиотека pypdfium2 (pip install pypdfium2)") from exc
    try:
        document = pdfium.PdfDocument(data)
    except Exception as exc:  # noqa: BLE001
        raise MenuFileError(f"не удалось открыть PDF «{label}»: {exc}") from exc
    try:
        total = len(document)
        scale = PDF_RENDER_DPI / 72.0
        pages: list[MenuPage] = []
        for index in range(min(total, max(1, max_pages))):
            page = document[index]
            try:
                bitmap = page.render(scale=scale)
                image = bitmap.to_pil()
            finally:
                page.close()
            if image.mode not in ("RGB", "L"):
                image = image.convert("RGB")
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=88, optimize=True)
            jpeg = buffer.getvalue()
            pages.append(
                MenuPage(
                    source=source, label=label, mime="image/jpeg", data_url=_data_url(jpeg, "image/jpeg"),
                    page=index + 1, page_count=total,
                )
            )
        return pages, total
    finally:
        document.close()


def _source_extension(value: str) -> str:
    path = urlsplit(value).path if value.lower().startswith(("http://", "https://")) else value
    name = path.rsplit("/", 1)[-1]
    return ("." + name.rsplit(".", 1)[-1]).lower() if "." in name else ""


def _read_source(value: str, project_root: Path, *, http_get=None, timeout: float = 60.0) -> tuple[bytes, str]:
    if value.lower().startswith(("http://", "https://")):
        from .web.parser import default_web_get

        getter = http_get or default_web_get
        try:
            raw = getter(value, timeout)
        except Exception as exc:  # noqa: BLE001
            raise MenuFileError(f"не удалось загрузить {value}: {exc}") from exc
        if len(raw) == 4:
            status, headers, body, _final = raw
        else:
            status, headers, body = raw
        if int(status) >= 400:
            raise MenuFileError(f"HTTP {status} при загрузке {value}")
        header_map = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        return bytes(body or b""), header_map.get("content-type", "")
    path = Path(value)
    if not path.is_absolute():
        path = Path(project_root) / path
    if not path.is_file():
        raise MenuFileError(f"файл меню не найден: {value}")
    try:
        return path.read_bytes(), ""
    except OSError as exc:
        raise MenuFileError(f"не удалось прочитать файл меню «{value}»: {exc}") from exc


def _build_pages(
    value: str, label: str, data: bytes, content_type: str, max_pdf_pages: int
) -> tuple[list[MenuPage], int | None]:
    lower_type = (content_type or "").lower()
    ext = _source_extension(value)
    is_pdf = data[:5] == b"%PDF-" or ext in PDF_EXTENSIONS or "pdf" in lower_type
    if is_pdf:
        return _render_pdf_pages(data, value, label, max_pdf_pages)
    mime = MIME_BY_EXT.get(ext)
    if not mime and "image/" in lower_type:
        mime = lower_type.split(";", 1)[0].strip()
    if not mime or ext not in IMAGE_EXTENSIONS and not mime:
        raise MenuFileError(f"неподдерживаемый файл меню «{label}»: поддерживаются картинки и PDF")
    prepared, prepared_mime = _prepare_image_bytes(data, mime)
    page = MenuPage(source=value, label=label, mime=prepared_mime, data_url=_data_url(prepared, prepared_mime))
    return [page], None


# ---------------------------------------------------------------- разбор ответа модели


def _number(raw: Any) -> float | None:
    text = re.sub(r"[\s\u00a0\u202f\u2009]", "", str(raw)).replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def _ai_price(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        value = float(raw)
        return value if value > 0 else None
    text = str(raw).strip()
    if not text or text.lower() in ("null", "none", "-", "—", "нет"):
        return None
    price, _currency, _text = extract_price(text)
    if price is not None:
        return price
    match = re.search(r"\d+(?:[.,]\d+)?", text.replace(" ", "").replace("\u00a0", ""))
    if match:
        value = _number(match.group(0))
        if value is not None and value > 0:
            return value
    return None


def _ai_weight(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        value = float(raw)
        if value <= 0:
            return None
        if value < 5:  # модель вернула килограммы
            value *= 1000
        return int(round(value)) if 10 <= value <= 15000 else None
    text = clean_text(raw)
    if not text:
        return None
    grams = parse_weight_grams(text)
    if grams is not None:
        return grams
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*(мл|л)(?![а-яёa-z])", text, re.I)
    if match:
        value = _number(match.group(1))
        if value is not None:
            grams_value = value if match.group(2).lower() == "мл" else value * 1000
            if 10 <= grams_value <= 15000:
                return int(round(grams_value))
    return None


def normalize_section(value: Any) -> str | None:
    """Название раздела: схлопывает пробелы, КАПС переводит в «Как в заголовке», «/» с пробелами."""
    text = clean_text(value)
    if not text:
        return None
    text = re.sub(r"\s*/\s*", " / ", text)
    if text.isupper() and len(text) > 2:
        text = text.title()
    return text[:80]


def _response_entries(payload: Any) -> tuple[str | None, list[tuple[dict[str, Any], str | None]]]:
    """Приводит ответ модели к (venue_name, [(объект блюда, раздел из секции)])."""
    if isinstance(payload, list):
        return None, [(item, None) for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return None, []
    venue_name = clean_text(
        payload.get("venue_name") or payload.get("restaurant") or payload.get("venue") or ""
    ) or None
    entries: list[tuple[dict[str, Any], str | None]] = []
    sections = payload.get("sections") or payload.get("menu_sections")
    if isinstance(sections, list):
        for section in sections:
            if not isinstance(section, dict):
                continue
            section_name = clean_text(
                section.get("name") or section.get("title") or section.get("section") or ""
            ) or None
            items = section.get("dishes") or section.get("items") or section.get("menu_items") or []
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict):
                        entries.append((item, section_name))
    if not entries:
        dishes = payload.get("dishes") or payload.get("items") or payload.get("menu")
        if isinstance(dishes, list):
            for item in dishes:
                if isinstance(item, dict):
                    entries.append((item, None))
    return venue_name, entries


def _normalize_dish(entry: dict[str, Any], section_override: str | None) -> RawDish | None:
    title = clean_text(
        entry.get("title") or entry.get("name") or entry.get("dish") or entry.get("название") or ""
    )
    if not title or len(title) > 250:
        return None
    price = _ai_price(entry.get("price"))
    currency_raw = entry.get("currency")
    currency = str(currency_raw).strip().upper() if isinstance(currency_raw, str) and currency_raw.strip() else None
    price_text = clean_text(entry.get("price_text") or entry.get("priceText") or "") or None
    if price is None and price_text:
        parsed, parsed_currency, parsed_text = extract_price(price_text)
        if parsed is not None:
            price = parsed
            currency = currency or parsed_currency
            price_text = price_text or parsed_text
    if price is not None:
        currency = currency or "RUB"
        price_text = price_text or format_price_text(price, currency)
    old_price = _ai_price(entry.get("old_price") or entry.get("oldPrice") or entry.get("oldprice"))
    weight = _ai_weight(entry.get("weight") or entry.get("weight_grams") or entry.get("mass"))
    if weight is None:
        weight = parse_weight_grams(title)
    description = clean_text(
        entry.get("description") or entry.get("composition") or entry.get("ingredients") or entry.get("состав") or ""
    )
    section = normalize_section(
        entry.get("section") or entry.get("category") or entry.get("group") or entry.get("menu_section")
    ) or normalize_section(section_override)
    return RawDish(
        title=title, description=description, price=price, old_price=old_price,
        currency=currency, price_text=price_text, weight=weight, section=section,
    )


def _dishes_from_payload(payload: Any) -> tuple[str | None, list[RawDish], int]:
    venue_name, entries = _response_entries(payload)
    dishes: list[RawDish] = []
    skipped = 0
    for entry, section_override in entries:
        dish = _normalize_dish(entry, section_override)
        if dish is None:
            skipped += 1
            continue
        dishes.append(dish)
    return venue_name, dishes, skipped


# ---------------------------------------------------------------- основной парсер


def parse_menu_files(
    files: list[str],
    *,
    project_root: Path,
    ai_client: AIClient,
    model: str | None = None,
    on_event: ProgressCallback | None = None,
    max_items: int | None = None,
    now: Callable[[], datetime] | None = None,
    max_pdf_pages: int = 30,
    http_get=None,
    timeout: float = 60.0,
) -> VenueMenu:
    """Распознаёт меню по списку картинок/PDF через ИИ и возвращает VenueMenu."""
    values = [str(value).strip() for value in (files or []) if str(value).strip()]
    if not values:
        raise MenuFileError("не указаны файлы меню")
    identifier = values[0]
    root = Path(project_root)
    emit_event(
        on_event, "group_started", identifier,
        f"Распознавание меню: файлов — {len(values)} ({', '.join(Path(v).name for v in values[:3])}"
        + ("…" if len(values) > 3 else "") + ")",
    )

    warnings: list[str] = []
    errors: list[str] = []
    dishes: list[RawDish] = []
    venue_name: str | None = None
    recognized_pages = 0
    reached_limit = False
    model_name = model or getattr(ai_client, "model", "") or ""

    def add_dishes(incoming: list[RawDish]) -> None:
        nonlocal reached_limit
        for raw in incoming:
            if max_items is not None and len(dishes) >= max_items:
                reached_limit = True
                return
            if merge_dishes(dishes, [raw]):
                emit_event(
                    on_event, "item", identifier, f"Блюдо: {raw.title}",
                    current=len(dishes), total=len(dishes),
                )

    for value in values:
        if reached_limit:
            break
        label = value
        try:
            data, content_type = _read_source(value, root, http_get=http_get, timeout=timeout)
            pages, total_pages = _build_pages(value, label, data, content_type, max_pdf_pages)
        except MenuFileError as exc:
            errors.append(f"{label}: {exc}")
            warnings.append(f"Файл «{label}»: {exc}")
            continue
        if total_pages is not None and len(pages) < total_pages:
            warnings.append(
                f"PDF «{label}»: обработано {len(pages)} из {total_pages} страниц (лимит MENU_MAX_PAGES={max_pdf_pages})"
            )
        for page in pages:
            if reached_limit:
                break
            try:
                answer = ai_client.chat(
                    menu_image_messages(page.data_url),
                    model=model,
                    temperature=0.0,
                    max_tokens=12000,
                    json_mode=True,
                )
            except AIError as exc:
                message = str(exc)
                errors.append(f"{label} стр. {page.page}: {message}")
                warnings.append(f"Не удалось распознать «{label}» (стр. {page.page}): {message}")
                continue
            try:
                payload = parse_json_response(answer)
            except ValueError as exc:
                message = str(exc)
                errors.append(f"{label} стр. {page.page}: {message}")
                warnings.append(f"Не удалось разобрать ответ ИИ для «{label}» (стр. {page.page}): {message}")
                continue
            page_venue, page_dishes, skipped = _dishes_from_payload(payload)
            if page_venue and not venue_name:
                venue_name = page_venue
            if skipped:
                warnings.append(f"«{label}» (стр. {page.page}): пропущено записей без названия — {skipped}")
            recognized_pages += 1
            add_dishes(page_dishes)
            page_suffix = f" (стр. {page.page}/{page.page_count})" if page.page_count > 1 else ""
            emit_event(
                on_event, "page", identifier,
                f"«{label}»{page_suffix}: блюд {len(page_dishes)}, всего {len(dishes)}",
                current=len(dishes), total=len(dishes),
            )

    if not dishes:
        if errors:
            raise MenuFileError(
                "не удалось распознать ни одного блюда: " + "; ".join(errors[:3])
            )
        raise MenuFileError(f"не удалось распознать ни одного блюда на файлах: {', '.join(values)}")

    if not venue_name:
        first = values[0]
        path = urlsplit(first).path if first.lower().startswith(("http://", "https://")) else first
        venue_name = Path(path).stem or "Меню"
    first_url = values[0] if values[0].lower().startswith(("http://", "https://")) else ""
    venue = Venue(
        group_id=0,
        name=venue_name,
        screen_name=venue_slug(venue_name),
        url=first_url,
        description="",
        photo_url=None,
        members_count=None,
    )

    model_dishes: list[Dish] = []
    section_counts: dict[str, int] = {}
    for dish_id, raw in enumerate(dishes, start=1):
        section = clean_text(raw.section) or "Меню"
        section_counts[section] = section_counts.get(section, 0) + 1
        model_dishes.append(
            Dish(
                id=dish_id, owner_id=0, title=raw.title, description=raw.description,
                price=raw.price, old_price=raw.old_price, currency=raw.currency,
                price_text=raw.price_text, availability="available", category=section,
                category_id=None, albums=[section], weight=raw.weight, url="", photos=[],
            )
        )
    albums = [
        {"id": idx, "title": title, "count": count}
        for idx, (title, count) in enumerate(section_counts.items(), start=1)
    ]
    parsed_at = (now() if now else datetime.now(timezone.utc)).isoformat(timespec="seconds")
    menu = VenueMenu(
        venue=venue,
        dishes=model_dishes,
        albums=albums,
        parsed_at=parsed_at,
        api_version="",
        group_input=values[0],
        items_total=len(model_dishes),
        photos_total=0,
        photos_downloaded=0,
        photos_failed=0,
        warnings=warnings,
        source={
            "api": "ai",
            "method": "vision",
            "model": model_name,
            "files": list(values),
            "pages_recognized": recognized_pages,
        },
    )
    emit_event(
        on_event, "group_done", identifier,
        f"{venue.name}: блюд {len(model_dishes)}, распознано страниц {recognized_pages}",
        current=len(model_dishes), total=len(model_dishes),
    )
    return menu

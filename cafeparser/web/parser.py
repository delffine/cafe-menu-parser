"""Парсер меню с обычных сайтов: загрузка страниц, разделы меню, пагинация, фото."""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

import requests

from ..groups import normalize_web_url
from ..images import FetchBytes, download_dish_photos
from ..menu_parser import ProgressCallback, emit_event
from ..models import Dish, Photo, Venue, VenueMenu
from .dom import Node, parse_html
from .extract import (
    ExtractionResult,
    RawDish,
    clean_text,
    clean_venue_name,
    discover_section_links,
    dish_from_mapping,
    dish_identity,
    extract_html_cards,
    extract_json_ld,
    extract_microdata,
    extract_next_data,
    extract_page_meta,
    extract_product_details,
    find_next_page_url,
    merge_dishes,
    set_query_param,
)


class WebParseError(Exception):
    """Не удалось получить или разобрать меню с сайта."""


class WebFetchError(WebParseError):
    """Ошибка загрузки страницы сайта (сеть, HTTP-статус, не HTML)."""


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
DEFAULT_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.7",
}

WebHTTPGet = Callable[[str, float], tuple]


@dataclass
class WebPage:
    url: str
    status: int
    text: str
    content_type: str = ""
    final_url: str = ""


def _decode_html(body: bytes, content_type: str | None) -> str:
    charset: str | None = None
    if content_type:
        match = re.search(r"charset=([\w\-]+)", content_type, re.I)
        if match:
            charset = match.group(1)
    if not charset:
        head = body[:4096].decode("ascii", errors="ignore")
        match = re.search(r"""charset=["']?\s*([\w\-]+)""", head, re.I)
        if match:
            charset = match.group(1)
    for encoding in (charset, "utf-8", "cp1251"):
        if not encoding:
            continue
        try:
            return body.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", errors="replace")


def default_web_get(url: str, timeout: float) -> tuple[int, dict[str, str], bytes, str]:
    # Подключение ограничиваем отдельно: недоступный хост отваливается быстрее и уходит в повтор.
    read_timeout = float(timeout)
    connect_timeout = min(10.0, read_timeout)
    response = requests.get(
        url, timeout=(connect_timeout, read_timeout), headers=DEFAULT_HEADERS, allow_redirects=True
    )
    headers = {str(k).lower(): str(v) for k, v in response.headers.items()}
    return response.status_code, headers, response.content, response.url


class WebFetcher:
    """Загрузчик страниц сайтов: троттлинг между запросами, повторы при 5xx/429, декодирование HTML."""

    def __init__(
        self,
        *,
        http_get: WebHTTPGet | None = None,
        timeout: float = 30.0,
        max_retries: int = 2,
        interval: float = 0.2,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.http_get = http_get or default_web_get
        self.timeout = timeout
        self.max_retries = max(1, int(max_retries))
        self.interval = max(0.0, float(interval))
        self._sleep = sleep
        self._clock = clock
        self._last_request: float | None = None

    def _throttle(self) -> None:
        if self.interval <= 0:
            return
        now = self._clock()
        if self._last_request is not None:
            wait = self.interval - (now - self._last_request)
            if wait > 0:
                self._sleep(wait)
        self._last_request = self._clock()

    def get(self, url: str) -> WebPage:
        last_error: WebParseError | None = None
        for attempt in range(self.max_retries):
            self._throttle()
            try:
                raw = self.http_get(url, self.timeout)
            except WebParseError:
                raise
            except requests.RequestException as exc:
                last_error = WebFetchError(f"сетевая ошибка: {exc}")
            except OSError as exc:
                last_error = WebFetchError(f"сетевая ошибка: {exc}")
            else:
                if len(raw) == 4:
                    status, headers, body, final_url = raw
                else:
                    status, headers, body = raw
                    final_url = url
                headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
                status = int(status)
                if status == 429 or status >= 500:
                    last_error = WebFetchError(f"HTTP {status}")
                elif status >= 400:
                    raise WebFetchError(f"HTTP {status} при загрузке {url}")
                else:
                    content_type = headers.get("content-type", "")
                    if content_type and not any(
                        token in content_type.lower() for token in ("html", "xml", "text/plain", "json")
                    ):
                        raise WebFetchError(f"страница не является HTML ({content_type}): {url}")
                    return WebPage(
                        url=url,
                        status=status,
                        text=_decode_html(body or b"", content_type),
                        content_type=content_type,
                        final_url=final_url or url,
                    )
            if attempt + 1 < self.max_retries:
                self._sleep(0.5 * (attempt + 1))
        raise last_error or WebFetchError(f"не удалось загрузить {url}")


def web_venue_key(url: str) -> str:
    """Безопасный ключ заведения-сайта: host + путь (shef-lavash.ru_products)."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = parts.path.strip("/")
    raw = host + ("_" + path if path else "")
    key = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw).strip("._-")
    if len(key) > 64:
        key = key[:54].rstrip("._-") + "_" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:8]
    return key or "website"


def _guess_section_title(dom: Node, meta: dict[str, Any], fallback: str = "Меню") -> str:
    h1 = clean_text(meta.get("h1"))
    if h1 and len(h1) <= 80:
        return h1
    title = clean_venue_name(str(meta.get("title") or ""))
    if title and len(title) <= 80:
        return title
    return fallback


def _extract_page(dom: Node, page_url: str, default_section: str | None) -> tuple[ExtractionResult, int | None, str | None]:
    merged = ExtractionResult()
    next_page: int | None = None
    next_api_url: str | None = None
    results = (
        extract_next_data(dom, page_url),
        extract_json_ld(dom, page_url),
        extract_microdata(dom, page_url, default_section),
        extract_html_cards(dom, page_url, default_section),
    )
    for extracted in results:
        if not merged.venue_name and extracted.venue_name:
            merged.venue_name = extracted.venue_name
        if not merged.venue_description and extracted.venue_description:
            merged.venue_description = extracted.venue_description
        if not merged.venue_image and extracted.venue_image:
            merged.venue_image = extracted.venue_image
        for section in extracted.sections:
            if not any(item.url == section.url for item in merged.sections):
                merged.sections.append(section)
        merge_dishes(merged.dishes, extracted.dishes)
        if next_page is None and extracted.next_page is not None:
            next_page = extracted.next_page
        if next_api_url is None and extracted.next_api_url:
            next_api_url = extracted.next_api_url
    for dish in merged.dishes:
        if not dish.section:
            dish.section = default_section
    return merged, next_page, next_api_url


def _dishes_from_api_payload(payload: Any, api_url: str) -> list[RawDish]:
    out: list[RawDish] = []

    def walk(obj: Any, depth: int = 0) -> None:
        if depth > 8:
            return
        if isinstance(obj, list):
            for item in obj:
                walk(item, depth + 1)
        elif isinstance(obj, dict):
            list_keys = [key for key in ("items", "products", "results", "data") if isinstance(obj.get(key), list)]
            if list_keys:
                for key in list_keys:
                    walk(obj[key], depth + 1)
            elif "name" in obj or "title" in obj:
                dish = dish_from_mapping(obj, api_url)
                if dish is not None:
                    out.append(dish)

    walk(payload)
    return out


def _dish_to_model(raw: RawDish, dish_id: int, fallback_url: str) -> Dish:
    photos = [Photo(url=raw.image_url)] if raw.image_url else []
    section = clean_text(raw.section) or None
    return Dish(
        id=dish_id,
        owner_id=0,
        title=raw.title,
        description=raw.description,
        price=raw.price,
        old_price=raw.old_price,
        currency=raw.currency,
        price_text=raw.price_text,
        availability="available",
        category=section,
        category_id=None,
        albums=[section] if section else [],
        weight=raw.weight,
        url=raw.url or fallback_url,
        photos=photos,
    )


def parse_website(
    raw_url: str,
    *,
    project_root: Path,
    images_dir: Path | None = None,
    download_images: bool = True,
    max_items: int | None = None,
    on_event: ProgressCallback | None = None,
    fetch_bytes: FetchBytes | None = None,
    image_timeout: float = 30.0,
    now: Callable[[], datetime] | None = None,
    web_fetcher: WebFetcher | None = None,
    timeout: float = 30.0,
    request_interval: float = 0.2,
    max_pages: int = 120,
    sleep: Callable[[float], None] | None = None,
    clock: Callable[[], float] | None = None,
) -> VenueMenu:
    """Собирает меню заведения с обычного сайта: обходит разделы, достаёт блюда и фото."""
    identifier = normalize_web_url(raw_url)
    fetcher = web_fetcher or WebFetcher(
        timeout=timeout,
        interval=request_interval,
        sleep=sleep or time.sleep,
        clock=clock or time.monotonic,
    )
    emit_event(on_event, "group_started", identifier, f"Загрузка сайта «{identifier}»…")
    warnings: list[str] = []
    root = Path(project_root)

    seed = fetcher.get(identifier)  # WebFetchError пробрасывается наружу
    seed_url = seed.final_url or identifier
    seed_dom = parse_html(seed.text)
    seed_meta = extract_page_meta(seed_dom, seed_url)
    seed_ext, _seed_next, _seed_api = _extract_page(seed_dom, seed_url, None)

    venue_name = (
        (seed_ext.venue_name or "").strip()
        or clean_venue_name(str(seed_meta.get("site_name") or ""))
        or clean_venue_name(str(seed_meta.get("title") or ""))
        or clean_venue_name(str(seed_meta.get("h1") or ""))
        or (urlsplit(seed_url).hostname or identifier)
    )
    venue_description = seed_ext.venue_description or clean_text(seed_meta.get("description"))
    venue_image = seed_ext.venue_image or seed_meta.get("image")
    emit_event(on_event, "group_resolved", identifier, f"{venue_name}: сбор разделов меню…")

    raw_dishes: list[RawDish] = []
    dish_index: dict[tuple, RawDish] = {}
    pages_fetched = 1
    budget_exhausted = False
    reached_limit = False

    def add_dishes(incoming: list[RawDish], default_section: str | None) -> int:
        nonlocal reached_limit
        added = 0
        for raw in incoming:
            if not raw.section and default_section:
                raw.section = default_section
            key = dish_identity(raw)
            existing = dish_index.get(key)
            if existing is None:
                raw_dishes.append(raw)
                dish_index[key] = raw
                added += 1
                emit_event(
                    on_event, "item", identifier, f"Блюдо: {raw.title}",
                    current=len(raw_dishes), total=len(raw_dishes),
                )
                if max_items is not None and len(raw_dishes) >= max_items:
                    reached_limit = True
                    break
            else:
                if not existing.description and raw.description:
                    existing.description = raw.description
                if existing.weight is None and raw.weight is not None:
                    existing.weight = raw.weight
                if existing.old_price is None and raw.old_price is not None:
                    existing.old_price = raw.old_price
                if not existing.image_url and raw.image_url:
                    existing.image_url = raw.image_url
                if not existing.url and raw.url:
                    existing.url = raw.url
                if not existing.section and raw.section:
                    existing.section = raw.section
        return added

    def visit_key(url: str) -> str:
        return url.split("#")[0].rstrip("/")

    # 1. Блюда на стартовой странице (одностраничное меню).
    seed_section = _guess_section_title(seed_dom, seed_meta)
    if seed_ext.dishes:
        add_dishes(seed_ext.dishes, seed_section)
        emit_event(
            on_event, "page", identifier,
            f"Страница «{venue_name}»: найдено блюд {len(seed_ext.dishes)}, всего {len(raw_dishes)}",
            current=len(raw_dishes), total=len(raw_dishes),
        )

    # 2. Очередь разделов: явные из JSON/Next.js надёжнее ссылок из вёрстки.
    if seed_ext.sections:
        section_links = list(seed_ext.sections)
    else:
        section_links = discover_section_links(seed_dom, seed_url)
    seed_dish_urls = {visit_key(d.url) for d in raw_dishes if d.url}
    queue: deque[tuple[str, str | None, int]] = deque()
    for link in section_links:
        if visit_key(link.url) in seed_dish_urls:
            continue
        queue.append((link.url, link.title, 0))

    visited = {visit_key(identifier), visit_key(seed_url)}

    def load_page(url: str, label: str) -> tuple[WebPage, Node] | None:
        nonlocal pages_fetched
        try:
            page = fetcher.get(url)
        except WebParseError as exc:
            warnings.append(f"Раздел «{label or url}»: {exc}")
            return None
        pages_fetched += 1
        return page, parse_html(page.text)

    while queue and not reached_limit:
        url, label, depth = queue.popleft()
        key = visit_key(url)
        if key in visited:
            continue
        if pages_fetched >= max_pages:
            budget_exhausted = True
            break
        visited.add(key)
        loaded = load_page(url, label or url)
        if loaded is None:
            continue
        page, dom = loaded
        page_url = page.final_url or url
        meta = extract_page_meta(dom, page_url)
        section_title = clean_text(label) or _guess_section_title(dom, meta)
        ext, next_page, next_api_url = _extract_page(dom, page_url, section_title)
        add_dishes(ext.dishes, section_title)
        emit_event(
            on_event, "page", identifier,
            f"Раздел «{section_title}»: найдено блюд {len(ext.dishes)}, всего {len(raw_dishes)}",
            current=len(raw_dishes), total=len(raw_dishes),
        )
        if reached_limit:
            break

        # Страница-раздел без блюд — идём по вложенным категориям.
        if not ext.dishes and depth < 2:
            sub_dish_urls = {visit_key(d.url) for d in ext.dishes if d.url}
            for sub in discover_section_links(dom, page_url):
                sub_key = visit_key(sub.url)
                if sub_key in visited or sub_key in sub_dish_urls or sub_key == key:
                    continue
                queue.append((sub.url, sub.title, depth + 1))
            continue

        # 3. Пагинация раздела.
        next_url: str | None = None
        if next_api_url:
            next_url = next_api_url
        elif next_page is not None:
            next_url = set_query_param(page_url, "page", str(next_page))
        else:
            next_url = find_next_page_url(dom, page_url, current_page=1)
        page_number = 1
        while next_url and not reached_limit:
            next_key = visit_key(next_url)
            if next_key in visited:
                break
            if pages_fetched >= max_pages:
                budget_exhausted = True
                break
            visited.add(next_key)
            try:
                next_loaded = fetcher.get(next_url)
            except WebParseError as exc:
                warnings.append(f"Раздел «{section_title}», страница {page_number + 1}: {exc}")
                break
            pages_fetched += 1
            next_page_url = next_loaded.final_url or next_url
            page_number += 1
            content_type = (next_loaded.content_type or "").lower()
            is_api = "json" in content_type or "/api/" in urlsplit(next_page_url).path
            if is_api:
                try:
                    payload = json.loads(next_loaded.text)
                except ValueError:
                    warnings.append(f"Раздел «{section_title}», страница {page_number}: ответ API не JSON")
                    break
                api_dishes = _dishes_from_api_payload(payload, next_page_url)
                if not api_dishes:
                    break
                add_dishes(api_dishes, section_title)
                emit_event(
                    on_event, "page", identifier,
                    f"Раздел «{section_title}», страница {page_number}: блюд {len(api_dishes)}, всего {len(raw_dishes)}",
                    current=len(raw_dishes), total=len(raw_dishes),
                )
                api_next = payload.get("next") if isinstance(payload, dict) else None
                if isinstance(api_next, (int, str)) and str(api_next).strip().isdigit() and int(str(api_next)) > page_number:
                    next_url = set_query_param(next_page_url, "page", str(int(str(api_next))))
                else:
                    next_url = None
            else:
                next_dom = parse_html(next_loaded.text)
                next_ext, next_num, next_api = _extract_page(next_dom, next_page_url, section_title)
                if not next_ext.dishes:
                    break
                add_dishes(next_ext.dishes, section_title)
                emit_event(
                    on_event, "page", identifier,
                    f"Раздел «{section_title}», страница {page_number}: блюд {len(next_ext.dishes)}, всего {len(raw_dishes)}",
                    current=len(raw_dishes), total=len(raw_dishes),
                )
                if reached_limit:
                    break
                if next_api:
                    next_url = next_api
                elif next_num is not None:
                    next_url = set_query_param(next_page_url, "page", str(next_num))
                else:
                    next_url = find_next_page_url(next_dom, next_page_url, page_number)

    # 4. Уточнение описаний со страниц товаров, если в карточке каталога описания не было.
    seed_host = (urlsplit(seed_url).hostname or "").lower()
    enrich_candidates = [
        dish for dish in raw_dishes
        if not dish.description
        and dish.url
        and (urlsplit(dish.url).hostname or "").lower() == seed_host
    ]
    detail_budget_hit = False
    if enrich_candidates:
        emit_event(
            on_event, "page", identifier,
            f"Уточнение описаний: 0 из {len(enrich_candidates)}",
            current=0, total=len(enrich_candidates),
        )
        for index, raw in enumerate(enrich_candidates, start=1):
            if reached_limit:
                break
            dish_key = visit_key(raw.url)
            if dish_key in visited:
                continue
            if pages_fetched >= max_pages:
                detail_budget_hit = True
                break
            visited.add(dish_key)
            try:
                detail_page = fetcher.get(raw.url)
            except WebParseError:
                continue
            pages_fetched += 1
            detail_dom = parse_html(detail_page.text)
            details = extract_product_details(detail_dom, detail_page.final_url or raw.url)
            if details.get("description"):
                raw.description = details["description"]
            if raw.weight is None and details.get("weight"):
                raw.weight = details["weight"]
            if not raw.image_url and details.get("image"):
                raw.image_url = details["image"]
            if index % 5 == 0 or index == len(enrich_candidates):
                emit_event(
                    on_event, "page", identifier,
                    f"Уточнение описаний: {index} из {len(enrich_candidates)}",
                    current=index, total=len(enrich_candidates),
                )
    if detail_budget_hit:
        warnings.append(f"Достигнут лимит страниц ({max_pages}): часть описаний не загружена")
    if budget_exhausted:
        warnings.append(f"Достигнут лимит страниц ({max_pages}): часть разделов меню не обработана")

    if not raw_dishes:
        raise WebParseError(
            f"на сайте {seed_url} не найдено блюд с ценами — возможно, меню загружается скриптами "
            "или имеет нестандартную вёрстку"
        )

    # 5. Модель VenueMenu (тот же формат, что у ВК) и скачивание фото.
    venue = Venue(
        group_id=0,
        name=venue_name,
        screen_name=web_venue_key(identifier),
        url=seed_url,
        description=venue_description or "",
        photo_url=venue_image,
        members_count=None,
    )
    venue_images_dir = (Path(images_dir) if images_dir else root / "data" / "images") / venue.screen_name

    dishes: list[Dish] = []
    photos_total = photos_downloaded = photos_failed = 0
    for dish_id, raw in enumerate(raw_dishes, start=1):
        dish = _dish_to_model(raw, dish_id, seed_url)
        if download_images:
            photos_total += len(dish.photos)
            result = download_dish_photos(
                dish,
                venue_images_dir=venue_images_dir,
                project_root=root,
                timeout=image_timeout,
                fetch_bytes=fetch_bytes,
            )
            photos_downloaded += result.downloaded
            photos_failed += result.failed
            warnings.extend(result.warnings)
        dishes.append(dish)
    if not download_images:
        photos_total = sum(len(d.photos) for d in dishes)

    albums: list[dict[str, Any]] = []
    section_counts: dict[str, int] = {}
    for dish in dishes:
        for album in dish.albums:
            section_counts[album] = section_counts.get(album, 0) + 1
    for album_id, (title, count) in enumerate(section_counts.items(), start=1):
        albums.append({"id": album_id, "title": title, "count": count})

    parsed_at = (now() if now else datetime.now(timezone.utc)).isoformat(timespec="seconds")
    menu = VenueMenu(
        venue=venue,
        dishes=dishes,
        albums=albums,
        parsed_at=parsed_at,
        api_version="",
        group_input=raw_url.strip(),
        items_total=len(dishes),
        photos_total=photos_total,
        photos_downloaded=photos_downloaded,
        photos_failed=photos_failed,
        warnings=warnings,
        source={
            "api": "web",
            "method": "html",
            "url": identifier,
            "final_url": seed_url,
            "pages_fetched": pages_fetched,
        },
    )
    done_message = f"{venue.name}: блюд {len(dishes)}, фото скачано {photos_downloaded}"
    if photos_failed:
        done_message += f", ошибок фото {photos_failed}"
    emit_event(
        on_event, "group_done", identifier, done_message,
        current=len(dishes), total=len(dishes),
    )
    return menu

"""Оркестратор этапа 1: заведения (ВК, сайты, картинки/PDF меню) → меню и отчёт о запуске."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from .config import Settings
from .groups import SourceSpec, VenueTask, parse_sources_text
from .images import FetchBytes
from .menu_file_parser import MenuFileError, parse_menu_files, venue_slug
from .menu_parser import ProgressCallback, emit_event, parse_venue, venue_key
from .models import Dish, Photo, Venue, VenueMenu
from .stage2.ai_client import AIClient
from .storage import save_menu, write_index
from .vk_client import VKAuthError, VKClient, VKError
from .web import WebFetcher, WebParseError, parse_website

log = logging.getLogger("cafeparser")

AI_NOT_CONFIGURED_MESSAGE = (
    "ИИ-шлюз не настроен: для распознавания меню с картинок/PDF заполните PLUSVIBE_BASE_URL, "
    "PLUSVIBE_TOKEN и PLUSVIBE_MODEL (или PLUSVIBE_VISION_MODEL) в .env"
)


@dataclass
class GroupResult:
    """Итог обработки одного заведения."""

    input: str
    identifier: str
    status: str  # "ok" | "error"
    venue_name: str | None = None
    screen_name: str | None = None
    menu_file: str | None = None
    dishes: int = 0
    photos_downloaded: int = 0
    photos_failed: int = 0
    warnings: int = 0
    error: str | None = None


@dataclass
class RunReport:
    results: list[GroupResult] = field(default_factory=list)

    @property
    def ok(self) -> int:
        return sum(1 for r in self.results if r.status == "ok")

    @property
    def failed(self) -> int:
        return sum(1 for r in self.results if r.status == "error")


def make_client(settings: Settings) -> VKClient:
    return VKClient(
        settings.vk_access_token,
        api_version=settings.vk_api_version,
        request_interval=settings.vk_request_interval,
        max_retries=settings.vk_max_retries,
        timeout=settings.vk_timeout,
    )


def ai_configured(settings: Settings) -> bool:
    """Задан ли ИИ-шлюз PlusVibe (провижн для распознавания меню с картинок/PDF)."""
    return bool(
        settings.plusvibe_base_url
        and settings.plusvibe_token
        and (settings.plusvibe_model or settings.plusvibe_vision_model)
    )


def _as_task(item: str | VenueTask) -> VenueTask:
    if isinstance(item, VenueTask):
        return item
    raw = str(item).strip()
    tasks = parse_sources_text(raw)
    if len(tasks) != 1:
        raise ValueError(f"Не удалось определить заведение из строки: {raw!r}")
    return tasks[0]


def _norm_title(title: Any) -> str:
    text = str(title or "").lower().replace("ё", "е")
    text = re.sub(r"[^\w]+", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def _price_key(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


def _merge_identity(dish: dict[str, Any]) -> tuple[str, float | None]:
    return _norm_title(dish.get("title")), _price_key(dish.get("price"))


def _api_of(menu: VenueMenu) -> str:
    """Тип источника меню: у ВК-меню source не заполнен (None) — это «vk»."""
    return str((menu.source or {}).get("api") or ("vk" if menu.source is None else "?"))


def _merge_menus(
    menus: list[VenueMenu],
    *,
    header_name: str | None,
    extra_warnings: list[str],
    now: datetime | None = None,
) -> VenueMenu:
    """Объединяет меню одного заведения из нескольких источников в один VenueMenu."""
    first = menus[0]
    vk_menu = next((m for m in menus if _api_of(m) == "vk"), None)
    web_menu = next((m for m in menus if _api_of(m) == "web"), None)
    base = vk_menu or web_menu or first
    screen_name = base.venue.screen_name or venue_key(base.venue)
    name = header_name or next((m.venue.name for m in menus if m.venue.name), "") or screen_name
    venue = Venue(
        group_id=base.venue.group_id if vk_menu is not None else 0,
        name=name,
        screen_name=screen_name,
        url=next((m.venue.url for m in menus if m.venue.url), ""),
        description=next((m.venue.description for m in menus if m.venue.description), ""),
        photo_url=next((m.venue.photo_url for m in menus if m.venue.photo_url), None),
        members_count=base.venue.members_count if vk_menu is not None else None,
    )

    warnings: list[str] = list(extra_warnings)
    dishes_by_key: dict[tuple[str, float | None], dict[str, Any]] = {}
    ordered: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    for menu in menus:
        data = menu.to_dict()
        sources.append(data.get("source") or {})
        api_label = (data.get("source") or {}).get("api") or "?"
        warnings.extend(f"{api_label}: {warning}" for warning in menu.warnings)
        for raw in data.get("dishes") or []:
            dish = dict(raw)
            key = _merge_identity(dish)
            existing = dishes_by_key.get(key)
            if existing is None:
                dishes_by_key[key] = dish
                ordered.append(dish)
                continue
            if not existing.get("description") and dish.get("description"):
                existing["description"] = dish["description"]
            elif dish.get("description") and len(str(dish["description"])) > len(str(existing.get("description") or "")):
                existing["description"] = dish["description"]
            if existing.get("weight") is None and dish.get("weight") is not None:
                existing["weight"] = dish["weight"]
            if existing.get("old_price") is None and dish.get("old_price") is not None:
                existing["old_price"] = dish["old_price"]
            if not existing.get("url") and dish.get("url"):
                existing["url"] = dish["url"]
            if not existing.get("category") and dish.get("category"):
                existing["category"] = dish["category"]
            photos = existing.setdefault("photos", [])
            seen_urls = {p.get("url") for p in photos if isinstance(p, dict)}
            for photo in dish.get("photos") or []:
                if isinstance(photo, dict) and photo.get("url") not in seen_urls:
                    photos.append(photo)
                    seen_urls.add(photo.get("url"))
            albums = list(existing.get("albums") or [])
            for album in dish.get("albums") or []:
                if album and album not in albums:
                    albums.append(album)
            existing["albums"] = albums
            if not existing.get("category") and albums:
                existing["category"] = albums[0]

    model_dishes: list[Dish] = []
    section_counts: dict[str, int] = {}
    for new_id, raw in enumerate(ordered, start=1):
        photos = [
            Photo(
                url=str(p.get("url") or ""),
                width=p.get("width"),
                height=p.get("height"),
                local_path=p.get("local_path"),
                downloaded=bool(p.get("downloaded")),
            )
            for p in raw.get("photos") or []
            if isinstance(p, dict)
        ]
        albums = [str(a) for a in (raw.get("albums") or []) if str(a).strip()]
        for album in albums:
            section_counts[album] = section_counts.get(album, 0) + 1
        model_dishes.append(
            Dish(
                id=new_id,
                owner_id=int(raw.get("owner_id") or 0),
                title=str(raw.get("title") or ""),
                description=str(raw.get("description") or ""),
                price=raw.get("price"),
                old_price=raw.get("old_price"),
                currency=raw.get("currency"),
                price_text=raw.get("price_text"),
                availability=str(raw.get("availability") or "available"),
                category=raw.get("category"),
                category_id=raw.get("category_id"),
                albums=albums,
                weight=raw.get("weight"),
                url=str(raw.get("url") or ""),
                photos=photos,
            )
        )
    albums_list = [
        {"id": idx, "title": title, "count": count}
        for idx, (title, count) in enumerate(section_counts.items(), start=1)
    ]
    photos_total = sum(len(d.photos) for d in model_dishes)
    photos_downloaded = sum(m.photos_downloaded for m in menus)
    photos_failed = sum(m.photos_failed for m in menus)
    parsed_at = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    return VenueMenu(
        venue=venue,
        dishes=model_dishes,
        albums=albums_list,
        parsed_at=parsed_at,
        api_version="",
        group_input=first.group_input,
        items_total=len(model_dishes),
        photos_total=photos_total,
        photos_downloaded=photos_downloaded,
        photos_failed=photos_failed,
        warnings=warnings,
        source={"api": "multi", "sources": sources},
    )


def _trim_menu(menu: VenueMenu, limit: int) -> None:
    """Ограничивает число блюд заведения и перенумеровывает id/альбомы."""
    if limit is None or len(menu.dishes) <= limit:
        return
    menu.dishes = menu.dishes[:limit]
    for index, dish in enumerate(menu.dishes, start=1):
        dish.id = index
    counts: dict[str, int] = {}
    for dish in menu.dishes:
        for album in dish.albums:
            counts[album] = counts.get(album, 0) + 1
    menu.albums = [
        {"id": idx, "title": title, "count": count}
        for idx, (title, count) in enumerate(counts.items(), start=1)
    ]
    menu.items_total = len(menu.dishes)


def run_stage1(
    settings: Settings,
    identifiers: list[str | VenueTask],
    *,
    download_images: bool = True,
    limit: int | None = None,
    on_event: ProgressCallback | None = None,
    client: VKClient | None = None,
    fetch_bytes: FetchBytes | None = None,
    web_fetcher: WebFetcher | None = None,
    ai_client: AIClient | None = None,
) -> RunReport:
    """Этап 1 целиком: парсинг всех заведений из списка и запись index.json.

    Принимает список строк (как раньше: идентификатор ВК, URL сайта или путь к файлу меню)
    или готовых VenueTask из parse_sources_text. У заведения может быть несколько источников —
    их меню объединяются в один JSON (дубли блюд склеиваются по названию и цене).
    Ошибки отдельных заведений не прерывают обработку остальных.
    Фатальные ошибки токена (VKAuthError) пробрасываются наружу.
    """
    vk_client = client
    ai_holder: dict[str, AIClient | None] = {"client": ai_client}

    def get_ai_client() -> AIClient:
        if ai_holder["client"] is None:
            if not ai_configured(settings):
                raise MenuFileError(AI_NOT_CONFIGURED_MESSAGE)
            ai_holder["client"] = AIClient.from_settings(settings)
        return ai_holder["client"]  # type: ignore[return-value]

    report = RunReport()
    total = len(identifiers)
    try:
        for index, item in enumerate(identifiers, start=1):
            raw_input = item.identifier if isinstance(item, VenueTask) else str(item).strip()
            try:
                task = _as_task(item)
            except ValueError as exc:
                message = str(exc)
                log.warning("Заведение %r пропущено: %s", raw_input, message)
                report.results.append(
                    GroupResult(input=raw_input, identifier=raw_input, status="error", error=message)
                )
                emit_event(on_event, "group_error", raw_input, message)
                continue

            identifier = task.identifier
            emit_event(on_event, "group_started", identifier, f"[{index}/{total}] Заведение «{identifier}»")

            menus: list[VenueMenu] = []
            errors: list[str] = []
            partial_warnings: list[str] = []
            menu_files = [source.value for source in task.sources if source.kind == "menu"]
            menu_done = False
            fatal: VKAuthError | None = None
            for source in task.sources:
                source_label = source.value
                try:
                    if source.kind == "vk":
                        if vk_client is None:
                            vk_client = make_client(settings)
                        menu = parse_venue(
                            vk_client,
                            source.value,
                            project_root=settings.project_root,
                            images_dir=settings.images_dir,
                            download_images=download_images,
                            max_items=limit,
                            on_event=on_event,
                            fetch_bytes=fetch_bytes,
                            image_timeout=settings.image_timeout,
                        )
                    elif source.kind == "web":
                        menu = parse_website(
                            source.value,
                            project_root=settings.project_root,
                            images_dir=settings.images_dir,
                            download_images=download_images,
                            max_items=limit,
                            on_event=on_event,
                            fetch_bytes=fetch_bytes,
                            image_timeout=settings.image_timeout,
                            web_fetcher=web_fetcher,
                            timeout=settings.web_timeout,
                            request_interval=settings.web_request_interval,
                            max_pages=settings.web_max_pages,
                        )
                    else:
                        if menu_done:
                            continue
                        menu_done = True
                        source_label = ", ".join(menu_files)
                        menu = parse_menu_files(
                            menu_files,
                            project_root=settings.project_root,
                            ai_client=get_ai_client(),
                            model=settings.plusvibe_vision_model or settings.plusvibe_model or None,
                            on_event=on_event,
                            max_items=limit,
                            max_pdf_pages=settings.menu_max_pages,
                        )
                    menus.append(menu)
                except VKAuthError as exc:
                    fatal = exc
                    break
                except (VKError, WebParseError, MenuFileError, OSError) as exc:
                    message = str(exc)
                    errors.append(f"{source_label}: {message}")
                    partial_warnings.append(f"Источник «{source_label}»: {message}")
                    log.error("Заведение %s: источник %s — ошибка: %s", identifier, source_label, message)
                    emit_event(on_event, "page", identifier, f"Ошибка источника «{source_label}»: {message}")

            if fatal is not None:
                log.error("Критическая ошибка доступа VK API: %s", fatal)
                emit_event(on_event, "fatal", identifier, str(fatal))
                raise fatal

            if not menus:
                message = "; ".join(errors) or "нет источников"
                log.error("Заведение %s: ошибка — %s", identifier, message)
                report.results.append(
                    GroupResult(input=raw_input, identifier=identifier, status="error", error=message)
                )
                emit_event(on_event, "group_error", identifier, message)
                continue

            if len(menus) == 1:
                menu = menus[0]
                if partial_warnings:
                    menu.warnings = list(partial_warnings) + list(menu.warnings)
                if task.name:
                    menu.venue.name = task.name
                    if _api_of(menu) == "ai":
                        menu.venue.screen_name = venue_slug(task.name)
            else:
                menu = _merge_menus(menus, header_name=task.name, extra_warnings=partial_warnings)

            if limit is not None:
                _trim_menu(menu, limit)

            try:
                path = save_menu(menu, settings.menus_dir)
                report.results.append(
                    GroupResult(
                        input=raw_input,
                        identifier=identifier,
                        status="ok",
                        venue_name=menu.venue.name,
                        screen_name=menu.venue.screen_name,
                        menu_file=path.name,
                        dishes=len(menu.dishes),
                        photos_downloaded=menu.photos_downloaded,
                        photos_failed=menu.photos_failed,
                        warnings=len(menu.warnings),
                    )
                )
                log.info(
                    "Заведение %s: %s — блюд %d, фото скачано %d, ошибок фото %d → %s",
                    identifier, menu.venue.name, len(menu.dishes),
                    menu.photos_downloaded, menu.photos_failed, path,
                )
                emit_event(
                    on_event, "group_finished", identifier,
                    f"{menu.venue.name}: сохранено блюд {len(menu.dishes)}, "
                    f"фото {menu.photos_downloaded} → {path.name}",
                    current=len(menu.dishes), total=len(menu.dishes),
                )
            except OSError as exc:
                message = str(exc)
                log.error("Заведение %s: ошибка записи — %s", identifier, message)
                report.results.append(
                    GroupResult(input=raw_input, identifier=identifier, status="error", error=message)
                )
                emit_event(on_event, "group_error", identifier, message)
    finally:
        try:
            write_index(settings.menus_dir)
        except OSError as exc:
            log.warning("Не удалось записать index.json: %s", exc)
    return report

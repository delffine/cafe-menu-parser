"""Парсер меню заведения: сообщество VK → список товаров «market.get» → VenueMenu."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable

from .groups import normalize_group_input
from .images import FetchBytes, dish_photos_from_item, download_dish_photos
from .models import Dish, Venue, VenueMenu
from .vk_client import VKAuthError, VKClient, VKError, VKMarketDisabledError

# Коды валют VK API → ISO-коды.
CURRENCIES = {643: "RUB", 840: "USD", 978: "EUR", 398: "KZT", 933: "BYN", 980: "UAH", 826: "GBP"}
# availability в market.get: 0 — доступен, 1 — удалён, 2 — недоступен.
AVAILABILITY = {0: "available", 1: "removed", 2: "unavailable"}


@dataclass
class ProgressEvent:
    """Событие хода выполнения — его будет отображать GUI (и печатает CLI)."""

    kind: str  # group_started | group_resolved | page | item | group_done | group_finished | group_error | fatal
    group: str
    message: str
    current: int = 0
    total: int = 0


ProgressCallback = Callable[[ProgressEvent], None]


def emit_event(
    on_event: ProgressCallback | None, kind: str, group: str, message: str,
    current: int = 0, total: int = 0,
) -> None:
    if on_event is not None:
        on_event(ProgressEvent(kind=kind, group=group, message=message, current=current, total=total))


def _to_decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def parse_price(price: Any) -> tuple[float | None, str | None, str | None, float | None]:
    """Разбирает price из market.get.

    Возвращает (price, currency, price_text, old_price) в основных единицах валюты:
    VK хранит сумму в сотых долях (25000 → 250.00).
    """
    if not isinstance(price, dict):
        return None, None, None, None
    amount = _to_decimal(price.get("amount"))
    price_value = float(amount / Decimal(100)) if amount is not None else None
    old_amount = _to_decimal(price.get("old_amount"))
    old_value = float(old_amount / Decimal(100)) if old_amount is not None and old_amount > 0 else None

    currency: str | None = None
    currency_info = price.get("currency")
    if isinstance(currency_info, dict) and currency_info.get("id") is not None:
        try:
            currency_id = int(currency_info["id"])
        except (TypeError, ValueError):
            currency_id = None
        if currency_id is not None:
            currency = CURRENCIES.get(currency_id, str(currency_id))

    text = price.get("text")
    price_text = text.strip() if isinstance(text, str) and text.strip() else None
    return price_value, currency, price_text, old_value


def availability_name(raw: Any) -> str:
    if raw is None:
        return "available"
    try:
        code = int(raw)
    except (TypeError, ValueError):
        return "unknown"
    return AVAILABILITY.get(code, "unknown")


def venue_from_group(group: dict[str, Any]) -> Venue:
    """Объект сообщества из groups.getById → Venue."""
    group_id = int(group["id"])
    screen_name = str(group.get("screen_name") or "").strip()
    name = str(group.get("name") or "").strip() or screen_name or f"club{group_id}"
    url = f"https://vk.com/{screen_name}" if screen_name else f"https://vk.com/club{group_id}"
    members = group.get("members_count")
    return Venue(
        group_id=group_id,
        name=name,
        screen_name=screen_name,
        url=url,
        description=str(group.get("description") or "").strip(),
        photo_url=group.get("photo_200") or group.get("photo_100") or group.get("photo_50"),
        members_count=int(members) if isinstance(members, (int, float)) else None,
    )


def venue_key(venue: Venue) -> str:
    """Безопасное имя файла/папки для заведения: screen_name или club<id>."""
    raw = venue.screen_name or f"club{venue.group_id}"
    key = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw).strip("._-")
    return key or f"club{venue.group_id}"


def dish_from_market_item(item: dict[str, Any], albums_map: dict[int, str] | None = None) -> Dish:
    """Товар из ответа market.get → Dish."""
    albums_map = albums_map or {}
    price, currency, price_text, old_price = parse_price(item.get("price"))

    category = item.get("category") if isinstance(item.get("category"), dict) else {}
    category_name = str(category.get("name") or "").strip() or None
    category_id: int | None = None
    # VK отдаёт {"id": 0, "name": ""}, когда категория не задана
    if category_name is not None and category.get("id") not in (None, 0, "0"):
        try:
            category_id = int(category["id"])
        except (TypeError, ValueError):
            category_id = None

    album_titles = [
        albums_map[a] for a in (item.get("albums_ids") or []) if a in albums_map and albums_map[a]
    ]

    weight_raw = item.get("weight")
    weight: int | None = None
    if weight_raw:
        try:
            weight = int(weight_raw) or None
        except (TypeError, ValueError):
            weight = None

    item_id = int(item["id"])
    owner_id = int(item.get("owner_id", 0) or 0)
    return Dish(
        id=item_id,
        owner_id=owner_id,
        title=str(item.get("title") or "").strip(),
        description=str(item.get("description") or "").strip(),
        price=price,
        old_price=old_price,
        currency=currency,
        price_text=price_text,
        availability=availability_name(item.get("availability")),
        category=category_name,
        category_id=category_id,
        albums=album_titles,
        weight=weight,
        url=f"https://vk.com/product{owner_id}_{item_id}",
        photos=dish_photos_from_item(item),
    )


def parse_venue(
    client: VKClient,
    raw_identifier: str,
    *,
    project_root: Path,
    images_dir: Path | None = None,
    download_images: bool = True,
    max_items: int | None = None,
    on_event: ProgressCallback | None = None,
    fetch_bytes: FetchBytes | None = None,
    image_timeout: float = 30.0,
    now: Callable[[], datetime] | None = None,
) -> VenueMenu:
    """Собирает полное меню одного заведения.

    Ошибки уровня группы (нет доступа, сообщество не найдено) выбрасываются наружу;
    ошибки отдельных фото и битых товаров попадают в warnings и не прерывают парсинг.
    """
    identifier = normalize_group_input(raw_identifier)
    emit_event(on_event, "group_started", identifier, f"Получение информации о сообществе «{identifier}»…")
    group = client.resolve_group(identifier)
    venue = venue_from_group(group)
    market_info = group.get("market")
    if isinstance(market_info, dict) and not market_info.get("enabled"):
        raise VKMarketDisabledError(
            15, f"в сообществе «{venue.name}» раздел «Товары» отключён или скрыт (market.enabled = 0)", "market.get"
        )
    emit_event(on_event, "group_resolved", identifier, f"{venue.name}: загрузка подборок и товаров…")

    warnings: list[str] = []
    albums: list[dict[str, Any]] = []
    albums_map: dict[int, str] = {}
    try:
        for album in client.get_market_albums(venue.owner_id):
            album_id = album.get("id")
            title = str(album.get("title") or "").strip()
            albums.append({"id": album_id, "title": title, "count": album.get("count")})
            try:
                albums_map[int(album_id)] = title
            except (TypeError, ValueError):
                pass
    except VKAuthError:
        raise
    except VKError as exc:
        warnings.append(f"Не удалось получить подборки товаров: {exc}")

    root = Path(project_root)
    venue_images_dir = (Path(images_dir) if images_dir else root / "data" / "images") / venue_key(venue)

    dishes: list[Dish] = []
    items_total = 0
    photos_total = 0
    photos_downloaded = 0
    photos_failed = 0
    reached_limit = False

    for page in client.iter_market_pages(venue.owner_id):
        items_total = max(items_total, page.total, len(dishes) + len(page.items))
        emit_event(
            on_event, "page", identifier,
            f"Получено товаров: {len(dishes)} из {items_total}",
            current=len(dishes), total=items_total,
        )
        for raw_item in page.items:
            if max_items is not None and len(dishes) >= max_items:
                reached_limit = True
                break
            try:
                dish = dish_from_market_item(raw_item, albums_map)
            except Exception as exc:  # битый товар не должен ронять всю группу
                raw_id = raw_item.get("id") if isinstance(raw_item, dict) else None
                warnings.append(f"Пропущен товар с некорректными данными (id={raw_id}): {exc}")
                continue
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
            emit_event(
                on_event, "item", identifier, f"Товар: {dish.title}",
                current=len(dishes), total=items_total,
            )
        if reached_limit:
            break

    if not download_images:
        photos_total = sum(len(d.photos) for d in dishes)

    parsed_at = (now() if now else datetime.now(timezone.utc)).isoformat(timespec="seconds")
    menu = VenueMenu(
        venue=venue,
        dishes=dishes,
        albums=albums,
        parsed_at=parsed_at,
        api_version=client.api_version,
        group_input=raw_identifier.strip(),
        items_total=max(items_total, len(dishes)),
        photos_total=photos_total,
        photos_downloaded=photos_downloaded,
        photos_failed=photos_failed,
        warnings=warnings,
    )
    done_message = f"{venue.name}: товаров {len(dishes)}, фото скачано {photos_downloaded}"
    if photos_failed:
        done_message += f", ошибок фото {photos_failed}"
    emit_event(
        on_event, "group_done", identifier, done_message,
        current=len(dishes), total=len(dishes),
    )
    return menu

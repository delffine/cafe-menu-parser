"""Модели данных: заведение, блюдо, фото и меню заведения (с сериализацией в JSON)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

SCHEMA_VERSION = 1


@dataclass
class Venue:
    """Сообщество ВКонтакте (кафе/ресторан)."""

    group_id: int
    name: str
    screen_name: str = ""
    url: str = ""
    description: str = ""
    photo_url: str | None = None
    members_count: int | None = None

    @property
    def owner_id(self) -> int:
        """owner_id для методов market.* — отрицательный id сообщества."""
        return -abs(int(self.group_id))

    def to_dict(self) -> dict[str, Any]:
        return {
            "vk_group_id": self.group_id,
            "owner_id": self.owner_id,
            "name": self.name,
            "screen_name": self.screen_name,
            "url": self.url,
            "description": self.description,
            "photo_url": self.photo_url,
            "members_count": self.members_count,
        }


@dataclass
class Photo:
    """Фотография блюда: исходный URL VK и (после скачивания) локальный путь."""

    url: str
    width: int | None = None
    height: int | None = None
    local_path: str | None = None
    downloaded: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Dish:
    """Товар из раздела «Товары» сообщества = позиция меню."""

    id: int
    owner_id: int
    title: str
    description: str = ""
    price: float | None = None
    old_price: float | None = None
    currency: str | None = None
    price_text: str | None = None
    availability: str = "available"
    category: str | None = None
    category_id: int | None = None
    albums: list[str] = field(default_factory=list)
    weight: int | None = None
    url: str = ""
    photos: list[Photo] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class VenueMenu:
    """Полное меню одного заведения — единица хранения (один JSON-файл)."""

    venue: Venue
    dishes: list[Dish]
    albums: list[dict[str, Any]]
    parsed_at: str
    api_version: str
    group_input: str
    items_total: int
    photos_total: int = 0
    photos_downloaded: int = 0
    photos_failed: int = 0
    warnings: list[str] = field(default_factory=list)
    # Описание источника данных; None — источник по умолчанию (ВК, market.get).
    source: dict[str, Any] | None = None

    def stats(self) -> dict[str, int]:
        return {
            "items_total": self.items_total,
            "items_parsed": len(self.dishes),
            "items_available": sum(1 for d in self.dishes if d.availability == "available"),
            "dishes_with_photos": sum(1 for d in self.dishes if d.photos),
            "photos_total": self.photos_total,
            "photos_downloaded": self.photos_downloaded,
            "photos_failed": self.photos_failed,
        }

    def to_dict(self) -> dict[str, Any]:
        source = self.source if self.source is not None else {
            "api": "vk",
            "method": "market.get",
            "api_version": self.api_version,
            "group_input": self.group_input,
        }
        return {
            "schema_version": SCHEMA_VERSION,
            "parsed_at": self.parsed_at,
            "source": source,
            "venue": self.venue.to_dict(),
            "albums": list(self.albums),
            "stats": self.stats(),
            "warnings": list(self.warnings),
            "dishes": [d.to_dict() for d in self.dishes],
        }

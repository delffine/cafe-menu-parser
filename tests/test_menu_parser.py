from pathlib import Path

import pytest

from cafeparser.images import ImageDownloadError
from cafeparser.menu_parser import (
    ProgressEvent,
    availability_name,
    dish_from_market_item,
    parse_price,
    parse_venue,
    venue_from_group,
    venue_key,
)
from cafeparser.models import Venue
from cafeparser.vk_client import (
    VKAccessDeniedError,
    VKClient,
    VKMarketDisabledError,
    VKMethodUnavailableError,
)
from helpers import FAKE_JPEG, FakeClock, FakeHTTP, default_routes, error_envelope, load_fixture


def make_client(http, clock=None, **kwargs):
    clock = clock or FakeClock()
    return VKClient("tok", http_get=http, sleep=clock.sleep, clock=clock.clock, **kwargs)


# ---------- цена ----------


@pytest.mark.parametrize(
    "price, expected",
    [
        (
            {"amount": "25000", "currency": {"id": 643, "name": "RUB"}, "text": "250 ₽"},
            (250.0, "RUB", "250 ₽", None),
        ),
        ({"amount": 15050, "currency": {"id": 840}}, (150.5, "USD", None, None)),
        ({"amount": "0", "currency": {"id": 643}}, (0.0, "RUB", None, None)),
        (
            {"amount": "30000", "old_amount": "36000", "currency": {"id": 643}},
            (300.0, "RUB", None, 360.0),
        ),
        ({"amount": "25000", "old_amount": "0"}, (250.0, None, None, None)),
        ({"amount": "25000", "old_amount": "25000"}, (250.0, None, None, 250.0)),
        ({"amount": "100", "currency": {"id": 999}}, (1.0, "999", None, None)),
        ({"amount": "abc"}, (None, None, None, None)),
        ({"text": "   "}, (None, None, None, None)),
        (None, (None, None, None, None)),
        ("не словарь", (None, None, None, None)),
    ],
)
def test_parse_price(price, expected):
    assert parse_price(price) == expected


# ---------- доступность ----------


@pytest.mark.parametrize(
    "raw, expected",
    [
        (0, "available"),
        (1, "removed"),
        (2, "unavailable"),
        (None, "available"),
        ("0", "available"),
        (7, "unknown"),
        ("abc", "unknown"),
    ],
)
def test_availability_name(raw, expected):
    assert availability_name(raw) == expected


# ---------- преобразование товара VK в Dish ----------


def test_dish_from_market_item_maps_all_fields():
    raw = load_fixture("market_get_page1.json")["response"]["items"][0]
    dish = dish_from_market_item(raw, {10: "Напитки", 20: "Десерты"})
    assert dish.id == 101
    assert dish.owner_id == -464371
    assert dish.title == "Латте"
    assert dish.description == "Эспрессо с подогретым молоком и лёгкой пенкой"
    assert dish.price == 250.0
    assert dish.old_price is None
    assert dish.currency == "RUB"
    assert dish.price_text == "250 ₽"
    assert dish.availability == "available"
    assert dish.category == "Кофе"
    assert dish.category_id == 1
    assert dish.albums == ["Напитки"]
    assert dish.weight == 300
    assert dish.url == "https://vk.com/product-464371_101"
    assert len(dish.photos) == 1
    p = dish.photos[0]
    assert p.url == "https://sun9.userapi.com/latte_1200.jpg"
    assert (p.width, p.height) == (1200, 800)
    assert p.local_path is None
    assert p.downloaded is False


def test_dish_from_market_item_with_discount_and_sizes_only_photo():
    raw = load_fixture("market_get_page1.json")["response"]["items"][1]
    dish = dish_from_market_item(raw, {20: "Десерты"})
    assert dish.title == "Чизкейк «Нью-Йорк»"
    assert dish.price == 320.0
    assert dish.old_price == 400.0
    assert dish.currency == "RUB"
    assert dish.category == "Десерты"
    assert dish.albums == ["Десерты"]
    assert [p.url for p in dish.photos] == ["https://sun9.userapi.com/cheesecake_800.jpg"]


def test_dish_from_market_item_uses_cover_when_no_photos_and_marks_unavailable():
    raw = load_fixture("market_get_page2.json")["response"]["items"][0]
    dish = dish_from_market_item(raw, {})
    assert dish.title == "Круассан с миндалём"
    assert dish.availability == "unavailable"
    assert dish.category is None
    assert dish.category_id is None
    assert dish.albums == []
    assert [p.url for p in dish.photos] == ["https://sun9.userapi.com/croissant_cover.jpg"]
    assert dish.weight is None  # weight=0 в VK означает «не указан»


def test_dish_from_minimal_item():
    raw = {"id": 7, "owner_id": -1, "title": "  Вода  ", "availability": 0}
    dish = dish_from_market_item(raw, None)
    assert dish.title == "Вода"
    assert dish.description == ""
    assert dish.price is None and dish.currency is None
    assert dish.category is None and dish.category_id is None
    assert dish.albums == []
    assert dish.photos == []
    assert dish.url == "https://vk.com/product-1_7"
    assert dish.weight is None


def test_dish_albums_mapping_ignores_unknown_ids():
    raw = {"id": 1, "owner_id": -2, "title": "X", "availability": 0, "albums_ids": [10, 99, 20]}
    dish = dish_from_market_item(raw, {10: "Напитки", 20: ""})
    assert dish.albums == ["Напитки"]


# ---------- сообщество ----------


def test_venue_from_group_and_key():
    group = load_fixture("groups_get_by_id.json")["response"]["groups"][0]
    venue = venue_from_group(group)
    assert venue.group_id == 464371
    assert venue.owner_id == -464371
    assert venue.name == "Surf Coffee®"
    assert venue.screen_name == "surfcoffee"
    assert venue.url == "https://vk.com/surfcoffee"
    assert venue.members_count == 20083
    assert venue.photo_url == "https://sun7-7.userapi.com/s/v1/ig2/avatar.jpg"
    assert venue.description == "Кофейня у моря: спешелти-кофе и свежая выпечка"
    assert venue_key(venue) == "surfcoffee"


def test_venue_without_screen_name_uses_club_id():
    venue = venue_from_group({"id": 5, "name": "Клуб без короткого имени"})
    assert venue.screen_name == ""
    assert venue.url == "https://vk.com/club5"
    assert venue_key(venue) == "club5"
    assert venue.photo_url is None
    assert venue.members_count is None


def test_venue_key_sanitizes_dangerous_characters():
    assert venue_key(Venue(group_id=1, name="X", screen_name="../evil name")) == "evil_name"
    assert venue_key(Venue(group_id=1, name="X", screen_name="...")) == "club1"


# ---------- parse_venue ----------


def test_parse_venue_collects_dishes_albums_and_emits_progress(tmp_path: Path):
    http = FakeHTTP(default_routes())
    client = make_client(http)
    events: list[ProgressEvent] = []

    menu = parse_venue(
        client,
        "https://vk.com/surfcoffee",
        project_root=tmp_path,
        download_images=False,
        on_event=events.append,
    )

    assert menu.venue.name == "Surf Coffee®"
    assert [d.title for d in menu.dishes] == ["Латте", "Чизкейк «Нью-Йорк»", "Круассан с миндалём"]
    assert menu.items_total == 3
    assert menu.albums == [
        {"id": 10, "title": "Напитки", "count": 2},
        {"id": 20, "title": "Десерты", "count": 1},
    ]
    assert menu.warnings == []
    assert menu.photos_total == 3
    assert menu.photos_downloaded == 0
    assert menu.photos_failed == 0
    assert all(p.local_path is None and p.downloaded is False for d in menu.dishes for p in d.photos)
    assert menu.group_input == "https://vk.com/surfcoffee"
    assert menu.api_version == "5.199"
    assert not (tmp_path / "data" / "images").exists()

    kinds = [e.kind for e in events]
    assert kinds[0] == "group_started"
    assert "group_resolved" in kinds
    assert "group_done" in kinds
    page_events = [e for e in events if e.kind == "page"]
    assert page_events and page_events[-1].total == 3
    item_events = [e for e in events if e.kind == "item"]
    assert [e.current for e in item_events] == [1, 2, 3]
    assert [e.message for e in item_events][0].endswith("Латте")


def test_parse_venue_downloads_photos_and_sets_local_paths(tmp_path: Path):
    http = FakeHTTP(default_routes())
    client = make_client(http)
    downloaded_urls = []

    def fetch(url, timeout):
        downloaded_urls.append(url)
        return FAKE_JPEG, "image/jpeg"

    menu = parse_venue(
        client,
        "surfcoffee",
        project_root=tmp_path,
        images_dir=tmp_path / "data" / "images",
        download_images=True,
        fetch_bytes=fetch,
    )

    assert menu.photos_total == 3
    assert menu.photos_downloaded == 3
    assert menu.photos_failed == 0
    assert menu.warnings == []
    assert downloaded_urls == [
        "https://sun9.userapi.com/latte_1200.jpg",
        "https://sun9.userapi.com/cheesecake_800.jpg",
        "https://sun9.userapi.com/croissant_cover.jpg",
    ]
    paths = [d.photos[0].local_path for d in menu.dishes]
    assert paths == [
        "data/images/surfcoffee/101_1.jpg",
        "data/images/surfcoffee/102_1.jpg",
        "data/images/surfcoffee/103_1.jpg",
    ]
    for rel in paths:
        assert (tmp_path / rel).read_bytes() == FAKE_JPEG
    assert all(d.photos[0].downloaded for d in menu.dishes)


def test_parse_venue_continues_when_photo_download_fails(tmp_path: Path):
    http = FakeHTTP(default_routes())
    client = make_client(http)

    def fetch(url, timeout):
        raise ImageDownloadError("HTTP 403")

    menu = parse_venue(
        client,
        "surfcoffee",
        project_root=tmp_path,
        download_images=True,
        fetch_bytes=fetch,
    )

    assert len(menu.dishes) == 3  # блюда сохранены, несмотря на ошибки фото
    assert menu.photos_total == 3
    assert menu.photos_downloaded == 0
    assert menu.photos_failed == 3
    assert len(menu.warnings) == 3
    assert all(p.downloaded is False for d in menu.dishes for p in d.photos)


def test_parse_venue_survives_albums_error(tmp_path: Path):
    routes = default_routes()
    routes["market.getAlbums"] = error_envelope(15, "Access denied")
    client = make_client(FakeHTTP(routes))

    menu = parse_venue(client, "surfcoffee", project_root=tmp_path, download_images=False)

    assert len(menu.dishes) == 3
    assert menu.albums == []
    assert menu.dishes[0].albums == []
    assert len(menu.warnings) == 1
    assert "подборк" in menu.warnings[0]


def test_parse_venue_reports_disabled_market_clearly(tmp_path: Path):
    routes = default_routes()
    routes["groups.getById"] = {
        "response": {
            "groups": [
                {
                    "id": 111,
                    "name": "Кафе без товаров",
                    "screen_name": "no_market",
                    "market": {"enabled": 0},
                }
            ]
        }
    }
    http = FakeHTTP(routes)
    client = make_client(http)

    with pytest.raises(VKMarketDisabledError) as exc_info:
        parse_venue(client, "no_market", project_root=tmp_path, download_images=False)

    assert "Кафе без товаров" in str(exc_info.value)
    assert "Товары" in str(exc_info.value)
    assert not any(m.startswith("market.") for m in http.methods())  # market.* не вызывались


def test_parse_venue_proceeds_when_market_enabled(tmp_path: Path):
    client = make_client(FakeHTTP(default_routes()))
    group = client.resolve_group("surfcoffee")
    assert group["market"]["enabled"] == 1  # фикстура соответствует реальному ответу VK
    menu = parse_venue(client, "surfcoffee", project_root=tmp_path, download_images=False)
    assert len(menu.dishes) == 3


def test_parse_venue_raises_on_service_token_error_for_market(tmp_path: Path):
    routes = default_routes()
    routes["market.getAlbums"] = error_envelope(28, "method is unavailable with service token")
    client = make_client(FakeHTTP(routes))

    with pytest.raises(VKMethodUnavailableError):
        parse_venue(client, "surfcoffee", project_root=tmp_path, download_images=False)


def test_parse_venue_raises_access_denied_on_market_get(tmp_path: Path):
    routes = default_routes()
    routes["market.get"] = error_envelope(15, "Access denied")
    client = make_client(FakeHTTP(routes))

    with pytest.raises(VKAccessDeniedError):
        parse_venue(client, "surfcoffee", project_root=tmp_path, download_images=False)


def test_parse_venue_respects_limit(tmp_path: Path):
    client = make_client(FakeHTTP(default_routes()))
    menu = parse_venue(client, "surfcoffee", project_root=tmp_path, download_images=False, max_items=2)
    assert [d.title for d in menu.dishes] == ["Латте", "Чизкейк «Нью-Йорк»"]
    assert menu.items_total == 3


def test_parse_venue_skips_broken_item_and_adds_warning(tmp_path: Path):
    routes = default_routes()
    routes["market.get"] = {
        "response": {
            "count": 2,
            "items": [
                {"title": "Без id", "owner_id": -464371, "availability": 0},  # битый товар
                {"id": 200, "owner_id": -464371, "title": "Норм", "availability": 0, "price": {"amount": "10000", "currency": {"id": 643}}},
            ],
        }
    }
    client = make_client(FakeHTTP(routes))

    menu = parse_venue(client, "surfcoffee", project_root=tmp_path, download_images=False)

    assert [d.title for d in menu.dishes] == ["Норм"]
    assert menu.dishes[0].price == 100.0
    assert len(menu.warnings) == 1
    assert "пропущен" in menu.warnings[0].lower()


def test_parse_venue_rejects_invalid_identifier(tmp_path: Path):
    client = make_client(FakeHTTP(default_routes()))
    with pytest.raises(ValueError):
        parse_venue(client, "https://example.com/nope", project_root=tmp_path, download_images=False)

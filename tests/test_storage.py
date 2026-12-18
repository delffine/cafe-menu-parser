import json
from pathlib import Path

from cafeparser.models import Dish, Photo, Venue, VenueMenu
from cafeparser.storage import (
    build_index,
    list_menu_files,
    load_json,
    menu_filename,
    save_menu,
    write_index,
)


def make_menu(name="Surf Coffee®", screen_name="surfcoffee", group_id=464371, dishes=None) -> VenueMenu:
    venue = Venue(
        group_id=group_id,
        name=name,
        screen_name=screen_name,
        url=f"https://vk.com/{screen_name}",
        description="Описание",
        photo_url="https://sun7-7.userapi.com/avatar.jpg",
        members_count=100,
    )
    if dishes is None:
        dishes = [
            Dish(
                id=101,
                owner_id=-group_id,
                title="Латте",
                description="Эспрессо с молоком",
                price=250.0,
                currency="RUB",
                price_text="250 ₽",
                availability="available",
                category="Кофе",
                category_id=1,
                albums=["Напитки"],
                weight=300,
                url=f"https://vk.com/product-{group_id}_101",
                photos=[
                    Photo(
                        url="https://sun9.userapi.com/latte.jpg",
                        width=1200,
                        height=800,
                        local_path=f"data/images/{screen_name}/101_1.jpg",
                        downloaded=True,
                    )
                ],
            ),
            Dish(id=102, owner_id=-group_id, title="Чизкейк", price=320.0, availability="removed"),
        ]
    return VenueMenu(
        venue=venue,
        dishes=dishes,
        albums=[{"id": 10, "title": "Напитки", "count": 2}],
        parsed_at="2026-01-15T10:00:00+00:00",
        api_version="5.199",
        group_input="surfcoffee",
        items_total=3,
        photos_total=1,
        photos_downloaded=1,
        photos_failed=0,
        warnings=[],
    )


def test_menu_filename():
    assert menu_filename("surfcoffee") == "surfcoffee.json"


def test_save_menu_writes_utf8_json_with_expected_schema(tmp_path: Path):
    menus_dir = tmp_path / "data" / "menus"
    path = save_menu(make_menu(), menus_dir)

    assert path == menus_dir / "surfcoffee.json"
    text = path.read_text(encoding="utf-8")
    assert "Латте" in text  # ensure_ascii=False: кириллица не экранируется
    assert "\\u041b" not in text
    assert not list(menus_dir.glob("*.tmp"))

    data = json.loads(text)
    assert data["schema_version"] == 1
    assert data["parsed_at"] == "2026-01-15T10:00:00+00:00"
    assert data["source"] == {
        "api": "vk",
        "method": "market.get",
        "api_version": "5.199",
        "group_input": "surfcoffee",
    }
    assert data["venue"] == {
        "vk_group_id": 464371,
        "owner_id": -464371,
        "name": "Surf Coffee®",
        "screen_name": "surfcoffee",
        "url": "https://vk.com/surfcoffee",
        "description": "Описание",
        "photo_url": "https://sun7-7.userapi.com/avatar.jpg",
        "members_count": 100,
    }
    assert data["albums"] == [{"id": 10, "title": "Напитки", "count": 2}]
    assert data["stats"] == {
        "items_total": 3,
        "items_parsed": 2,
        "items_available": 1,
        "dishes_with_photos": 1,
        "photos_total": 1,
        "photos_downloaded": 1,
        "photos_failed": 0,
    }
    assert data["warnings"] == []
    assert [d["title"] for d in data["dishes"]] == ["Латте", "Чизкейк"]
    first = data["dishes"][0]
    assert first["price"] == 250.0
    assert first["currency"] == "RUB"
    assert first["price_text"] == "250 ₽"
    assert first["category"] == "Кофе"
    assert first["category_id"] == 1
    assert first["albums"] == ["Напитки"]
    assert first["url"] == "https://vk.com/product-464371_101"
    assert first["photos"] == [
        {
            "url": "https://sun9.userapi.com/latte.jpg",
            "width": 1200,
            "height": 800,
            "local_path": "data/images/surfcoffee/101_1.jpg",
            "downloaded": True,
        }
    ]
    assert data["dishes"][1]["availability"] == "removed"


def test_save_menu_overwrites_atomically(tmp_path: Path):
    menus_dir = tmp_path / "menus"
    save_menu(make_menu(), menus_dir)
    path = save_menu(make_menu(dishes=[Dish(id=1, owner_id=-1, title="Новое блюдо")]), menus_dir)
    data = load_json(path)
    assert [d["title"] for d in data["dishes"]] == ["Новое блюдо"]
    assert list(menus_dir.iterdir()) == [path]


def test_save_menu_sanitizes_file_name(tmp_path: Path):
    menus_dir = tmp_path / "menus"
    path = save_menu(make_menu(screen_name="../evil"), menus_dir)
    assert path.parent == menus_dir
    assert path.name == "evil.json"


def test_list_menu_files_excludes_index(tmp_path: Path):
    menus_dir = tmp_path / "menus"
    save_menu(make_menu(screen_name="b"), menus_dir)
    save_menu(make_menu(screen_name="a"), menus_dir)
    (menus_dir / "index.json").write_text("{}", encoding="utf-8")
    (menus_dir / "notes.txt").write_text("не json", encoding="utf-8")
    assert [p.name for p in list_menu_files(menus_dir)] == ["a.json", "b.json"]
    assert list_menu_files(tmp_path / "missing") == []


def test_write_index_lists_saved_menus_sorted_by_name(tmp_path: Path):
    menus_dir = tmp_path / "menus"
    save_menu(make_menu(name="Яблоко", screen_name="yabloko"), menus_dir)
    save_menu(make_menu(name="Арбуз", screen_name="arbuz", group_id=1), menus_dir)

    index_path = write_index(menus_dir)
    assert index_path == menus_dir / "index.json"
    index = load_json(index_path)
    assert index["count"] == 2
    assert index["generated_at"]
    assert [v["name"] for v in index["venues"]] == ["Арбуз", "Яблоко"]
    first = index["venues"][0]
    assert first["file"] == "arbuz.json"
    assert first["screen_name"] == "arbuz"
    assert first["vk_group_id"] == 1
    assert first["url"] == "https://vk.com/arbuz"
    assert first["parsed_at"] == "2026-01-15T10:00:00+00:00"
    assert first["dishes"] == 2
    assert first["dishes_available"] == 1
    assert first["photos_downloaded"] == 1


def test_write_index_for_empty_dir_creates_empty_index(tmp_path: Path):
    menus_dir = tmp_path / "menus"
    index_path = write_index(menus_dir)
    assert index_path.exists()
    assert load_json(index_path)["count"] == 0
    assert load_json(index_path)["venues"] == []


def test_build_index_skips_corrupted_file(tmp_path: Path):
    menus_dir = tmp_path / "menus"
    save_menu(make_menu(screen_name="ok"), menus_dir)
    (menus_dir / "broken.json").write_text("{не json", encoding="utf-8")
    index = build_index(menus_dir)
    assert index["count"] == 1
    assert index["venues"][0]["file"] == "ok.json"

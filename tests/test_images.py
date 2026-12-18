from pathlib import Path

import pytest

from cafeparser.images import (
    ImageDownloadError,
    best_photo_from_photo_object,
    dish_photos_from_item,
    download_dish_photos,
    download_image,
    guess_extension,
)
from cafeparser.models import Dish, Photo
from helpers import FAKE_JPEG, FAKE_PNG


# ---------- расширения и выбор размера фото ----------


def test_guess_extension():
    assert guess_extension("https://sun9.userapi.com/s/v1/ig2/abc.jpg?quality=96&as=100") == ".jpg"
    assert guess_extension("https://x.test/a.JPEG") == ".jpg"
    assert guess_extension("https://x.test/a.PNG") == ".png"
    assert guess_extension("https://x.test/a.webp") == ".webp"
    assert guess_extension("https://x.test/noext") == ".jpg"
    assert guess_extension("https://x.test/a.bin") == ".jpg"


def test_best_photo_picks_largest_variant_from_sizes_and_photo_keys():
    obj = {
        "photo_50": "https://x.test/50.jpg",
        "photo_100": "https://x.test/100.jpg",
        "photo_1200": "https://x.test/1200.jpg",
        "sizes": [
            {"type": "s", "url": "https://x.test/s.jpg", "width": 75, "height": 50},
            {"type": "x", "url": "https://x.test/x.jpg", "width": 1300, "height": 900},
        ],
    }
    photo = best_photo_from_photo_object(obj)
    assert isinstance(photo, Photo)
    assert photo.url == "https://x.test/x.jpg"
    assert (photo.width, photo.height) == (1300, 900)


def test_best_photo_uses_photo_keys_when_no_sizes():
    obj = {
        "photo_50": "https://x.test/50.jpg",
        "photo_800": "https://x.test/800.jpg",
        "photo_400": "https://x.test/400.jpg",
    }
    photo = best_photo_from_photo_object(obj)
    assert photo.url == "https://x.test/800.jpg"
    assert photo.width == 800


def test_best_photo_handles_image_cover_object():
    photo = best_photo_from_photo_object(
        {"id": "101", "url": "https://x.test/cover.jpg", "width": 900, "height": 600}
    )
    assert photo.url == "https://x.test/cover.jpg"
    assert (photo.width, photo.height) == (900, 600)


def test_best_photo_returns_none_for_empty_or_invalid():
    assert best_photo_from_photo_object({}) is None
    assert best_photo_from_photo_object(None) is None
    assert best_photo_from_photo_object({"photo_50": "/relative.jpg"}) is None
    assert best_photo_from_photo_object("строка") is None


def test_dish_photos_ignores_cover_when_photos_exist_and_dedupes():
    item = {
        "photos": [
            {"sizes": [{"url": "https://x.test/a.jpg", "width": 100, "height": 100}]},
            {"sizes": [{"url": "https://x.test/a.jpg", "width": 100, "height": 100}]},
            {"sizes": [{"url": "https://x.test/b.jpg", "width": 200, "height": 200}]},
        ],
        "image": {"url": "https://x.test/cover.jpg", "width": 900, "height": 600},
        "thumb_photo": "https://x.test/thumb.jpg",
    }
    assert [p.url for p in dish_photos_from_item(item)] == [
        "https://x.test/a.jpg",
        "https://x.test/b.jpg",
    ]


def test_dish_photos_fall_back_to_image_then_thumb():
    assert [p.url for p in dish_photos_from_item({"photos": [], "image": {"url": "https://x.test/c.jpg"}})] == [
        "https://x.test/c.jpg"
    ]
    assert [p.url for p in dish_photos_from_item({"photos": [], "thumb_photo": "https://x.test/t.jpg"})] == [
        "https://x.test/t.jpg"
    ]
    assert dish_photos_from_item({}) == []


# ---------- скачивание ----------


def test_download_image_writes_valid_file(tmp_path: Path):
    calls = []

    def fetch(url, timeout):
        calls.append((url, timeout))
        return FAKE_JPEG, "image/jpeg"

    dest = tmp_path / "sub" / "pic.jpg"
    result = download_image("https://x.test/pic.jpg", dest, timeout=5.0, fetch_bytes=fetch)
    assert result == dest
    assert dest.read_bytes() == FAKE_JPEG
    assert calls == [("https://x.test/pic.jpg", 5.0)]
    assert not list(dest.parent.glob("*.part"))


def test_download_image_accepts_png_bytes_and_missing_content_type(tmp_path: Path):
    def fetch(url, timeout):
        return FAKE_PNG, None

    dest = tmp_path / "pic.png"
    download_image("https://x.test/pic.png", dest, fetch_bytes=fetch)
    assert dest.read_bytes() == FAKE_PNG


@pytest.mark.parametrize(
    "data, content_type",
    [
        (b"", "image/jpeg"),
        (b"<html>not an image</html>", "text/html"),
        (b"<html>not an image at all</html>", "image/jpeg"),
        (b"\x00\x01\x02\x03\x04\x05\x06\x07", "application/octet-stream"),
    ],
)
def test_download_image_rejects_non_image_data(tmp_path: Path, data, content_type):
    def fetch(url, timeout):
        return data, content_type

    dest = tmp_path / "bad.jpg"
    with pytest.raises(ImageDownloadError):
        download_image("https://x.test/bad.jpg", dest, fetch_bytes=fetch, max_attempts=1)
    assert not dest.exists()


def test_download_image_skips_existing_file_without_fetch(tmp_path: Path):
    dest = tmp_path / "exists.jpg"
    dest.write_bytes(FAKE_JPEG)

    def fetch(url, timeout):
        raise AssertionError("скачивание не должно вызываться для существующего файла")

    assert download_image("https://x.test/exists.jpg", dest, fetch_bytes=fetch) == dest


def test_download_image_retries_and_succeeds(tmp_path: Path):
    state = {"n": 0}
    sleeps = []

    def fetch(url, timeout):
        state["n"] += 1
        if state["n"] == 1:
            raise ImageDownloadError("timeout")
        return FAKE_JPEG, "image/jpeg"

    dest = tmp_path / "flaky.jpg"
    download_image("https://x.test/flaky.jpg", dest, fetch_bytes=fetch, sleep=sleeps.append)
    assert dest.exists()
    assert state["n"] == 2
    assert sleeps == [0.5]


def test_download_image_raises_after_all_attempts(tmp_path: Path):
    state = {"n": 0}

    def fetch(url, timeout):
        state["n"] += 1
        raise ImageDownloadError("HTTP 404")

    with pytest.raises(ImageDownloadError) as exc_info:
        download_image(
            "https://x.test/404.jpg", tmp_path / "404.jpg", fetch_bytes=fetch, max_attempts=3, sleep=lambda s: None
        )
    assert "404" in str(exc_info.value)
    assert state["n"] == 3


# ---------- скачивание фото блюда ----------


def _dish_with_photos() -> Dish:
    return Dish(
        id=101,
        owner_id=-1,
        title="Латте",
        photos=[
            Photo(url="https://x.test/a.jpg"),
            Photo(url="https://x.test/b.png"),
            Photo(url="https://x.test/c.jpg"),
        ],
    )


def test_download_dish_photos_sets_local_paths_relative_to_project_root(tmp_path: Path):
    dish = _dish_with_photos()
    images_dir = tmp_path / "data" / "images" / "surfcoffee"

    def fetch(url, timeout):
        return (FAKE_PNG if url.endswith(".png") else FAKE_JPEG), "image/jpeg"

    result = download_dish_photos(
        dish, venue_images_dir=images_dir, project_root=tmp_path, fetch_bytes=fetch
    )
    assert (result.downloaded, result.failed, result.warnings) == (3, 0, [])
    assert [p.local_path for p in dish.photos] == [
        "data/images/surfcoffee/101_1.jpg",
        "data/images/surfcoffee/101_2.png",
        "data/images/surfcoffee/101_3.jpg",
    ]
    assert all(p.downloaded for p in dish.photos)
    assert (tmp_path / dish.photos[0].local_path).read_bytes() == FAKE_JPEG
    assert (tmp_path / dish.photos[1].local_path).read_bytes() == FAKE_PNG


def test_download_dish_photos_collects_failures_without_raising(tmp_path: Path):
    dish = _dish_with_photos()

    def fetch(url, timeout):
        raise ImageDownloadError("HTTP 403")

    result = download_dish_photos(
        dish,
        venue_images_dir=tmp_path / "img",
        project_root=tmp_path,
        fetch_bytes=fetch,
        max_attempts=1,
    )
    assert (result.downloaded, result.failed) == (0, 3)
    assert len(result.warnings) == 3
    assert all("Латте" in w for w in result.warnings)
    assert all(p.downloaded is False and p.local_path is None for p in dish.photos)


def test_download_dish_photos_uses_absolute_path_if_outside_project_root(tmp_path: Path):
    project_root = tmp_path / "project"
    other_dir = tmp_path / "elsewhere" / "images"
    dish = Dish(id=5, owner_id=-1, title="X", photos=[Photo(url="https://x.test/a.jpg")])

    result = download_dish_photos(
        dish,
        venue_images_dir=other_dir,
        project_root=project_root,
        fetch_bytes=lambda url, timeout: (FAKE_JPEG, "image/jpeg"),
    )
    assert result.downloaded == 1
    local_path = Path(dish.photos[0].local_path)
    assert local_path.is_absolute()
    assert local_path.exists()

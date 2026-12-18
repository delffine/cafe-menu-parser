"""Выбор лучшего размера фото из объекта VK и скачивание изображений блюд на диск."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

import requests

from .models import Dish, Photo

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
FetchBytes = Callable[[str, float], tuple[bytes, "str | None"]]


class ImageDownloadError(Exception):
    """Не удалось скачать изображение или данные не похожи на картинку."""


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def guess_extension(url: str) -> str:
    """Расширение файла по URL картинки (по умолчанию .jpg)."""
    path = urlsplit(url).path.lower()
    ext = Path(path).suffix
    if ext in IMAGE_EXTENSIONS:
        return ".jpg" if ext == ".jpeg" else ext
    return ".jpg"


def _looks_like_image(data: bytes) -> bool:
    if len(data) < 8:
        return False
    if data[:3] == b"\xff\xd8\xff":
        return True
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return True
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return True
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return True
    return False


def default_fetch_bytes(url: str, timeout: float) -> tuple[bytes, str | None]:
    try:
        response = requests.get(
            url, timeout=timeout, headers={"User-Agent": "Mozilla/5.0 (compatible; cafe-parser/0.1)"}
        )
    except requests.RequestException as exc:
        raise ImageDownloadError(f"сетевая ошибка: {exc}") from exc
    if response.status_code != 200:
        raise ImageDownloadError(f"HTTP {response.status_code}")
    return response.content, response.headers.get("Content-Type")


def best_photo_from_photo_object(photo: Any) -> Photo | None:
    """Выбирает самый крупный вариант из объекта фото VK.

    Поддерживает три формы: массив sizes [{url, width, height}], ключи photo_50…photo_2560
    и объект обложки товара image {url, width, height}.
    """
    if not isinstance(photo, dict):
        return None
    # Кандидаты с известными шириной и высотой (sizes, обложка image) надёжнее:
    # из них выбираем по площади. Ключи photo_XXX (высота неизвестна) — запасной вариант.
    with_dims: list[tuple[int, int, int, str]] = []
    width_only: list[tuple[int, str]] = []
    url_only: list[str] = []

    def consider(url: Any, width: int | None, height: int | None) -> None:
        if not isinstance(url, str) or not url.startswith("http"):
            return
        if width and height:
            with_dims.append((width * height, width, height, url))
        elif width:
            width_only.append((width, url))
        else:
            url_only.append(url)

    if isinstance(photo.get("url"), str) and "sizes" not in photo:
        consider(photo.get("url"), _as_int(photo.get("width")), _as_int(photo.get("height")))
    for size in photo.get("sizes") or []:
        if isinstance(size, dict):
            consider(
                size.get("url") or size.get("src"),
                _as_int(size.get("width")),
                _as_int(size.get("height")),
            )
    for key, value in photo.items():
        if isinstance(key, str):
            match = re.fullmatch(r"photo_(\d+)", key)
            if match:
                consider(value, int(match.group(1)), None)

    if with_dims:
        _, width, height, url = max(with_dims)
        return Photo(url=url, width=width, height=height)
    if width_only:
        width, url = max(width_only)
        return Photo(url=url, width=width)
    if url_only:
        return Photo(url=url_only[0])
    return None


def dish_photos_from_item(item: dict[str, Any]) -> list[Photo]:
    """Фото товара (лучший размер каждого). Запасные варианты: обложка image, затем thumb_photo."""
    photos: list[Photo] = []
    seen: set[str] = set()

    def add(photo: Photo | None) -> None:
        if photo and photo.url not in seen:
            seen.add(photo.url)
            photos.append(photo)

    for raw_photo in item.get("photos") or []:
        add(best_photo_from_photo_object(raw_photo))
    if not photos:
        image = item.get("image")
        if isinstance(image, dict):
            add(best_photo_from_photo_object(image))
        elif isinstance(image, str):
            add(best_photo_from_photo_object({"url": image}))
    if not photos:
        thumb = item.get("thumb_photo")
        if isinstance(thumb, str) and thumb.startswith("http"):
            add(Photo(url=thumb))
    return photos


def download_image(
    url: str,
    dest: Path,
    *,
    timeout: float = 30.0,
    fetch_bytes: FetchBytes | None = None,
    max_attempts: int = 3,
    sleep: Callable[[float], None] = time.sleep,
) -> Path:
    """Скачивает изображение в dest (атомарно). Существующий непустой файл не перекачивается."""
    dest = Path(dest)
    if dest.is_file() and dest.stat().st_size > 0:
        return dest
    fetch = fetch_bytes or default_fetch_bytes
    dest.parent.mkdir(parents=True, exist_ok=True)
    last_error: Exception | None = None

    for attempt in range(max(1, max_attempts)):
        try:
            data, content_type = fetch(url, timeout)
            if not data:
                raise ImageDownloadError("пустой ответ")
            if (
                content_type
                and not content_type.lower().startswith("image/")
                and "octet-stream" not in content_type.lower()
            ):
                raise ImageDownloadError(f"неожиданный Content-Type: {content_type}")
            if not _looks_like_image(data):
                raise ImageDownloadError("данные не похожи на изображение")
            tmp_path = dest.with_name(dest.name + ".part")
            tmp_path.write_bytes(data)
            tmp_path.replace(dest)
            return dest
        except (ImageDownloadError, OSError) as exc:
            last_error = exc
            if attempt + 1 < max_attempts:
                sleep(0.5 * (attempt + 1))

    raise ImageDownloadError(f"не удалось скачать {url}: {last_error}")


def _relative_to_root(path: Path, project_root: Path) -> str:
    try:
        return path.resolve().relative_to(project_root.resolve()).as_posix()
    except ValueError:
        return path.resolve().as_posix()


@dataclass
class PhotoDownloadResult:
    downloaded: int = 0
    failed: int = 0
    warnings: list[str] = field(default_factory=list)


def download_dish_photos(
    dish: Dish,
    *,
    venue_images_dir: Path,
    project_root: Path,
    timeout: float = 30.0,
    fetch_bytes: FetchBytes | None = None,
    max_attempts: int = 3,
    force: bool = False,
) -> PhotoDownloadResult:
    """Скачивает все фото блюда в venue_images_dir как <id>_<номер>.<ext>.

    Ошибки отдельных фото не прерывают обработку: они попадают в warnings и счётчик failed.
    """
    result = PhotoDownloadResult()
    venue_images_dir = Path(venue_images_dir)
    for index, photo in enumerate(dish.photos, start=1):
        ext = guess_extension(photo.url)
        dest = venue_images_dir / f"{dish.id}_{index}{ext}"
        try:
            if force and dest.is_file():
                dest.unlink()
            download_image(
                photo.url, dest, timeout=timeout, fetch_bytes=fetch_bytes, max_attempts=max_attempts
            )
            photo.local_path = _relative_to_root(dest, project_root)
            photo.downloaded = True
            result.downloaded += 1
        except ImageDownloadError as exc:
            photo.downloaded = False
            result.failed += 1
            result.warnings.append(f"Товар {dish.id} «{dish.title}»: фото {index} не скачано — {exc}")
    return result

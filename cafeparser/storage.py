"""Сохранение меню в JSON (атомарная запись) и ведение сводного индекса data/menus/index.json."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .menu_parser import venue_key
from .models import VenueMenu

INDEX_FILENAME = "index.json"


def _now_iso(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")


def write_json_atomic(path: Path, payload: Any) -> Path:
    """Пишет JSON (UTF-8, без экранирования кириллицы) через временный файл + os.replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, path)
    return path


def load_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def menu_filename(key: str) -> str:
    return f"{key}.json"


def save_menu(menu: VenueMenu, menus_dir: Path) -> Path:
    """Сохраняет меню заведения в data/menus/<screen_name|clubID>.json."""
    path = Path(menus_dir) / menu_filename(venue_key(menu.venue))
    return write_json_atomic(path, menu.to_dict())


def list_menu_files(menus_dir: Path) -> list[Path]:
    menus_dir = Path(menus_dir)
    if not menus_dir.is_dir():
        return []
    return sorted(p for p in menus_dir.glob("*.json") if p.name != INDEX_FILENAME)


def load_menus(menus_dir: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Загружает все меню data/menus/*.json (кроме index.json), сортирует по названию заведения.

    Возвращает (список меню с добавленным ключом "_file" — имя файла; предупреждения о битых файлах).
    """
    menus: list[dict[str, Any]] = []
    warnings: list[str] = []
    for path in list_menu_files(menus_dir):
        try:
            data = load_json(path)
            if not isinstance(data, dict) or "dishes" not in data or "venue" not in data:
                raise ValueError("нет обязательных полей venue/dishes")
            data["_file"] = path.name
            menus.append(data)
        except (OSError, ValueError) as exc:
            warnings.append(f"{path.name}: {exc}")
    menus.sort(key=lambda m: (str(m["venue"].get("name") or "").lower(), str(m.get("_file") or "")))
    return menus, warnings


def build_index(menus_dir: Path, *, now: datetime | None = None) -> dict[str, Any]:
    """Сводка по всем сохранённым меню (для GUI и этапа 2). Битые файлы пропускаются."""
    venues: list[dict[str, Any]] = []
    for path in list_menu_files(menus_dir):
        try:
            data = load_json(path)
            venue = data.get("venue", {})
            stats = data.get("stats", {})
            venues.append(
                {
                    "file": path.name,
                    "name": venue.get("name"),
                    "screen_name": venue.get("screen_name"),
                    "vk_group_id": venue.get("vk_group_id"),
                    "url": venue.get("url"),
                    "parsed_at": data.get("parsed_at"),
                    "dishes": stats.get("items_parsed", len(data.get("dishes", []))),
                    "dishes_available": stats.get("items_available"),
                    "photos_downloaded": stats.get("photos_downloaded"),
                }
            )
        except (OSError, ValueError, AttributeError):
            continue
    venues.sort(key=lambda v: (str(v.get("name") or "").lower(), str(v.get("file") or "")))
    return {"generated_at": _now_iso(now), "count": len(venues), "venues": venues}


def write_index(menus_dir: Path, *, now: datetime | None = None) -> Path:
    menus_dir = Path(menus_dir)
    index = build_index(menus_dir, now=now)
    return write_json_atomic(menus_dir / INDEX_FILENAME, index)

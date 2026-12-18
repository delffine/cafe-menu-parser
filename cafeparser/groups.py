"""Разбор списка групп: нормализация ссылок/имён и чтение файла groups.txt."""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

VK_HOSTS = {
    "vk.com", "www.vk.com", "m.vk.com",
    "vk.ru", "www.vk.ru", "m.vk.ru",
    "vkontakte.ru", "www.vkontakte.ru", "m.vkontakte.ru",
}
# Служебные разделы VK, которые не являются сообществами.
RESERVED_SEGMENTS = {"feed", "im", "market", "groups", "friends", "search", "audio", "video", "photos", "wall"}
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")


def normalize_group_input(raw: str) -> str:
    """Приводит строку пользователя к идентификатору для groups.getById.

    Понимает: короткое имя (surfcoffee, @surfcoffee), полные ссылки
    (https://vk.com/surfcoffee, vk.com/club123, m.vk.com/name?from=search,
    vk.com/market-123, vk.com/market?gid=123), числовой id (464371 или -464371).
    """
    value = (raw or "").strip().strip("\"'")
    if not value or value.startswith("#"):
        raise ValueError(f"Пустая или закомментированная строка: {raw!r}")

    if "://" in value:
        parts = urlsplit(value)
        host = (parts.hostname or "").lower()
        if host not in VK_HOSTS:
            raise ValueError(f"Ссылка не ведёт на ВКонтакте: {raw!r}")
        path = parts.path
        query = parse_qs(parts.query)
    else:
        head, _, rest = value.partition("/")
        host = head.lower().split("?", 1)[0]
        if host in VK_HOSTS:
            path_part, _, query_string = rest.partition("?")
            path = "/" + path_part
            query = parse_qs(query_string.split("#", 1)[0])
        else:
            path, query = "", {}

    segment = next((s for s in path.split("/") if s), "")
    if segment == "market":
        gid = (query.get("gid") or [""])[0].lstrip("-")
        if gid.isdigit():
            return gid
        raise ValueError(f"Не удалось извлечь идентификатор сообщества из ссылки: {raw!r}")

    value = segment or value.lstrip("@")
    value = value.split("?", 1)[0].split("#", 1)[0].strip().strip("/")
    if value.startswith("@"):
        value = value[1:]
    if value.startswith("market-") and value[len("market-"):].isdigit():
        value = value[len("market-"):]
    if value.lstrip("-").isdigit():
        value = value.lstrip("-")
    if not value or value.lower() in RESERVED_SEGMENTS:
        raise ValueError(f"Не удалось определить сообщество из строки: {raw!r}")
    if not _IDENTIFIER_RE.match(value):
        raise ValueError(f"Некорректный идентификатор сообщества: {raw!r}")
    return value


def parse_groups_text(text: str) -> list[str]:
    """Разбирает текст со списком групп.

    Формат: по одному идентификатору в строке; допускаются пустые строки,
    комментарии (#), перечисления через запятую/точку с запятой.
    Возвращает нормализованные идентификаторы без дублей (порядок сохраняется).
    """
    identifiers: list[str] = []
    seen: set[str] = set()
    for raw_line in (text or "").lstrip("\ufeff").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if " #" in line:
            line = line.split(" #", 1)[0].strip()
        for chunk in re.split(r"[,;\s]+", line):
            if not chunk or chunk.startswith("#"):
                continue
            identifier = normalize_group_input(chunk)
            key = identifier.lower()
            if key not in seen:
                seen.add(key)
                identifiers.append(identifier)
    return identifiers

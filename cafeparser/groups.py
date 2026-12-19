"""Разбор списка заведений и источников: ВК, сайты, картинки/PDF меню (groups.txt)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit, urlunsplit

VK_HOSTS = {
    "vk.com", "www.vk.com", "m.vk.com",
    "vk.ru", "www.vk.ru", "m.vk.ru",
    "vkontakte.ru", "www.vkontakte.ru", "m.vkontakte.ru",
}
# Служебные разделы VK, которые не являются сообществами.
RESERVED_SEGMENTS = {"feed", "im", "market", "groups", "friends", "search", "audio", "video", "photos", "wall"}
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")
# Домен без схемы: na-ogne.com, www.shef-lavash.ru/products, site.test:8080/menu.
_DOMAIN_RE = re.compile(r"^(?:www\.)?(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}(?::\d{1,5})?(?:[/?#].*)?$", re.I)

# Расширения файлов меню (картинки и PDF).
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
PDF_EXTENSIONS = {".pdf"}
MENU_EXTENSIONS = IMAGE_EXTENSIONS | PDF_EXTENSIONS

# Ключи источников в строках вида «ключ = значение» (алиасы).
_SOURCE_KEY_ALIASES = {
    "vk": "vk",
    "web": "web", "site": "web", "url": "web",
    "menu": "menu", "image": "menu", "img": "menu", "pdf": "menu", "file": "menu",
}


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


def is_web_url(value: str) -> bool:
    """Строка является нормализованной ссылкой на сайт (а не идентификатором ВК)."""
    return str(value or "").strip().lower().startswith(("http://", "https://"))


def normalize_web_url(raw: str) -> str:
    """Приводит ссылку на обычный сайт к виду https://host/path?query (без фрагмента).

    Понимает ссылки со схемой (http/https) и домены без схемы (na-ogne.com/ru).
    """
    value = (raw or "").strip().strip("\"'")
    if not value or value.startswith("#"):
        raise ValueError(f"Пустая или закомментированная строка: {raw!r}")
    if "://" not in value:
        value = "https://" + value
    parts = urlsplit(value)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"Неподдерживаемая ссылка на сайт: {raw!r}")
    host = (parts.hostname or "").lower()
    if not host or "." not in host or any(ch.isspace() for ch in host):
        raise ValueError(f"Некорректный адрес сайта: {raw!r}")
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"Некорректный порт в ссылке: {raw!r}") from exc
    netloc = host + (f":{port}" if port else "")
    path = parts.path or "/"
    return urlunsplit((scheme, netloc, path, parts.query, ""))


def classify_input(raw: str) -> tuple[str, str]:
    """Определяет источник заведения из строки списка: ("vk", идентификатор) или ("web", URL).

    Ссылки http(s) на не-ВК хосты и домены без схемы считаются сайтами; всё остальное
    разбирается как сообщество ВКонтакте (короткое имя, @имя, id, ссылка ВК).
    """
    value = (raw or "").strip().strip("\"'")
    if not value or value.startswith("#"):
        raise ValueError(f"Пустая или закомментированная строка: {raw!r}")
    if "://" in value:
        parts = urlsplit(value)
        host = (parts.hostname or "").lower()
        if parts.scheme.lower() in ("http", "https") and host not in VK_HOSTS:
            return "web", normalize_web_url(value)
        return "vk", normalize_group_input(value)
    head_host = re.split(r"[/?#]", value, maxsplit=1)[0].split(":", maxsplit=1)[0].lower()
    if head_host in VK_HOSTS:
        return "vk", normalize_group_input(value)
    if _DOMAIN_RE.match(value):
        return "web", normalize_web_url(value)
    return "vk", normalize_group_input(value)


def normalize_menu_value(raw: str) -> str:
    """Приводит значение «меню» к пути файла (относительному или абсолютному) либо URL.

    Поддерживаются картинки (jpg, png, webp, gif, bmp, tif) и PDF; можно указать
    локальный путь (в т. ч. с пробелами в кавычках) или ссылку http(s).
    """
    value = (raw or "").strip().strip("\"'")
    if not value or value.startswith("#"):
        raise ValueError(f"Пустая или закомментированная строка: {raw!r}")
    if value.lower().startswith(("http://", "https://")):
        url = normalize_web_url(value)
        ext = _path_extension(urlsplit(url).path)
        if ext not in MENU_EXTENSIONS:
            raise ValueError(f"Неподдерживаемый файл меню в ссылке: {raw!r} (нужны картинка или PDF)")
        return url
    path = value.replace("\\", "/")
    ext = _path_extension(path)
    if ext not in MENU_EXTENSIONS:
        raise ValueError(
            f"Неподдерживаемый файл меню: {raw!r} (поддерживаются картинки jpg/png/webp/gif/bmp/tif и PDF)"
        )
    return path


def _path_extension(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    if "." not in name:
        return ""
    return ("." + name.rsplit(".", 1)[-1]).lower()


@dataclass(frozen=True)
class SourceSpec:
    """Один источник меню заведения: сообщество ВК, сайт или файл меню (картинка/PDF)."""

    kind: str  # "vk" | "web" | "menu"
    value: str
    raw: str = ""


@dataclass
class VenueTask:
    """Задание на парсинг одного заведения: имя (из заголовка [..]) и его источники."""

    name: str | None = None
    sources: list[SourceSpec] = field(default_factory=list)

    @property
    def identifier(self) -> str:
        if self.name:
            return self.name
        return self.sources[0].value if self.sources else ""

    def has_kind(self, kind: str) -> bool:
        return any(source.kind == kind for source in self.sources)


def _source_from_key(kind: str, value: str, raw: str) -> SourceSpec:
    if kind == "vk":
        return SourceSpec("vk", normalize_group_input(value), raw)
    if kind == "web":
        candidate = value.strip().strip("\"'")
        host = ""
        if "://" in candidate:
            host = (urlsplit(candidate).hostname or "").lower()
        elif candidate:
            host = candidate.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].split(":", 1)[0].lower()
        if host in VK_HOSTS:
            raise ValueError(f"Для сообщества ВКонтакте используйте «vk = ...», а не «web»: {raw!r}")
        return SourceSpec("web", normalize_web_url(value), raw)
    return SourceSpec("menu", normalize_menu_value(value), raw)


def _source_from_bare(value: str) -> SourceSpec:
    candidate = value.strip().strip("\"'")
    ext = _path_extension(candidate.split("?", 1)[0].split("#", 1)[0]) if not candidate.lower().startswith(
        ("http://", "https://")
    ) else _path_extension(urlsplit(candidate).path)
    if ext in MENU_EXTENSIONS:
        return SourceSpec("menu", normalize_menu_value(value), value)
    kind, normalized = classify_input(value)
    return SourceSpec(kind, normalized, value)


def parse_sources_text(text: str) -> list[VenueTask]:
    """Разбирает файл источников (groups.txt) на задания по заведениям.

    Формат:
      - обычные строки (как раньше) — каждая строка отдельное заведение:
        идентификатор/ссылка ВК, адрес сайта или путь к картинке/PDF меню;
      - заголовок «[Название заведения]» открывает секцию: все следующие строки
        до следующего заголовка относятся к одному заведению; одно заведение может
        иметь несколько источников: «vk = ...», «web = ...» (site/url), «menu = ...»
        (image/pdf/file; строк может быть несколько) или строки без ключа —
        тип определяется автоматически;
      - пустые строки и комментарии «#» игнорируются, « #» — комментарий в конце строки.
    """
    tasks: list[VenueTask] = []
    by_name: dict[str, VenueTask] = {}
    current: VenueTask | None = None

    def append_sources(task: VenueTask, raw_entry: str) -> None:
        entry = raw_entry.strip()
        if not entry:
            return
        key_match = re.match(r"^([A-Za-zА-Яа-яЁё_]+)\s*([:=])\s*(.+)$", entry)
        if (
            key_match
            and not entry.lower().startswith(("http://", "https://", "ftp://"))
            and not re.match(r"^[A-Za-z]:[\\/]", entry)
        ):
            key = key_match.group(1).lower()
            separator = key_match.group(2)
            value = key_match.group(3).strip()
            if key in _SOURCE_KEY_ALIASES:
                source = _source_from_key(_SOURCE_KEY_ALIASES[key], value, entry)
                _add_unique_source(task, source)
                return
            if separator == "=":
                allowed = ", ".join(sorted(set(_SOURCE_KEY_ALIASES.values()) | {"site", "url", "image", "pdf", "file"}))
                raise ValueError(f"Неизвестный ключ источника «{key_match.group(1)}» в строке {entry!r}; допустимые: {allowed}")
        # Строка без ключа: путь к файлу меню (возможно, с пробелами/в кавычках) или перечисление.
        if _looks_like_menu_path(entry):
            _add_unique_source(task, _source_from_bare(entry))
            return
        for chunk in re.split(r"[,;\s]+", entry):
            chunk = chunk.strip()
            if not chunk or chunk.startswith("#"):
                continue
            _add_unique_source(task, _source_from_bare(chunk))

    def _add_unique_source(task: VenueTask, source: SourceSpec) -> None:
        key = (source.kind, source.value.lower())
        if any((existing.kind, existing.value.lower()) == key for existing in task.sources):
            return
        task.sources.append(source)

    def _looks_like_menu_path(entry: str) -> bool:
        candidate = entry.strip().strip("\"'")
        if candidate.lower().startswith(("http://", "https://")):
            return _path_extension(urlsplit(candidate).path) in MENU_EXTENSIONS
        return _path_extension(candidate) in MENU_EXTENSIONS

    for raw_line in (text or "").lstrip("\ufeff").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if " #" in line:
            line = line.split(" #", 1)[0].strip()
        if not line:
            continue
        if line.startswith("["):
            if not line.endswith("]"):
                raise ValueError(f"Незакрытый заголовок секции: {raw_line.strip()!r}")
            name = line[1:-1].strip()
            if not name:
                raise ValueError("Пустое название заведения в заголовке секции «[...]»")
            existing = by_name.get(name.lower())
            if existing is None:
                existing = VenueTask(name=name)
                by_name[name.lower()] = existing
                tasks.append(existing)
            current = existing
            continue
        if current is None:
            # Вне секции: каждая строка — самостоятельное заведение (совместимость со старым форматом).
            entries = [line] if _looks_like_menu_path(line) else re.split(r"[,;\s]+", line)
            for entry in entries:
                entry = entry.strip()
                if not entry or entry.startswith("#"):
                    continue
                task = VenueTask()
                _add_unique_source(task, _source_from_bare(entry))
                tasks.append(task)
        else:
            append_sources(current, line)

    for task in tasks:
        if not task.sources:
            label = f"«{task.name}»" if task.name else "заведение"
            raise ValueError(f"Секция {label} не содержит источников (vk/web/menu)")
    return tasks


def parse_groups_text(text: str) -> list[str]:
    """Разбирает текст со списком заведений в плоский список значений источников.

    Совместимость со старым API: возвращает нормализованные идентификаторы ВК,
    URL сайтов и пути файлов меню без дублей (порядок сохраняется).
    """
    values: list[str] = []
    seen: set[tuple[str, str]] = set()
    for task in parse_sources_text(text):
        for source in task.sources:
            key = (source.kind, source.value.lower())
            if key not in seen:
                seen.add(key)
                values.append(source.value)
    return values

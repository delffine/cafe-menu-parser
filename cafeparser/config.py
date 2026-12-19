"""Загрузка настроек проекта из файла .env и переменных окружения.

Приоритет: переменные окружения > файл .env > значения по умолчанию.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path


class ConfigError(Exception):
    """Ошибка конфигурации проекта (нет токена, неверный список групп и т. п.)."""


TOKEN_HINT = (
    "Как исправить:\n"
    "  1. Получите пользовательский токен ВКонтакте с правом «Товары» (market):\n"
    "     например, через https://vkhost.github.io (приложение VK Admin, права: market)\n"
    "     или в своём приложении VK ID.\n"
    "  2. Добавьте его в .env строкой VK_USER_TOKEN=... (или замените VK_TOKEN).\n"
    "  3. Повторите запуск."
)


def app_root() -> Path:
    """Корень проекта: папка рядом с .exe для собранного приложения, иначе корень репозитория."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def load_env_file(path: Path) -> dict[str, str]:
    """Читает .env: строки KEY=VALUE, допускаются кавычки, «export», комментарии и пустые строки."""
    values: dict[str, str] = {}
    path = Path(path)
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        if key:
            values[key] = value
    return values


def _to_float(raw: str, default: float) -> float:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def _to_int(raw: str, default: int) -> int:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class Settings:
    """Настройки приложения. Пути к данным вычисляются от корня проекта."""

    project_root: Path
    vk_token: str = ""
    vk_user_token: str = ""
    vk_api_version: str = "5.199"
    vk_request_interval: float = 0.34
    vk_max_retries: int = 4
    vk_timeout: float = 30.0
    image_timeout: float = 30.0
    web_timeout: float = 30.0
    web_request_interval: float = 0.2
    web_max_pages: int = 120
    menu_max_pages: int = 30
    plusvibe_base_url: str = ""
    plusvibe_token: str = ""
    plusvibe_model: str = ""
    plusvibe_vision_model: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "project_root", Path(self.project_root))

    @property
    def data_dir(self) -> Path:
        return self.project_root / "data"

    @property
    def menus_dir(self) -> Path:
        return self.data_dir / "menus"

    @property
    def images_dir(self) -> Path:
        return self.data_dir / "images"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def reports_dir(self) -> Path:
        return self.data_dir / "reports"

    @property
    def groups_file(self) -> Path:
        return self.project_root / "groups.txt"

    @property
    def vk_access_token(self) -> str:
        """Пользовательский токен приоритетнее: сервисный ключ не имеет доступа к market.get."""
        return self.vk_user_token or self.vk_token


def load_settings(
    project_root: Path | str | None = None,
    environ: dict[str, str] | None = None,
) -> Settings:
    root = Path(project_root) if project_root is not None else app_root()
    file_values = load_env_file(root / ".env")
    env = os.environ if environ is None else environ

    def get(key: str, default: str = "") -> str:
        return (env.get(key) or file_values.get(key) or default).strip()

    return Settings(
        project_root=root,
        vk_token=get("VK_TOKEN"),
        vk_user_token=get("VK_USER_TOKEN"),
        vk_api_version=get("VK_API_VERSION", "5.199"),
        vk_request_interval=_to_float(get("VK_REQUEST_INTERVAL", "0.34"), 0.34),
        vk_max_retries=_to_int(get("VK_MAX_RETRIES", "4"), 4),
        vk_timeout=_to_float(get("VK_TIMEOUT", "30"), 30.0),
        image_timeout=_to_float(get("IMAGE_TIMEOUT", "30"), 30.0),
        web_timeout=_to_float(get("WEB_TIMEOUT", "30"), 30.0),
        web_request_interval=_to_float(get("WEB_REQUEST_INTERVAL", "0.2"), 0.2),
        web_max_pages=_to_int(get("WEB_MAX_PAGES", "120"), 120),
        menu_max_pages=_to_int(get("MENU_MAX_PAGES", "30"), 30),
        plusvibe_base_url=get("PLUSVIBE_BASE_URL"),
        plusvibe_token=get("PLUSVIBE_TOKEN"),
        plusvibe_model=get("PLUSVIBE_MODEL"),
        plusvibe_vision_model=get("PLUSVIBE_VISION_MODEL"),
    )


def require_vk_token(settings: Settings) -> str:
    """Возвращает токен доступа VK или выбрасывает ConfigError с подсказкой."""
    token = settings.vk_access_token
    if not token:
        raise ConfigError(
            "не задан токен ВКонтакте. Добавьте в .env строку VK_USER_TOKEN=... "
            "(пользовательский токен с правом «Товары»/market) или VK_TOKEN=..."
        )
    return token

"""HTTP-клиент VK API: вызовы методов, ограничение частоты, повторы, понятные ошибки."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Iterator

import requests

API_BASE = "https://api.vk.com/method/"

# Коды ошибок VK API, при которых имеет смысл повторить запрос.
RETRYABLE_ERROR_CODES = frozenset({6, 9, 10, 29})
# Коды, означающие проблемы с токеном: продолжать работу бессмысленно.
FATAL_AUTH_ERROR_CODES = frozenset({5, 28})


class VKError(Exception):
    """Ошибка VK API или сетевого транспорта."""

    def __init__(self, code: int | None, message: str, method: str | None = None):
        self.code = code
        self.method = method
        self.api_message = message
        prefix = f"VK API {method}: " if method else "VK API: "
        text = f"{prefix}{message}"
        if code is not None:
            text += f" (код {code})"
        super().__init__(text)


class VKTransportError(VKError):
    """Сетевая ошибка или некорректный HTTP-ответ."""

    def __init__(self, message: str, *, retryable: bool = True):
        self.retryable = retryable
        super().__init__(None, message)


class VKAuthError(VKError):
    """Проблема с токеном доступа — работу нужно остановить."""


class VKMethodUnavailableError(VKAuthError):
    """Метод недоступен для данного типа токена (обычно сервисный ключ и market.*)."""


class VKAccessDeniedError(VKError):
    """Нет доступа к сообществу или к его товарам."""


class VKNotFoundError(VKError):
    """Сообщество не найдено или параметры запроса некорректны."""


class VKMarketDisabledError(VKError):
    """Раздел «Товары» в сообществе отключён или скрыт (market.enabled = 0)."""


HttpGet = Callable[[str, dict[str, Any], float], dict[str, Any]]


def default_http_get(url: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
    """GET-запрос к VK API через requests. Возвращает разобранный JSON-конверт."""
    try:
        response = requests.get(url, params=params, timeout=timeout)
    except requests.RequestException as exc:
        raise VKTransportError(f"Сетевая ошибка: {exc}", retryable=True) from exc
    if response.status_code >= 500 or response.status_code == 429:
        raise VKTransportError(f"HTTP {response.status_code}", retryable=True)
    if response.status_code >= 400:
        raise VKTransportError(f"HTTP {response.status_code}", retryable=False)
    try:
        return response.json()
    except ValueError as exc:
        raise VKTransportError("Ответ VK API не является JSON", retryable=True) from exc


@dataclass
class MarketPage:
    """Одна страница ответа market.get."""

    items: list[dict[str, Any]]
    total: int
    offset: int


class VKClient:
    """Клиент VK API с ограничением частоты запросов и повторами при временных сбоях."""

    def __init__(
        self,
        token: str,
        *,
        api_version: str = "5.199",
        request_interval: float = 0.34,
        max_retries: int = 4,
        timeout: float = 30.0,
        backoff_base: float = 1.0,
        http_get: HttpGet | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        api_base: str = API_BASE,
    ):
        if not token:
            raise ValueError("Не задан токен доступа VK")
        self._token = token
        self.api_version = api_version
        self.request_interval = max(0.0, float(request_interval))
        self.max_retries = max(0, int(max_retries))
        self.timeout = timeout
        self.backoff_base = backoff_base
        self._http_get = http_get or default_http_get
        self._sleep = sleep
        self._clock = clock
        self._api_base = api_base
        self._last_request_at: float | None = None

    # ------------------------------------------------------------------ низкий уровень

    def _throttle(self) -> None:
        """Не позволяет слать запросы чаще, чем раз в request_interval секунд."""
        now = self._clock()
        if self._last_request_at is not None and self.request_interval > 0:
            wait = self.request_interval - (now - self._last_request_at)
            if wait > 0:
                self._sleep(wait)
                now = self._clock()
        self._last_request_at = now

    @staticmethod
    def _make_error(code: int, api_message: str, method: str) -> VKError:
        if code == 5:
            return VKAuthError(code, f"недействительный токен доступа ({api_message})", method)
        if code == 28:
            return VKMethodUnavailableError(
                code,
                f"метод {method} недоступен для сервисного ключа доступа. "
                "Для чтения товаров нужен пользовательский токен ВК с правом «Товары» (market) — "
                "укажите его в .env как VK_USER_TOKEN",
                method,
            )
        if code == 27:
            return VKMethodUnavailableError(
                code,
                f"метод {method} недоступен для ключа сообщества (group auth). "
                "Для чтения товаров нужен пользовательский токен ВК с правом «Товары» (market) — "
                "укажите его в .env как VK_USER_TOKEN",
                method,
            )
        if code in (15, 18, 30, 203):
            return VKAccessDeniedError(code, api_message, method)
        if code in (100, 113):
            return VKNotFoundError(code, api_message, method)
        return VKError(code, api_message, method)

    def call(self, method: str, params: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        """Вызывает метод VK API и возвращает поле response (с повторами при сбоях)."""
        request_params: dict[str, Any] = dict(params or {})
        request_params.update(kwargs)
        request_params["access_token"] = self._token
        request_params["v"] = self.api_version
        url = self._api_base + method
        last_error: VKError | None = None

        for attempt in range(self.max_retries + 1):
            self._throttle()
            try:
                envelope = self._http_get(url, request_params, self.timeout)
            except VKTransportError as exc:
                last_error = exc
                if exc.retryable and attempt < self.max_retries:
                    self._sleep(self.backoff_base * (2 ** attempt))
                    continue
                raise

            if isinstance(envelope, dict) and envelope.get("error"):
                err = envelope["error"]
                code = int(err.get("error_code", 0) or 0)
                api_message = str(err.get("error_msg", "неизвестная ошибка"))
                if code in RETRYABLE_ERROR_CODES and attempt < self.max_retries:
                    last_error = self._make_error(code, api_message, method)
                    self._sleep(self.backoff_base * (2 ** attempt))
                    continue
                raise self._make_error(code, api_message, method)

            if not isinstance(envelope, dict):
                raise VKError(None, "Неожиданный формат ответа VK API", method)
            return envelope.get("response")

        assert last_error is not None
        raise last_error

    # ------------------------------------------------------------------ методы VK

    def resolve_group(self, identifier: str) -> dict[str, Any]:
        """Возвращает объект сообщества по короткому имени, id или «club123»."""
        response = self.call(
            "groups.getById",
            {"group_id": identifier, "fields": "description,members_count,market"},
        )
        groups = response.get("groups") if isinstance(response, dict) else response
        if not groups:
            raise VKNotFoundError(100, f"сообщество «{identifier}» не найдено", "groups.getById")
        return groups[0]

    def get_market_albums(self, owner_id: int, *, page_size: int = 100) -> list[dict[str, Any]]:
        """Возвращает все подборки товаров (альбомы) сообщества."""
        albums: list[dict[str, Any]] = []
        offset = 0
        while True:
            response = self.call(
                "market.getAlbums",
                {"owner_id": owner_id, "count": page_size, "offset": offset},
            )
            if isinstance(response, dict):
                items = list(response.get("items", []) or [])
                total = int(response.get("count", 0) or 0)
            else:
                items = list(response or [])
                total = len(items)
            albums.extend(items)
            offset += len(items)
            if not items or offset >= total:
                break
        return albums

    def iter_market_pages(self, owner_id: int, *, page_size: int = 100) -> Iterator[MarketPage]:
        """Постранично обходит все товары сообщества (market.get)."""
        offset = 0
        while True:
            response = self.call(
                "market.get",
                {"owner_id": owner_id, "count": page_size, "offset": offset, "extended": 1},
            )
            response = response or {}
            items = list(response.get("items", []) or [])
            total = int(response.get("count", 0) or 0)
            yield MarketPage(items=items, total=total, offset=offset)
            offset += len(items)
            if not items or offset >= total:
                break

    def iter_market_items(self, owner_id: int, *, page_size: int = 100) -> Iterator[dict[str, Any]]:
        """Все товары сообщества одним потоком."""
        for page in self.iter_market_pages(owner_id, page_size=page_size):
            yield from page.items

"""Клиент ИИ-шлюза PlusVibe (OpenAI-совместимый API /v1/chat/completions)."""
from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable

import requests

from ..config import Settings

PostFunc = Callable[[str, dict[str, str], dict[str, Any], float], "tuple[int, str]"]
RETRYABLE_HTTP = frozenset({429, 500, 502, 503, 504})
MAX_TOKENS_CAP = 16000


class AIError(Exception):
    """Ошибка обращения к ИИ-шлюзу или некорректный ответ модели."""


@dataclass
class AIUsage:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


def _requests_post(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float):
    try:
        response = requests.post(url, headers=headers, json=payload, timeout=timeout)
        return response.status_code, response.text
    except requests.RequestException as exc:
        raise AIError(f"сетевая ошибка: {exc}") from exc


def parse_json_response(text: str) -> Any:
    """Достаёт JSON из ответа модели: чистый JSON, ```json … ``` или текст с JSON внутри."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("пустой ответ")
    value = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", value, re.S | re.I)
    if fence:
        value = fence.group(1).strip()
    try:
        return json.loads(value)
    except ValueError:
        pass
    starts = [i for i in (value.find("{"), value.find("[")) if i != -1]
    if starts:
        start = min(starts)
        end = max(value.rfind("}"), value.rfind("]"))
        if end > start:
            return json.loads(value[start:end + 1])
    raise ValueError(f"в ответе нет JSON: {value[:200]!r}")


class AIClient:
    """Обёртка над OpenAI-совместимым шлюзом: повторы, учёт токенов, разумные лимиты."""

    def __init__(
        self,
        base_url: str,
        token: str,
        model: str,
        *,
        timeout: float = 300.0,
        max_retries: int = 2,
        backoff: float = 2.0,
        post: PostFunc | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.base_url = (base_url or "").rstrip("/")
        self.token = token
        self.model = model
        self.timeout = timeout
        self.max_retries = max(0, int(max_retries))
        self.backoff = backoff
        self._post = post or _requests_post
        self._sleep = sleep
        self.usage = AIUsage()

    @classmethod
    def from_settings(cls, settings: Settings) -> "AIClient":
        return cls(settings.plusvibe_base_url, settings.plusvibe_token, settings.plusvibe_model)

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 4000,
        json_mode: bool = False,
    ) -> str:
        """Отправляет запрос и возвращает текст ответа модели (content)."""
        url = self.base_url + "/v1/chat/completions"
        headers = {"Authorization": "Bearer " + self.token, "Content-Type": "application/json"}
        payload: dict[str, Any] = {
            "model": model or self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        attempts = self.max_retries + 1
        last = ""
        for attempt in range(attempts):
            has_next = attempt < attempts - 1
            try:
                status, text = self._post(url, headers, payload, self.timeout)
            except AIError as exc:
                last = str(exc)
                if has_next:
                    self._sleep(self.backoff * (attempt + 1))
                    continue
                raise AIError(f"ИИ-шлюз недоступен: {last}") from exc

            if status == 200:
                try:
                    data = json.loads(text)
                    choice = data["choices"][0]
                    message = choice.get("message") or {}
                    content = (message.get("content") or "").strip()
                except (ValueError, KeyError, IndexError, TypeError) as exc:
                    last = f"неожиданный ответ шлюза: {str(text)[:200]}"
                    if has_next:
                        self._sleep(self.backoff * (attempt + 1))
                        continue
                    raise AIError(last) from exc

                usage = data.get("usage") or {}
                self.usage.calls += 1
                self.usage.prompt_tokens += int(usage.get("prompt_tokens") or 0)
                self.usage.completion_tokens += int(usage.get("completion_tokens") or 0)

                if content:
                    return content
                last = f"пустой ответ модели (finish_reason={choice.get('finish_reason')})"
                if has_next:
                    payload = dict(payload)
                    payload["max_tokens"] = min(MAX_TOKENS_CAP, int(payload.get("max_tokens", 4000)) * 2)
                    self._sleep(self.backoff * (attempt + 1))
                    continue
                raise AIError(last)

            if status in RETRYABLE_HTTP:
                last = f"HTTP {status}: {str(text)[:200]}"
                if has_next:
                    self._sleep(self.backoff * (attempt + 1))
                    continue
                raise AIError(f"ИИ-шлюз вернул ошибку: {last}")
            raise AIError(f"ИИ-шлюз отклонил запрос: HTTP {status}: {str(text)[:300]}")

        raise AIError(f"ИИ-шлюз не ответил: {last}")

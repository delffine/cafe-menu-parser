"""Тесты клиента ИИ-шлюза PlusVibe (без сети: подменяем HTTP-транспорт)."""
import json

import pytest

from cafeparser.stage2.ai_client import (
    AIClient,
    AIError,
    AIUsage,
    parse_json_response,
)


class FakePost:
    """Подмена HTTP POST: возвращает заранее заданные (status, body) по очереди."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, headers, payload, timeout):
        self.calls.append({"url": url, "headers": headers, "payload": payload, "timeout": timeout})
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, Exception):
            raise item
        return item


def ok_body(content: str, prompt_tokens: int = 10, completion_tokens: int = 5) -> tuple[int, str]:
    return 200, json.dumps(
        {
            "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
        },
        ensure_ascii=False,
    )


def make_client(post, **kwargs):
    sleeps = []
    client = AIClient(
        "https://gw.test/", "secret-token", "test-model", post=post, sleep=sleeps.append, **kwargs
    )
    return client, sleeps


def test_chat_sends_request_and_returns_content():
    post = FakePost([ok_body('{"ok": true}')])
    client, _ = make_client(post)

    content = client.chat([{"role": "user", "content": "привет"}], json_mode=True, max_tokens=1234)

    assert content == '{"ok": true}'
    call = post.calls[0]
    assert call["url"] == "https://gw.test/v1/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer secret-token"
    assert call["payload"]["model"] == "test-model"
    assert call["payload"]["max_tokens"] == 1234
    assert call["payload"]["response_format"] == {"type": "json_object"}
    assert call["payload"]["messages"] == [{"role": "user", "content": "привет"}]
    assert client.usage == AIUsage(calls=1, prompt_tokens=10, completion_tokens=5)


def test_chat_without_json_mode_has_no_response_format():
    post = FakePost([ok_body("просто текст")])
    client, _ = make_client(post)
    assert client.chat([{"role": "user", "content": "x"}]) == "просто текст"
    assert "response_format" not in post.calls[0]["payload"]


def test_base_url_trailing_slash_is_normalized():
    post = FakePost([ok_body("x")])
    client, _ = make_client(post)
    assert client.base_url == "https://gw.test"


def test_retries_on_429_then_succeeds():
    post = FakePost([(429, "rate limit"), ok_body("готово")])
    client, sleeps = make_client(post, backoff=1.0, max_retries=3)
    assert client.chat([{"role": "user", "content": "x"}]) == "готово"
    assert len(post.calls) == 2
    assert sleeps == [1.0]


def test_retries_on_network_error_then_succeeds():
    post = FakePost([AIError("timeout"), ok_body("ok")])
    client, sleeps = make_client(post, backoff=1.0)
    assert client.chat([{"role": "user", "content": "x"}]) == "ok"
    assert sleeps == [1.0]


def test_retries_exhausted_raises_ai_error():
    post = FakePost([(503, "unavailable")])
    client, sleeps = make_client(post, backoff=1.0, max_retries=2)
    with pytest.raises(AIError) as exc_info:
        client.chat([{"role": "user", "content": "x"}])
    assert "503" in str(exc_info.value)
    assert len(post.calls) == 3  # 1 + 2 повтора
    assert sleeps == [1.0, 2.0]


def test_http_400_is_not_retried():
    post = FakePost([(400, '{"error": "bad model"}')])
    client, sleeps = make_client(post)
    with pytest.raises(AIError) as exc_info:
        client.chat([{"role": "user", "content": "x"}])
    assert "400" in str(exc_info.value)
    assert len(post.calls) == 1
    assert sleeps == []


def test_empty_content_with_length_finish_retries_with_bigger_budget():
    empty = (
        200,
        json.dumps(
            {
                "choices": [{"message": {"content": "", "reasoning_content": "думал..."}, "finish_reason": "length"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 4000},
            }
        ),
    )
    post = FakePost([empty, ok_body("ответ", prompt_tokens=5, completion_tokens=100)])
    client, sleeps = make_client(post, backoff=1.0, max_retries=2)
    assert client.chat([{"role": "user", "content": "x"}], max_tokens=4000) == "ответ"
    assert post.calls[0]["payload"]["max_tokens"] == 4000
    assert post.calls[1]["payload"]["max_tokens"] == 8000
    assert len(sleeps) == 1
    assert client.usage.calls == 2
    assert client.usage.completion_tokens == 4100


def test_empty_content_always_raises_ai_error():
    empty = (200, json.dumps({"choices": [{"message": {"content": ""}, "finish_reason": "length"}]}))
    post = FakePost([empty])
    client, _ = make_client(post, backoff=1.0, max_retries=1)
    with pytest.raises(AIError) as exc_info:
        client.chat([{"role": "user", "content": "x"}])
    assert "пустой" in str(exc_info.value).lower()


def test_invalid_json_body_is_retried_then_raises():
    post = FakePost([(200, "не json вовсе")])
    client, _ = make_client(post, backoff=1.0, max_retries=1)
    with pytest.raises(AIError):
        client.chat([{"role": "user", "content": "x"}])
    assert len(post.calls) == 2


def test_from_settings_builds_client():
    from cafeparser.config import Settings
    from pathlib import Path

    s = Settings(
        project_root=Path("."), plusvibe_base_url="https://plusvibeapi.ru/",
        plusvibe_token="sk-pv-x", plusvibe_model="glm-5.3-flash:free",
    )
    client = AIClient.from_settings(s)
    assert client.base_url == "https://plusvibeapi.ru"
    assert client.token == "sk-pv-x"
    assert client.model == "glm-5.3-flash:free"


# ---------- разбор JSON из ответа модели ----------


def test_parse_json_response_plain():
    assert parse_json_response('{"a": 1}') == {"a": 1}
    assert parse_json_response("[1, 2]") == [1, 2]


def test_parse_json_response_fenced_and_with_prose():
    assert parse_json_response('```json\n{"a": 2}\n```') == {"a": 2}
    assert parse_json_response('Вот результат:\n{"a": 3, "b": {"c": [1]}}\nГотово.') == {"a": 3, "b": {"c": [1]}}
    assert parse_json_response('```\n{"a": 4}\n```') == {"a": 4}


@pytest.mark.parametrize("text", ["", "   ", "без json", "{сломано: }"])
def test_parse_json_response_invalid_raises(text):
    with pytest.raises(ValueError):
        parse_json_response(text)

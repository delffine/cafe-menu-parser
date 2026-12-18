import pytest

from cafeparser.vk_client import (
    MarketPage,
    VKAccessDeniedError,
    VKAuthError,
    VKClient,
    VKError,
    VKMethodUnavailableError,
    VKNotFoundError,
    VKTransportError,
)
from helpers import FakeClock, FakeHTTP, default_routes, error_envelope, load_fixture


def make_client(http, clock=None, **kwargs):
    clock = clock or FakeClock()
    client = VKClient(
        "tok",
        http_get=http,
        sleep=clock.sleep,
        clock=clock.clock,
        **kwargs,
    )
    return client, clock


def test_client_requires_token():
    with pytest.raises(ValueError):
        VKClient("")


def test_call_sends_token_version_and_returns_response():
    http = FakeHTTP({"groups.getById": load_fixture("groups_get_by_id.json")})
    client, _ = make_client(http)
    group = client.resolve_group("surfcoffee")
    assert group["id"] == 464371
    method, params = http.calls[0]
    assert method == "groups.getById"
    assert params["access_token"] == "tok"
    assert params["v"] == "5.199"
    assert params["group_id"] == "surfcoffee"
    assert "description" in params["fields"]


def test_resolve_group_raises_not_found_for_empty_groups():
    http = FakeHTTP({"groups.getById": {"response": {"groups": []}}})
    client, _ = make_client(http)
    with pytest.raises(VKNotFoundError):
        client.resolve_group("nope")


def test_resolve_group_supports_legacy_list_response():
    http = FakeHTTP({"groups.getById": {"response": [{"id": 1, "name": "X"}]}})
    client, _ = make_client(http)
    assert client.resolve_group("x") == {"id": 1, "name": "X"}


def test_access_denied_is_not_retried():
    http = FakeHTTP({"market.get": error_envelope(15, "Access denied")})
    client, _ = make_client(http)
    with pytest.raises(VKAccessDeniedError) as exc_info:
        client.call("market.get", owner_id=-1)
    assert exc_info.value.code == 15
    assert len(http.calls) == 1


def test_service_token_error_28_raises_method_unavailable_with_hint():
    http = FakeHTTP(
        {
            "market.get": error_envelope(
                28, "Application authorization failed: method is unavailable with service token."
            )
        }
    )
    client, _ = make_client(http)
    with pytest.raises(VKMethodUnavailableError) as exc_info:
        client.call("market.get", owner_id=-1)
    err = exc_info.value
    assert isinstance(err, VKAuthError)
    assert err.code == 28
    assert "market" in str(err)
    assert "VK_USER_TOKEN" in str(err)
    assert len(http.calls) == 1  # фатальная ошибка не повторяется


def test_invalid_token_code_5_raises_auth_error():
    http = FakeHTTP({"x.y": error_envelope(5, "User authorization failed")})
    client, _ = make_client(http)
    with pytest.raises(VKAuthError):
        client.call("x.y")
    assert len(http.calls) == 1


def test_group_token_error_27_raises_method_unavailable_with_hint():
    http = FakeHTTP(
        {
            "market.get": error_envelope(
                27, "Group authorization failed: method is unavailable with group auth."
            )
        }
    )
    client, _ = make_client(http)
    with pytest.raises(VKMethodUnavailableError) as exc_info:
        client.call("market.get", owner_id=-1)
    err = exc_info.value
    assert err.code == 27
    assert "VK_USER_TOKEN" in str(err)
    assert len(http.calls) == 1  # фатальная ошибка не повторяется


def test_retries_on_too_many_requests_then_succeeds():
    responses = iter([error_envelope(6, "Too many requests per second"), {"response": {"ok": 1}}])
    http = FakeHTTP({"x.y": lambda p: next(responses)})
    client, clock = make_client(http, backoff_base=1.0)
    assert client.call("x.y") == {"ok": 1}
    assert len(http.calls) == 2
    assert clock.sleeps == [1.0]


def test_retry_exhausted_raises_vk_error():
    http = FakeHTTP({"x.y": error_envelope(10, "Internal server error")})
    client, clock = make_client(http, max_retries=2, backoff_base=1.0)
    with pytest.raises(VKError) as exc_info:
        client.call("x.y")
    assert exc_info.value.code == 10
    assert len(http.calls) == 3  # первая попытка + 2 повтора
    assert clock.sleeps == [1.0, 2.0]


def test_transport_retryable_error_is_retried():
    attempts = {"n": 0}

    def flaky(params):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise VKTransportError("timeout", retryable=True)
        return {"response": 42}

    http = FakeHTTP({"x.y": flaky})
    client, clock = make_client(http, backoff_base=1.0)
    assert client.call("x.y") == 42
    assert len(http.calls) == 2
    assert clock.sleeps == [1.0]


def test_transport_non_retryable_error_is_not_retried():
    def broken(params):
        raise VKTransportError("HTTP 403", retryable=False)

    http = FakeHTTP({"x.y": broken})
    client, _ = make_client(http)
    with pytest.raises(VKTransportError):
        client.call("x.y")
    assert len(http.calls) == 1


def test_unexpected_response_format_raises():
    http = FakeHTTP({"x.y": lambda p: "not-a-dict"})
    client, _ = make_client(http)
    with pytest.raises(VKError):
        client.call("x.y")


def test_rate_limit_enforced_between_requests():
    http = FakeHTTP({"x.y": {"response": 1}})
    client, clock = make_client(http, request_interval=0.5)
    client.call("x.y")
    client.call("x.y")
    client.call("x.y")
    # первый вызов без ожидания, затем пауза перед каждым следующим
    assert clock.sleeps == [0.5, 0.5]


def test_iter_market_pages_paginates_by_total_count():
    http = FakeHTTP(default_routes())
    client, _ = make_client(http)
    pages = list(client.iter_market_pages(-464371))
    assert all(isinstance(p, MarketPage) for p in pages)
    assert [len(p.items) for p in pages] == [2, 1]
    assert [p.total for p in pages] == [3, 3]
    assert [p.offset for p in pages] == [0, 2]
    calls = http.calls_of("market.get")
    assert [c["offset"] for c in calls] == [0, 2]
    assert all(c["owner_id"] == -464371 and c["v"] == "5.199" for c in calls)
    assert all(c["count"] == 100 and c["extended"] == 1 for c in calls)


def test_iter_market_pages_empty_market_makes_one_request():
    http = FakeHTTP({"market.get": {"response": {"count": 0, "items": []}}})
    client, _ = make_client(http)
    pages = list(client.iter_market_pages(-1))
    assert len(pages) == 1
    assert pages[0].items == [] and pages[0].total == 0
    assert len(http.calls) == 1


def test_iter_market_items_yields_all_items():
    client, _ = make_client(FakeHTTP(default_routes()))
    items = list(client.iter_market_items(-464371))
    assert [i["id"] for i in items] == [101, 102, 103]


def test_iter_market_pages_respects_page_size():
    full_page = {"response": {"count": 4, "items": [{"id": 1}, {"id": 2}]}}
    last_page = {"response": {"count": 4, "items": [{"id": 3}, {"id": 4}]}}
    http = FakeHTTP({"market.get": lambda p: full_page if int(p["offset"]) == 0 else last_page})
    client, _ = make_client(http)
    items = list(client.iter_market_items(-1, page_size=2))
    assert [i["id"] for i in items] == [1, 2, 3, 4]
    assert [c["offset"] for c in http.calls_of("market.get")] == [0, 2]
    assert all(c["count"] == 2 for c in http.calls_of("market.get"))


def test_get_market_albums_returns_titles():
    http = FakeHTTP(default_routes())
    client, _ = make_client(http)
    albums = client.get_market_albums(-464371)
    assert [a["title"] for a in albums] == ["Напитки", "Десерты"]


def test_get_market_albums_paginates():
    pages = {
        0: {"response": {"count": 3, "items": [{"id": 1}, {"id": 2}]}},
        2: {"response": {"count": 3, "items": [{"id": 3}]}},
    }
    http = FakeHTTP({"market.getAlbums": lambda p: pages[int(p["offset"])]})
    client, _ = make_client(http)
    assert [a["id"] for a in client.get_market_albums(-1)] == [1, 2, 3]
    assert [c["offset"] for c in http.calls_of("market.getAlbums")] == [0, 2]


def test_get_market_albums_empty():
    http = FakeHTTP({"market.getAlbums": {"response": {"count": 0, "items": []}}})
    client, _ = make_client(http)
    assert client.get_market_albums(-1) == []

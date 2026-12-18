import json
from pathlib import Path

import pytest

from cafeparser.runner import GroupResult, RunReport, run_stage1
from cafeparser.vk_client import VKClient, VKMethodUnavailableError
from helpers import (
    FAKE_JPEG,
    FakeClock,
    FakeHTTP,
    default_routes,
    error_envelope,
    load_fixture,
)


def make_client(http, clock=None, **kwargs):
    clock = clock or FakeClock()
    return VKClient("tok", http_get=http, sleep=clock.sleep, clock=clock.clock, **kwargs)


def ok_fetch(url, timeout):
    return FAKE_JPEG, "image/jpeg"


def test_run_stage1_saves_menu_images_and_index(tmp_path: Path, tmp_settings):
    http = FakeHTTP(default_routes())
    events = []
    downloads = []

    def fetch(url, timeout):
        downloads.append(url)
        return FAKE_JPEG, "image/jpeg"

    report = run_stage1(
        tmp_settings,
        ["https://vk.com/surfcoffee"],
        download_images=True,
        on_event=events.append,
        client=make_client(http),
        fetch_bytes=fetch,
    )

    assert isinstance(report, RunReport)
    assert (report.ok, report.failed) == (1, 0)
    res = report.results[0]
    assert isinstance(res, GroupResult)
    assert res.status == "ok"
    assert res.identifier == "surfcoffee"
    assert res.venue_name == "Surf Coffee®"
    assert res.screen_name == "surfcoffee"
    assert res.menu_file == "surfcoffee.json"
    assert res.dishes == 3
    assert res.photos_downloaded == 3
    assert res.photos_failed == 0
    assert res.error is None

    menu_path = tmp_settings.menus_dir / "surfcoffee.json"
    assert menu_path.exists()
    data = json.loads(menu_path.read_text(encoding="utf-8"))
    assert data["venue"]["name"] == "Surf Coffee®"
    assert data["venue"]["owner_id"] == -464371
    assert [d["title"] for d in data["dishes"]] == ["Латте", "Чизкейк «Нью-Йорк»", "Круассан с миндалём"]
    assert data["stats"]["items_total"] == 3
    assert data["stats"]["photos_downloaded"] == 3
    for dish in data["dishes"]:
        assert len(dish["photos"]) == 1
        photo = dish["photos"][0]
        assert photo["downloaded"] is True
        assert photo["local_path"].startswith("data/images/surfcoffee/")
        assert (tmp_settings.project_root / photo["local_path"]).read_bytes() == FAKE_JPEG
    assert len(downloads) == 3

    index = json.loads((tmp_settings.menus_dir / "index.json").read_text(encoding="utf-8"))
    assert index["count"] == 1
    assert index["venues"][0]["file"] == "surfcoffee.json"

    kinds = [e.kind for e in events]
    assert kinds[0] == "group_started"
    assert "group_finished" in kinds
    assert "item" in kinds


def test_run_stage1_without_images(tmp_settings):
    report = run_stage1(
        tmp_settings,
        ["surfcoffee"],
        download_images=False,
        client=make_client(FakeHTTP(default_routes())),
    )
    assert report.ok == 1
    res = report.results[0]
    assert res.dishes == 3
    assert res.photos_downloaded == 0
    data = json.loads((tmp_settings.menus_dir / "surfcoffee.json").read_text(encoding="utf-8"))
    assert all(p["local_path"] is None and p["downloaded"] is False for d in data["dishes"] for p in d["photos"])
    assert data["stats"]["photos_total"] == 3
    assert not (tmp_settings.project_root / "data" / "images").exists()


def test_run_stage1_limit(tmp_settings):
    report = run_stage1(
        tmp_settings,
        ["surfcoffee"],
        download_images=False,
        limit=1,
        client=make_client(FakeHTTP(default_routes())),
    )
    assert report.results[0].dishes == 1
    data = json.loads((tmp_settings.menus_dir / "surfcoffee.json").read_text(encoding="utf-8"))
    assert [d["title"] for d in data["dishes"]] == ["Латте"]


def test_run_stage1_continues_after_group_error(tmp_settings):
    routes = default_routes()

    def groups(p):
        if p["group_id"] == "closed":
            return {"response": {"groups": [{"id": 111, "name": "Закрытое кафе", "screen_name": "closed"}]}}
        return load_fixture("groups_get_by_id.json")

    def market(p):
        if p["owner_id"] == -111:
            return error_envelope(15, "Access denied")
        return default_routes()["market.get"](p)

    routes["groups.getById"] = groups
    routes["market.get"] = market

    events = []
    report = run_stage1(
        tmp_settings,
        ["closed", "https://vk.com/surfcoffee"],
        download_images=False,
        on_event=events.append,
        client=make_client(FakeHTTP(routes)),
    )

    assert (report.ok, report.failed) == (1, 1)
    assert report.results[0].status == "error"
    assert report.results[0].identifier == "closed"
    assert "Access denied" in report.results[0].error
    assert report.results[1].status == "ok"
    assert report.results[1].identifier == "surfcoffee"
    assert any(e.kind == "group_error" for e in events)
    # меню успешной группы всё равно сохранено, индекс записан
    assert (tmp_settings.menus_dir / "surfcoffee.json").exists()
    index = json.loads((tmp_settings.menus_dir / "index.json").read_text(encoding="utf-8"))
    assert index["count"] == 1


def test_run_stage1_skips_invalid_identifier_without_request(tmp_settings):
    http = FakeHTTP(default_routes())
    report = run_stage1(
        tmp_settings,
        ["https://example.com/nope", "surfcoffee"],
        download_images=False,
        client=make_client(http),
    )
    assert (report.ok, report.failed) == (1, 1)
    assert report.results[0].status == "error"
    assert report.results[0].error
    # для невалидной строки запросов к VK не было
    assert all(p["group_id"] == "surfcoffee" for p in http.calls_of("groups.getById"))


def test_run_stage1_fatal_token_error_propagates(tmp_settings):
    routes = default_routes()
    routes["market.getAlbums"] = error_envelope(28, "method is unavailable with service token")
    with pytest.raises(VKMethodUnavailableError):
        run_stage1(
            tmp_settings,
            ["surfcoffee", "vkusnoitochka"],
            download_images=False,
            client=make_client(FakeHTTP(routes)),
        )


def test_run_stage1_photo_failures_are_reported(tmp_settings):
    from cafeparser.images import ImageDownloadError

    def failing_fetch(url, timeout):
        raise ImageDownloadError("HTTP 404")

    report = run_stage1(
        tmp_settings,
        ["surfcoffee"],
        download_images=True,
        client=make_client(FakeHTTP(default_routes())),
        fetch_bytes=failing_fetch,
    )
    res = report.results[0]
    assert res.status == "ok"
    assert res.dishes == 3
    assert res.photos_downloaded == 0
    assert res.photos_failed == 3
    assert res.warnings == 3


def test_run_report_counts():
    report = RunReport(results=[
        GroupResult(input="a", identifier="a", status="ok"),
        GroupResult(input="b", identifier="b", status="error", error="x"),
        GroupResult(input="c", identifier="c", status="ok"),
    ])
    assert report.ok == 2
    assert report.failed == 1

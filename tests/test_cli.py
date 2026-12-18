import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_stage1 as cli  # noqa: E402
from cafeparser.vk_client import VKClient  # noqa: E402
from helpers import FAKE_JPEG, FakeClock, FakeHTTP, default_routes, error_envelope  # noqa: E402


def make_client(http):
    clock = FakeClock()
    return VKClient("tok", http_get=http, sleep=clock.sleep, clock=clock.clock)


def ok_fetch(url, timeout):
    return FAKE_JPEG, "image/jpeg"


def test_cli_parses_groups_file_and_writes_menu(tmp_path: Path, tmp_settings, capsys):
    (tmp_path / "groups.txt").write_text("# список\nhttps://vk.com/surfcoffee\n", encoding="utf-8")
    code = cli.main(
        [],
        settings=tmp_settings,
        client=make_client(FakeHTTP(default_routes())),
        fetch_bytes=ok_fetch,
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "Surf Coffee" in out
    assert "Успешно: 1" in out
    assert (tmp_settings.menus_dir / "surfcoffee.json").exists()
    assert (tmp_settings.logs_dir / "parser.log").exists()


def test_cli_group_option_overrides_file(tmp_path: Path, tmp_settings, capsys):
    (tmp_path / "groups.txt").write_text("vkusnoitochka\n", encoding="utf-8")
    http = FakeHTTP(default_routes())
    code = cli.main(
        ["--group", "surfcoffee", "--no-images", "--quiet"],
        settings=tmp_settings,
        client=make_client(http),
        fetch_bytes=ok_fetch,
    )
    assert code == 0
    assert [p["group_id"] for p in http.calls_of("groups.getById")] == ["surfcoffee"]
    out = capsys.readouterr().out
    assert "групп в задании — 1" in out
    data = json.loads((tmp_settings.menus_dir / "surfcoffee.json").read_text(encoding="utf-8"))
    assert data["stats"]["photos_downloaded"] == 0


def test_cli_limit_option(tmp_path: Path, tmp_settings):
    code = cli.main(
        ["--group", "surfcoffee", "--no-images", "--limit", "1", "--quiet"],
        settings=tmp_settings,
        client=make_client(FakeHTTP(default_routes())),
        fetch_bytes=ok_fetch,
    )
    assert code == 0
    data = json.loads((tmp_settings.menus_dir / "surfcoffee.json").read_text(encoding="utf-8"))
    assert len(data["dishes"]) == 1


def test_cli_rejects_non_positive_limit(tmp_settings, capsys):
    code = cli.main(["--group", "surfcoffee", "--limit", "0"], settings=tmp_settings)
    assert code == 2
    assert "--limit" in capsys.readouterr().err


def test_cli_missing_groups_file(tmp_settings, capsys):
    code = cli.main([], settings=tmp_settings)
    assert code == 2
    assert "не найден" in capsys.readouterr().err


def test_cli_empty_groups_file(tmp_path: Path, tmp_settings, capsys):
    (tmp_path / "groups.txt").write_text("# пусто\n", encoding="utf-8")
    code = cli.main([], settings=tmp_settings)
    assert code == 2
    assert "пуст" in capsys.readouterr().err


def test_cli_invalid_entry_in_groups_file(tmp_path: Path, tmp_settings, capsys):
    (tmp_path / "groups.txt").write_text("https://example.com/oops\n", encoding="utf-8")
    code = cli.main([], settings=tmp_settings)
    assert code == 2
    assert "списке групп" in capsys.readouterr().err


def test_cli_without_token_returns_2(tmp_path: Path, capsys):
    from cafeparser.config import Settings

    settings = Settings(project_root=tmp_path)
    code = cli.main(["--group", "surfcoffee"], settings=settings)
    assert code == 2
    assert "токен" in capsys.readouterr().err.lower()


def test_cli_service_token_error_prints_hint_and_returns_2(tmp_settings, capsys):
    routes = default_routes()
    routes["market.getAlbums"] = error_envelope(28, "method is unavailable with service token")
    code = cli.main(
        ["--group", "surfcoffee"],
        settings=tmp_settings,
        client=make_client(FakeHTTP(routes)),
        fetch_bytes=ok_fetch,
    )
    err = capsys.readouterr().err
    assert code == 2
    assert "VK_USER_TOKEN" in err
    assert "market" in err


def test_cli_all_groups_failed_returns_1(tmp_settings, capsys):
    routes = default_routes()
    routes["market.get"] = error_envelope(15, "Access denied")
    code = cli.main(
        ["--group", "surfcoffee", "--no-images"],
        settings=tmp_settings,
        client=make_client(FakeHTTP(routes)),
        fetch_bytes=ok_fetch,
    )
    assert code == 1
    assert "с ошибками: 1" in capsys.readouterr().out

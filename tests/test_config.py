from pathlib import Path

import pytest

from cafeparser.config import (
    ConfigError,
    Settings,
    load_env_file,
    load_settings,
    require_vk_token,
)


def test_load_env_file_parses_quotes_comments_export_and_empty(tmp_path: Path):
    p = tmp_path / ".env"
    p.write_text(
        "# комментарий\n"
        "\n"
        "VK_TOKEN=abc123\n"
        'export VK_USER_TOKEN="user-token"\n'
        "PLUSVIBE_BASE_URL='https://example.test/'\n"
        "PLUSVIBE_MODEL=glm-5.3-flash:free\n"
        "EMPTY=\n"
        "WITH_EQ=a=b=c\n"
        "INLINE=value # хвостовой комментарий\n"
        "NO_EQUALS_LINE\n",
        encoding="utf-8",
    )
    env = load_env_file(p)
    assert env["VK_TOKEN"] == "abc123"
    assert env["VK_USER_TOKEN"] == "user-token"
    assert env["PLUSVIBE_BASE_URL"] == "https://example.test/"
    assert env["PLUSVIBE_MODEL"] == "glm-5.3-flash:free"
    assert env["EMPTY"] == ""
    assert env["WITH_EQ"] == "a=b=c"
    assert env["INLINE"] == "value"
    assert "NO_EQUALS_LINE" not in env
    assert len(env) == 7


def test_load_env_file_missing_file_returns_empty(tmp_path: Path):
    assert load_env_file(tmp_path / "nope.env") == {}


def test_load_settings_reads_env_file(tmp_path: Path):
    (tmp_path / ".env").write_text(
        "VK_TOKEN=svc\n"
        "PLUSVIBE_BASE_URL=https://gw.test/\n"
        "PLUSVIBE_TOKEN=sk-test\n"
        "PLUSVIBE_MODEL=m1\n",
        encoding="utf-8",
    )
    s = load_settings(tmp_path, environ={})
    assert s.project_root == tmp_path
    assert s.vk_token == "svc"
    assert s.vk_user_token == ""
    assert s.vk_access_token == "svc"
    assert s.plusvibe_base_url == "https://gw.test/"
    assert s.plusvibe_token == "sk-test"
    assert s.plusvibe_model == "m1"
    assert s.vk_api_version == "5.199"
    assert s.menus_dir == tmp_path / "data" / "menus"
    assert s.images_dir == tmp_path / "data" / "images"
    assert s.logs_dir == tmp_path / "data" / "logs"
    assert s.groups_file == tmp_path / "groups.txt"


def test_user_token_takes_priority_over_service_token(tmp_path: Path):
    (tmp_path / ".env").write_text("VK_TOKEN=svc\nVK_USER_TOKEN=usr\n", encoding="utf-8")
    s = load_settings(tmp_path, environ={})
    assert s.vk_token == "svc"
    assert s.vk_user_token == "usr"
    assert s.vk_access_token == "usr"


def test_environment_variables_override_env_file(tmp_path: Path):
    (tmp_path / ".env").write_text("VK_TOKEN=from-file\nPLUSVIBE_MODEL=file-model\n", encoding="utf-8")
    s = load_settings(tmp_path, environ={"VK_TOKEN": "from-env", "PLUSVIBE_MODEL": "env-model"})
    assert s.vk_token == "from-env"
    assert s.plusvibe_model == "env-model"


def test_empty_environment_variable_falls_back_to_file(tmp_path: Path):
    (tmp_path / ".env").write_text("VK_TOKEN=from-file\n", encoding="utf-8")
    s = load_settings(tmp_path, environ={"VK_TOKEN": ""})
    assert s.vk_token == "from-file"


def test_numeric_settings_are_parsed_and_invalid_values_fall_back(tmp_path: Path):
    (tmp_path / ".env").write_text(
        "VK_REQUEST_INTERVAL=abc\nVK_MAX_RETRIES=7\nVK_TIMEOUT=12.5\n", encoding="utf-8"
    )
    s = load_settings(tmp_path, environ={})
    assert s.vk_request_interval == 0.34
    assert s.vk_max_retries == 7
    assert s.vk_timeout == 12.5


def test_missing_env_file_gives_empty_settings(tmp_path: Path):
    s = load_settings(tmp_path, environ={})
    assert isinstance(s, Settings)
    assert s.vk_access_token == ""


def test_require_vk_token_returns_token_or_raises(tmp_path: Path):
    s = load_settings(tmp_path, environ={})
    with pytest.raises(ConfigError):
        require_vk_token(s)

    s2 = Settings(project_root=tmp_path, vk_user_token="usr")
    assert require_vk_token(s2) == "usr"

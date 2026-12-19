import pytest

from cafeparser.groups import normalize_group_input, parse_groups_text


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("surfcoffee", "surfcoffee"),
        ("  @surfcoffee  ", "surfcoffee"),
        ("https://vk.com/surfcoffee", "surfcoffee"),
        ("http://vk.com/surfcoffee/", "surfcoffee"),
        ("vk.com/surfcoffee", "surfcoffee"),
        ("m.vk.com/surfcoffee?from=search", "surfcoffee"),
        ("https://m.vk.com/surfcoffee?from=search", "surfcoffee"),
        ("https://vk.com/surfcoffee#wall", "surfcoffee"),
        ("https://vk.com/surfcoffee?w=wall-1_2", "surfcoffee"),
        ("vk.com/surfcoffee?w=wall-1_2", "surfcoffee"),
        ("https://vk.com/public464371", "public464371"),
        ("https://vk.com/club464371", "club464371"),
        ("https://vk.com/market-464371", "464371"),
        ("https://vk.com/market?gid=464371", "464371"),
        ("-464371", "464371"),
        ("464371", "464371"),
        ("https://vk.ru/surfcoffee", "surfcoffee"),
        ('"https://vk.com/surfcoffee"', "surfcoffee"),
        ("surf.coffee_ru", "surf.coffee_ru"),
    ],
)
def test_normalize_group_input(raw, expected):
    assert normalize_group_input(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "https://vk.com/",
        "https://example.com/surfcoffee",
        "https://vk.com/market",
        "https://vk.com/market?gid=abc",
        "#comment",
        "плохое имя",
    ],
)
def test_normalize_group_input_rejects_garbage(raw):
    with pytest.raises(ValueError):
        normalize_group_input(raw)


def test_parse_groups_text_skips_comments_blanks_and_duplicates():
    text = (
        "\n"
        "# мои заведения\n"
        "https://vk.com/surfcoffee\n"
        "\n"
        "surfcoffee\n"
        "vk.com/vkusnoitochka, @surfcoffee\n"
        "club123 ; public456\n"
        "surfcoffee # повтор в конце строки\n"
    )
    assert parse_groups_text(text) == ["surfcoffee", "vkusnoitochka", "club123", "public456"]


def test_parse_groups_text_handles_bom_and_crlf():
    assert parse_groups_text("\ufeffsurfcoffee\r\nhttps://vk.com/dodopizza\r\n") == [
        "surfcoffee",
        "dodopizza",
    ]


def test_parse_groups_text_empty_returns_empty_list():
    assert parse_groups_text("") == []
    assert parse_groups_text("# только комментарий\n\n") == []


def test_parse_groups_text_reports_bad_entry():
    with pytest.raises(ValueError) as exc_info:
        parse_groups_text("surfcoffee\nплохое имя\n")
    assert "плохое" in str(exc_info.value)


def test_parse_groups_text_accepts_website_urls():
    assert parse_groups_text("https://example.com/menu\nhttps://vk.com/surfcoffee\n") == [
        "https://example.com/menu",
        "surfcoffee",
    ]

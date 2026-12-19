"""Тесты парсинга меню с обычных сайтов (офлайн, на фейковых HTML-страницах)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from cafeparser.config import Settings
from cafeparser.groups import classify_input, is_web_url, normalize_web_url, parse_groups_text
from cafeparser.runner import run_stage1
from cafeparser.storage import save_menu
from cafeparser.vk_client import VKClient
from cafeparser.web import WebFetcher, WebParseError, parse_website, web_venue_key
from helpers import FAKE_JPEG, FAKE_PNG, FakeClock, FakeHTTP, default_routes


# ---------------------------------------------------------------- вспомогательное


def make_fetcher(pages: dict[str, str | dict], *, status: dict[str, int] | None = None, **kwargs):
    """Фейковый загрузчик: URL → HTML-строка (или dict для JSON-API)."""
    calls: list[str] = []

    def http_get(url, timeout):
        calls.append(url)
        if status and url in status and status[url] != 200:
            return status[url], {"content-type": "text/html; charset=utf-8"}, b"error"
        body = pages.get(url)
        if body is None:
            return 404, {"content-type": "text/html; charset=utf-8"}, b"not found"
        if isinstance(body, dict):
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            return 200, {"content-type": "application/json; charset=utf-8"}, data
        return 200, {"content-type": "text/html; charset=utf-8"}, body.encode("utf-8")

    options = {"http_get": http_get, "timeout": 5.0, "interval": 0.0, "max_retries": 1, "sleep": lambda s: None}
    options.update(kwargs)
    return WebFetcher(**options), calls


def ok_fetch(url, timeout):
    return FAKE_PNG, "image/png"


def make_vk_client(http):
    clock = FakeClock()
    return VKClient("tok", http_get=http, sleep=clock.sleep, clock=clock.clock)


def parse(url: str, fetcher, tmp_settings, **kwargs):
    options = {
        "project_root": tmp_settings.project_root,
        "images_dir": tmp_settings.images_dir,
        "download_images": False,
        "web_fetcher": fetcher,
        "fetch_bytes": ok_fetch,
    }
    options.update(kwargs)
    return parse_website(url, **options)


# ---------------------------------------------------------------- фикстуры-сайты


SHEF_SEED = """<!doctype html><html><head><title>Шеф Лаваш — доставка еды в Сызрани</title></head>
<body>
<ul class="catalog-menu">
  <li><a href="/products/category/20">ОВОЩИ НА УГЛЯХ</a></li>
  <li><a href="/products/category/10">МЯСО НА УГЛЯХ</a></li>
</ul>
<nav><a href="/page/1414405">О НАС</a> <a href="/page/1414406">ВАКАНСИИ</a></nav>
<a href="/products/category/20">ОВОЩИ НА УГЛЯХ</a>
</body></html>"""

SHEF_VEG = """<html><head><title>ОВОЩИ НА УГЛЯХ</title></head><body>
<h1>ОВОЩИ НА УГЛЯХ</h1>
<div class="row catalog__list">
 <div class="product-item product-item_250x190" id="item50628553">
  <div class="product-item__content">
   <a href="https://shef-lavash.ru/products/50628553" class="product-item__preview">
     <picture>
       <source srcset="//i.siteapi.org/a.webp 1x, //i.siteapi.org/b.webp 2x" type="image/webp" />
       <img src="//i.siteapi.org/a.png" alt="Картофель на углях" />
     </picture>
   </a>
   <div class="product-item__content">
     <div class="product-item__link"><a href="https://shef-lavash.ru/products/50628553">Картофель на углях</a></div>
     <div class="product-item__price"><div class="product-item-price">215 ₽</div></div>
   </div>
   <div class="product-item__button"><div class="cart-btn__text">В корзину</div></div>
  </div>
 </div>
 <div class="product-item" id="item50628559">
  <div class="product-item__content">
   <a href="/products/50628559" class="product-item__preview"><img src="//i.siteapi.org/c.png" alt="Шампиньоны на углях" /></a>
   <div class="product-item__link"><a href="/products/50628559">Шампиньоны на углях</a></div>
   <div class="product-item__price"><div class="product-item-price">285 ₽</div></div>
   <div class="product-item__button"><div class="cart-btn__text">В корзину</div></div>
  </div>
 </div>
</div></body></html>"""

SHEF_MEAT = """<html><head><title>МЯСО НА УГЛЯХ</title></head><body>
<h1>МЯСО НА УГЛЯХ</h1>
<div class="product-item">
  <div class="product-item__content">
    <a href="/products/777" class="product-item__preview"><img src="//i.siteapi.org/meat.png" alt="Шашлык из свинины" /></a>
    <div class="product-item__link"><a href="/products/777">Шашлык из свинины</a></div>
    <div class="product-item__price"><div class="product-item-price">420 ₽</div></div>
  </div>
</div>
</body></html>"""

SHEF_PRODUCT_1 = """<html><head>
<meta property="og:title" content="Картофель на углях">
<meta property="og:description" content="картофель, специи, ароматное масло 250 г Доставка картофеля на углях осуществляется быстро.">
</head><body><h1>Картофель на углях</h1></body></html>"""

SHEF_PRODUCT_2 = """<html><head>
<meta property="og:title" content="Шампиньоны на углях">
<meta property="og:description" content="шампиньоны, специи, масло 300 г">
</head><body></body></html>"""

SHEF_PRODUCT_3 = """<html><head>
<meta property="og:title" content="Шашлык из свинины">
<meta property="og:description" content="свинина, лук, специи 350 г">
</head><body></body></html>"""

SHEF_PAGES = {
    "https://shef-lavash.ru/products": SHEF_SEED,
    "https://shef-lavash.ru/products/category/20": SHEF_VEG,
    "https://shef-lavash.ru/products/category/10": SHEF_MEAT,
    "https://shef-lavash.ru/products/50628553": SHEF_PRODUCT_1,
    "https://shef-lavash.ru/products/50628559": SHEF_PRODUCT_2,
    "https://shef-lavash.ru/products/777": SHEF_PRODUCT_3,
}


def next_html(page_props: dict) -> str:
    payload = json.dumps({"props": {"pageProps": page_props}}, ensure_ascii=False)
    return (
        '<html><head>'
        '<script type="application/ld+json">{"@context":"https://schema.org","@type":"Restaurant","name":"На огне"}</script>'
        f'<script id="__NEXT_DATA__" type="application/json">{payload}</script>'
        '</head><body><div id="__next"></div></body></html>'
    )


ROLL_GROUP_ID = "d816e7a0-b103-4383-9119-e078f518dea4"
MANGAL_GROUP_ID = "afe1c719-3a91-46b4-a095-832f43ba4a48"


def na_item(name, price, price_raw, weight, description, url, image):
    return {
        "groupId": ROLL_GROUP_ID, "name": name, "description": description,
        "weight": weight, "weightRaw": "0.190", "price": price, "priceRaw": price_raw,
        "url": url, "path": "/rolly/x", "imageUrl": image,
    }


NA_SEED = next_html({
    "settings": {"companyName": "На огне"},
    "serverContext": {"pathname": "/", "apiUrl": "https://na-ogne.com/api/client/v1"},
    "cityId": 1,
    "pageData": {
        "page": {
            "name": "Сызрань", "type": "main", "entityId": {"entityId": "00000000-0000-0000-0000-000000000000"},
            "nav": {"main": [
                {"name": "Роллы", "type": "group", "path": "/rolly", "url": "https://na-ogne.com/rolly"},
                {"name": "Мангал", "type": "group", "path": "/mangal", "url": "https://na-ogne.com/mangal"},
                {"name": "Контакты", "type": "page", "path": "/contacts", "url": "https://na-ogne.com/contacts"},
            ]},
        },
        "group": {"version": 2, "items": []},
    },
})

NA_ROLLY = next_html({
    "settings": {"companyName": "На огне"},
    "serverContext": {"pathname": "/rolly", "apiUrl": "https://na-ogne.com/api/client/v1"},
    "cityId": 1,
    "pageData": {
        "page": {"name": "Роллы", "type": "group", "entityId": {"entityId": ROLL_GROUP_ID}},
        "group": {"version": 2, "items": [
            na_item("Блэк с креветками", "570 ₽", "570", "190 г", "Креветки, огурец, сыр сливочный.",
                    "https://na-ogne.com/rolly/blek-s-krevetkami", "https://cdn.test/black.webp"),
            na_item("Калифорния с крабом", "499 ₽", "499", "200 г", "Краб, огурец, авокадо.",
                    "https://na-ogne.com/rolly/california", "https://cdn.test/california.webp"),
        ], "next": 2},
    },
})

NA_API_P2 = {
    "version": 2,
    "items": [{
        "group_id": ROLL_GROUP_ID, "product_id": "p-eel", "name": "Угорь бонито",
        "description": "Сыр сливочный, угорь жареный, соус унаги.",
        "weight": "210 г", "weight_raw": "0.210", "price": "650 ₽", "price_raw": "650",
        "image_url": "https://cdn.test/eel.webp", "url": "https://na-ogne.com/rolly/ugor-bonito",
        "path": "/rolly/ugor-bonito",
    }],
}

NA_MANGAL = next_html({
    "settings": {"companyName": "На огне"},
    "serverContext": {"pathname": "/mangal", "apiUrl": "https://na-ogne.com/api/client/v1"},
    "cityId": 1,
    "pageData": {
        "page": {"name": "Мангал", "type": "group", "entityId": {"entityId": MANGAL_GROUP_ID}},
        "group": {"version": 2, "items": [
            na_item("Шашлык из куриного филе", "429 ₽", "429", "210 г", "Куриное филе, лук маринованный.",
                    "https://na-ogne.com/mangal/shashlyk", "https://cdn.test/kebab.webp"),
        ]},
    },
})

NA_API_ROLLY_P2 = (
    "https://na-ogne.com/api/client/v1/products?"
    f"city_id=1&entity_id={ROLL_GROUP_ID}&page=2&is_qr=false"
)

NA_PAGES = {
    "https://na-ogne.com/": NA_SEED,
    "https://na-ogne.com/rolly": NA_ROLLY,
    "https://na-ogne.com/mangal": NA_MANGAL,
    NA_API_ROLLY_P2: NA_API_P2,
}


JSONLD_MENU_HTML = """<html><head><title>Кофейня</title>
<script type="application/ld+json">
{"@context": "https://schema.org", "@type": "Menu", "name": "Меню",
 "hasMenuSection": [{"@type": "MenuSection", "name": "Кофе", "hasMenuItem": [
   {"@type": "MenuItem", "name": "Латте", "description": "Эспрессо и молоко",
    "offers": {"@type": "Offer", "price": "250", "priceCurrency": "RUB"},
    "image": "https://cdn.test/latte.jpg"},
   {"@type": "MenuItem", "name": "Капучино", "offers": {"@type": "Offer", "price": "220 ₽"}}
 ]}]}
</script></head><body><h1>Меню</h1></body></html>"""

MICRODATA_HTML = """<html><head><title>Пекарня</title></head><body>
<h1>Выпечка</h1>
<div itemscope itemtype="https://schema.org/MenuItem">
  <span itemprop="name">Круассан</span>
  <span itemprop="description">Слоёный, с маслом</span>
  <div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
    <meta itemprop="price" content="120"><meta itemprop="priceCurrency" content="RUB">
  </div>
  <img itemprop="image" src="/img/croissant.jpg">
</div>
</body></html>"""

GENERIC_HTML = """<html><head><title>Кафе Дом — меню</title>
<meta property="og:site_name" content="Кафе Дом">
<meta property="og:description" content="Домашняя кухня">
</head><body>
<h1>Меню</h1>
<section class="menu-list">
 <div class="menu-card">
   <img src="/img/pizza.jpg">
   <h3>Пицца Маргарита</h3>
   <p class="description">Томаты, моцарелла, базилик, тесто 450 г</p>
   <span class="price">450 ₽</span>
 </div>
 <div class="menu-card">
   <img src="/img/salad.jpg">
   <h3>Салат Цезарь</h3>
   <p class="description">Курица, салат, соус</p>
   <span class="price">390 ₽</span>
   <span class="old-price">450 ₽</span>
 </div>
</section></body></html>"""


# ---------------------------------------------------------------- классификация ссылок


def test_classify_input_separates_vk_and_websites():
    assert classify_input("https://shef-lavash.ru/products") == ("web", "https://shef-lavash.ru/products")
    assert classify_input("https://na-ogne.com/#top") == ("web", "https://na-ogne.com/")
    assert classify_input("na-ogne.com") == ("web", "https://na-ogne.com/")
    assert classify_input("https://vk.ru/shef_lavash") == ("vk", "shef_lavash")
    assert classify_input("https://vk.com/surfcoffee") == ("vk", "surfcoffee")
    assert classify_input("surfcoffee") == ("vk", "surfcoffee")
    # короткое имя ВК с точкой не должно трактоваться как сайт
    assert classify_input("surf.coffee_ru") == ("vk", "surf.coffee_ru")
    assert is_web_url("https://na-ogne.com/") and not is_web_url("surfcoffee")
    assert normalize_web_url("http://na-ogne.com") == "http://na-ogne.com/"


@pytest.mark.parametrize("raw", ["плохое имя", "ftp://example.com/menu", "https://", "http://"])
def test_classify_input_rejects_garbage(raw):
    with pytest.raises(ValueError):
        classify_input(raw)


def test_groups_text_accepts_websites_alongside_vk():
    text = (
        "# список\n"
        "https://vk.ru/shef_lavash\n"
        "https://shef-lavash.ru/products\n"
        "https://na-ogne.com/\n"
        "https://shef-lavash.ru/products\n"
    )
    assert parse_groups_text(text) == [
        "shef_lavash",
        "https://shef-lavash.ru/products",
        "https://na-ogne.com/",
    ]


def test_web_venue_key_is_unique_and_filesystem_safe():
    assert web_venue_key("https://shef-lavash.ru/products") == "shef-lavash.ru_products"
    assert web_venue_key("https://www.na-ogne.com/") == "na-ogne.com"
    key = web_venue_key("https://site.test/" + "a" * 100)
    assert len(key) <= 64 and "/" not in key


# ---------------------------------------------------------------- Nethouse-подобный сайт (shef-lavash.ru)


def test_parse_website_nethouse_cards_with_enrichment(tmp_settings):
    fetcher, calls = make_fetcher(SHEF_PAGES)
    events = []
    menu = parse(
        "https://shef-lavash.ru/products", fetcher, tmp_settings,
        download_images=True, fetch_bytes=ok_fetch, on_event=events.append,
    )

    assert menu.venue.name == "Шеф Лаваш"
    assert menu.venue.screen_name == "shef-lavash.ru_products"
    assert menu.venue.url == "https://shef-lavash.ru/products"
    data = menu.to_dict()
    assert data["source"]["api"] == "web"
    assert data["source"]["method"] == "html"
    assert data["source"]["url"] == "https://shef-lavash.ru/products"

    by_title = {d.title: d for d in menu.dishes}
    assert set(by_title) == {"Картофель на углях", "Шампиньоны на углях", "Шашлык из свинины"}

    potato = by_title["Картофель на углях"]
    assert potato.price == 215.0 and potato.currency == "RUB" and potato.price_text == "215 ₽"
    assert potato.category == "ОВОЩИ НА УГЛЯХ"
    assert potato.albums == ["ОВОЩИ НА УГЛЯХ"]
    assert potato.url == "https://shef-lavash.ru/products/50628553"
    # фото взято из srcset 2x и абсолютный URL восстановлен из //i.siteapi.org/...
    assert potato.photos[0].url == "https://i.siteapi.org/b.webp"
    # описание и вес догружены со страницы товара
    assert "картофель, специи" in potato.description
    assert potato.weight == 250
    assert potato.photos[0].downloaded is True
    assert potato.photos[0].local_path == "data/images/shef-lavash.ru_products/1_1.webp"
    assert (tmp_settings.project_root / potato.photos[0].local_path).read_bytes() == FAKE_PNG

    mushroom = by_title["Шампиньоны на углях"]
    assert mushroom.price == 285.0
    assert mushroom.url == "https://shef-lavash.ru/products/50628559"
    assert mushroom.weight == 300
    assert mushroom.photos[0].url == "https://i.siteapi.org/c.png"

    meat = by_title["Шашлык из свинины"]
    assert meat.price == 420.0
    assert meat.category == "МЯСО НА УГЛЯХ"
    assert meat.weight == 350

    assert menu.stats()["photos_downloaded"] == 3
    assert menu.stats()["photos_total"] == 3
    assert {a["title"]: a["count"] for a in menu.albums} == {"ОВОЩИ НА УГЛЯХ": 2, "МЯСО НА УГЛЯХ": 1}

    # не ходили на служебные страницы (О НАС, ВАКАНСИИ), категории и товары обошли
    assert "https://shef-lavash.ru/page/1414405" not in calls
    assert "https://shef-lavash.ru/products/category/20" in calls
    assert "https://shef-lavash.ru/products/category/10" in calls
    assert len(calls) == 6  # seed + 2 категории + 3 страницы товаров

    kinds = [e.kind for e in events]
    assert kinds[0] == "group_started"
    assert "group_resolved" in kinds and "page" in kinds and "item" in kinds
    assert kinds[-1] == "group_done"

    # меню сохраняется существующим хранилищем
    path = save_menu(menu, tmp_settings.menus_dir)
    assert path.name == "shef-lavash.ru_products.json"


def test_parse_website_no_images_keeps_photo_urls(tmp_settings):
    fetcher, _ = make_fetcher(SHEF_PAGES)
    menu = parse("https://shef-lavash.ru/products", fetcher, tmp_settings, download_images=False)
    for dish in menu.dishes:
        assert dish.photos and dish.photos[0].url.startswith("https://")
        assert dish.photos[0].downloaded is False and dish.photos[0].local_path is None
    assert menu.stats()["photos_downloaded"] == 0
    assert menu.stats()["photos_total"] == 3


def test_parse_website_limit(tmp_settings):
    fetcher, _ = make_fetcher(SHEF_PAGES)
    menu = parse("https://shef-lavash.ru/products", fetcher, tmp_settings, max_items=1)
    assert [d.title for d in menu.dishes] == ["Картофель на углях"]


# ---------------------------------------------------------------- Next.js-сайт (na-ogne.com)


def test_parse_website_next_data_navigation_and_api_pagination(tmp_settings):
    fetcher, calls = make_fetcher(NA_PAGES)
    menu = parse("https://na-ogne.com/", fetcher, tmp_settings)

    assert menu.venue.name == "На огне"
    assert menu.venue.screen_name == "na-ogne.com"
    dishes = {d.title: d for d in menu.dishes}
    assert set(dishes) == {"Блэк с креветками", "Калифорния с крабом", "Угорь бонито", "Шашлык из куриного филе"}

    black = dishes["Блэк с креветками"]
    assert black.price == 570.0 and black.currency == "RUB" and black.price_text == "570 ₽"
    assert black.weight == 190
    assert black.description == "Креветки, огурец, сыр сливочный."
    assert black.category == "Роллы" and black.albums == ["Роллы"]
    assert black.photos[0].url == "https://cdn.test/black.webp"
    assert black.url == "https://na-ogne.com/rolly/blek-s-krevetkami"

    eel = dishes["Угорь бонито"]  # со второй страницы API
    assert eel.price == 650.0 and eel.weight == 210
    assert eel.category == "Роллы"
    assert "унаги" in eel.description

    mangal = dishes["Шашлык из куриного филе"]
    assert mangal.category == "Мангал" and mangal.price == 429.0

    # API-страница действительно запрашивалась; на /contacts не ходили
    assert NA_API_ROLLY_P2 in calls
    assert "https://na-ogne.com/contacts" not in calls
    assert "https://na-ogne.com/rolly" in calls and "https://na-ogne.com/mangal" in calls


# ---------------------------------------------------------------- JSON-LD, микроразметка, общие HTML-карточки


def test_parse_website_jsonld_menu(tmp_settings):
    fetcher, _ = make_fetcher({"https://coffee.test/menu": JSONLD_MENU_HTML})
    menu = parse("https://coffee.test/menu", fetcher, tmp_settings)
    dishes = {d.title: d for d in menu.dishes}
    assert set(dishes) == {"Латте", "Капучино"}
    latte = dishes["Латте"]
    assert latte.price == 250.0 and latte.currency == "RUB"
    assert latte.description == "Эспрессо и молоко"
    assert latte.category == "Кофе" and latte.albums == ["Кофе"]
    assert latte.photos[0].url == "https://cdn.test/latte.jpg"
    assert dishes["Капучино"].price == 220.0


def test_parse_website_microdata(tmp_settings):
    fetcher, _ = make_fetcher({"https://bakery.test/menu": MICRODATA_HTML})
    menu = parse("https://bakery.test/menu", fetcher, tmp_settings)
    assert len(menu.dishes) == 1
    dish = menu.dishes[0]
    assert dish.title == "Круассан"
    assert dish.price == 120.0 and dish.currency == "RUB"
    assert dish.description == "Слоёный, с маслом"
    assert dish.category == "Выпечка"
    assert dish.photos[0].url == "https://bakery.test/img/croissant.jpg"


def test_parse_website_generic_html_cards(tmp_settings):
    fetcher, _ = make_fetcher({"https://dom.test/menu": GENERIC_HTML})
    menu = parse("https://dom.test/menu", fetcher, tmp_settings)
    assert menu.venue.name == "Кафе Дом"
    dishes = {d.title: d for d in menu.dishes}
    assert set(dishes) == {"Пицца Маргарита", "Салат Цезарь"}
    pizza = dishes["Пицца Маргарита"]
    assert pizza.price == 450.0 and pizza.currency == "RUB"
    assert pizza.description == "Томаты, моцарелла, базилик, тесто 450 г"
    assert pizza.weight == 450
    assert pizza.category == "Меню"
    assert pizza.photos[0].url == "https://dom.test/img/pizza.jpg"
    salad = dishes["Салат Цезарь"]
    assert salad.price == 390.0 and salad.old_price == 450.0


def test_parse_website_ignores_same_page_menu_links_and_legal_pages(tmp_settings):
    html = """<html><head>
    <script type="application/ld+json">
    {"@context": "https://schema.org", "@type": "Restaurant", "name": "На огне",
     "url": "https://site.test/?shop=1", "menu": "https://site.test/?shop=1"}
    </script>
    <script type="application/ld+json">
    {"@context": "https://schema.org", "@type": "Menu", "hasMenuSection": [
      {"@type": "MenuSection", "name": "Роллы", "hasMenuItem": [
        {"@type": "MenuItem", "name": "Филадельфия", "offers": {"price": "550", "priceCurrency": "RUB"}}
      ]}
    ]}
    </script>
    </head><body><nav><a href="/offer">Публичная оферта</a><a href="/policy">Политика конфиденциальности</a></nav></body></html>"""
    fetcher, calls = make_fetcher({"https://site.test/": html})
    menu = parse("https://site.test/", fetcher, tmp_settings)
    assert [d.title for d in menu.dishes] == ["Филадельфия"]
    assert menu.venue.name == "На огне"
    assert calls == ["https://site.test/"]  # на ?shop=1, /offer и /policy не ходили


# ---------------------------------------------------------------- ошибки, повторы, раннер


def test_parse_website_without_dishes_raises(tmp_settings):
    html = "<html><head><title>Пусто</title></head><body><h1>Меню</h1><p>Скоро откроемся</p></body></html>"
    fetcher, _ = make_fetcher({"https://empty.test/": html})
    with pytest.raises(WebParseError) as exc_info:
        parse("https://empty.test/", fetcher, tmp_settings)
    assert "не найдено блюд" in str(exc_info.value)


def test_parse_website_http_404_raises(tmp_settings):
    fetcher, calls = make_fetcher({}, status={"https://nope.test/menu": 404})
    with pytest.raises(WebParseError) as exc_info:
        parse("https://nope.test/menu", fetcher, tmp_settings)
    assert "404" in str(exc_info.value)
    assert calls == ["https://nope.test/menu"]  # 4xx не повторяем


def test_web_fetcher_retries_temporary_5xx():
    attempts = []

    def http_get(url, timeout):
        attempts.append(url)
        if len(attempts) == 1:
            return 503, {"content-type": "text/html"}, b"busy"
        return 200, {"content-type": "text/html; charset=windows-1251"}, "<html>Привет</html>".encode("cp1251")

    fetcher = WebFetcher(http_get=http_get, timeout=1.0, interval=0.0, max_retries=2, sleep=lambda s: None)
    page = fetcher.get("https://retry.test/menu")
    assert page.text == "<html>Привет</html>"
    assert len(attempts) == 2


def test_run_stage1_parses_website_without_vk_token(tmp_path: Path):
    settings = Settings(project_root=tmp_path)  # без токена ВК
    fetcher, _ = make_fetcher({"https://coffee.test/menu": JSONLD_MENU_HTML})
    report = run_stage1(
        settings, ["https://coffee.test/menu"], download_images=False, web_fetcher=fetcher,
    )
    assert (report.ok, report.failed) == (1, 0)
    res = report.results[0]
    assert res.status == "ok"
    assert res.identifier == "https://coffee.test/menu"
    assert res.screen_name == "coffee.test_menu"
    assert res.menu_file == "coffee.test_menu.json"
    assert res.venue_name == "Кофейня"
    assert res.dishes == 2
    assert (settings.menus_dir / "coffee.test_menu.json").exists()
    index = json.loads((settings.menus_dir / "index.json").read_text(encoding="utf-8"))
    assert index["count"] == 1


def test_run_stage1_parses_mixed_vk_and_website(tmp_settings):
    http = FakeHTTP(default_routes())
    fetcher, _ = make_fetcher({"https://coffee.test/menu": JSONLD_MENU_HTML})
    report = run_stage1(
        tmp_settings,
        ["https://vk.com/surfcoffee", "https://coffee.test/menu"],
        download_images=False,
        client=make_vk_client(http),
        web_fetcher=fetcher,
    )
    assert (report.ok, report.failed) == (2, 0)
    assert [r.identifier for r in report.results] == ["surfcoffee", "https://coffee.test/menu"]
    index = json.loads((tmp_settings.menus_dir / "index.json").read_text(encoding="utf-8"))
    assert index["count"] == 2


def test_run_stage1_website_error_does_not_stop_others(tmp_settings):
    fetcher, _ = make_fetcher({"https://coffee.test/menu": JSONLD_MENU_HTML})
    report = run_stage1(
        tmp_settings,
        ["https://broken.test/menu", "https://coffee.test/menu"],
        download_images=False,
        web_fetcher=fetcher,
    )
    assert (report.ok, report.failed) == (1, 1)
    assert report.results[0].status == "error" and "404" in report.results[0].error
    assert report.results[1].status == "ok"
    # битый сайт не мешает записи меню и индекса
    assert (tmp_settings.menus_dir / "coffee.test_menu.json").exists()
    index = json.loads((tmp_settings.menus_dir / "index.json").read_text(encoding="utf-8"))
    assert index["count"] == 1


def test_parse_website_merges_duplicate_dishes_between_pages(tmp_settings):
    seed = """<html><body>
    <div class="menu-card"><h3>Борщ</h3><span class="price">300 ₽</span></div>
    <nav class="menu-nav"><a href="/menu/soups">Супы</a></nav>
    </body></html>"""
    soups = """<html><body><h1>Супы</h1>
    <div class="menu-card"><h3>Борщ</h3><span class="price">300 ₽</span><p class="description">Свекла, капуста, говядина</p></div>
    <div class="menu-card"><h3>Солянка</h3><span class="price">350 ₽</span></div>
    </body></html>"""
    fetcher, _ = make_fetcher({"https://soup.test/": seed, "https://soup.test/menu/soups": soups})
    menu = parse("https://soup.test/", fetcher, tmp_settings)
    by_title = {d.title: d for d in menu.dishes}
    assert set(by_title) == {"Борщ", "Солянка"}
    # дубль объединён и получил описание с карточки раздела
    assert by_title["Борщ"].description == "Свекла, капуста, говядина"

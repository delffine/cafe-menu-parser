"""Извлечение блюд и разделов меню со страниц сайтов.

Стратегии (по убыванию надёжности): встроенные JSON-данные Next.js (__NEXT_DATA__),
JSON-LD schema.org (Menu/MenuSection/MenuItem/Product), микроразметка schema.org,
эвристика по HTML-карточкам (элемент с ценой + название + фото).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit, urlunsplit

from .dom import Node


# ---------------------------------------------------------------- модели извлечения


@dataclass
class RawDish:
    """Блюдо до превращения в модель Dish."""

    title: str
    description: str = ""
    price: float | None = None
    old_price: float | None = None
    currency: str | None = None
    price_text: str | None = None
    weight: int | None = None
    image_url: str | None = None
    url: str | None = None
    section: str | None = None


@dataclass
class SectionLink:
    title: str
    url: str


@dataclass
class ExtractionResult:
    dishes: list[RawDish] = field(default_factory=list)
    sections: list[SectionLink] = field(default_factory=list)
    venue_name: str | None = None
    venue_description: str | None = None
    venue_image: str | None = None
    next_page: int | None = None
    next_api_url: str | None = None


# ---------------------------------------------------------------- общие помощники


def clean_text(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def clean_venue_name(raw_title: str) -> str:
    """«Шеф Лаваш — доставка еды» → «Шеф Лаваш»."""
    text = clean_text(raw_title)
    if not text:
        return ""
    parts = re.split(r"\s+[—–|-]\s+|\s*\|\s*", text)
    candidate = clean_text(parts[0]) if parts else ""
    return (candidate or text)[:120]


def resolve_url(base_url: str, href: Any) -> str | None:
    if not isinstance(href, str):
        return None
    value = href.strip()
    if not value or value.startswith(("#", "javascript:", "mailto:", "tel:", "data:")):
        return None
    if value.startswith("//"):
        value = "https:" + value
    try:
        return urljoin(base_url, value)
    except ValueError:
        return None


def set_query_param(url: str, key: str, value: str) -> str:
    parts = urlsplit(url)
    query = {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
    query[key] = value
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def _is_ancestor(ancestor: Node, node: Node) -> bool:
    current = node.parent
    while current is not None:
        if current is ancestor:
            return True
        current = current.parent
    return False


def _class_text(node: Node) -> str:
    return " ".join(node.classes)


def _same_page(url: str, base_url: str) -> bool:
    """Совпадают ли хост и путь (query/fragment не учитываются): ссылка ведёт на ту же страницу."""
    a, b = urlsplit(url), urlsplit(base_url)
    return (
        (a.hostname or "").lower() == (b.hostname or "").lower()
        and (a.path or "/").rstrip("/") == (b.path or "/").rstrip("/")
    )


# ---------------------------------------------------------------- цены и вес

_PRICE_RE = re.compile(
    r"(?:от\s*)?(\d{1,3}(?:[\s\u00a0\u202f\u2009]\d{3})+|\d+)(?:[.,](\d{1,2}))?\s*"
    r"(₽|руб(?:\.|лей|ля|ль)?|р\.|rub|usd|eur|\$|€)",
    re.I,
)
_WEIGHT_UNIT = r"(кг|грамм\w*|гр\.?|г\.|г)"
_WEIGHT_RANGE_RE = re.compile(
    r"(\d{1,4}(?:[.,]\d+)?)\s*[-–—]\s*(\d{1,4}(?:[.,]\d+)?)\s*" + _WEIGHT_UNIT + r"(?![а-яёa-z])",
    re.I,
)
_WEIGHT_ONE_RE = re.compile(
    r"(?<![\d.])(\d{1,4}(?:[.,]\d+)?)\s*" + _WEIGHT_UNIT + r"(?![а-яёa-z])",
    re.I,
)


def _to_float(raw: Any) -> float | None:
    if raw is None or raw == "":
        return None
    text = re.sub(r"[\s\u00a0\u202f\u2009]", "", str(raw)).replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def _currency_code(token: str) -> str:
    t = token.lower()
    if t in ("$", "usd"):
        return "USD"
    if t in ("€", "eur"):
        return "EUR"
    return "RUB"


def format_price_text(value: float, currency: str | None) -> str:
    number = f"{value:g}"
    if currency == "RUB":
        return f"{number} ₽"
    if currency == "USD":
        return f"${number}"
    if currency == "EUR":
        return f"€{number}"
    return f"{number} {currency}".strip() if currency else number


def extract_price(text: str, *, allow_bare: bool = False) -> tuple[float | None, str | None, str | None]:
    """Ищет цену в тексте («215 ₽», «1 250 руб.», «от 390 ₽»).

    Возвращает (цена, валюта, текст цены). allow_bare — принимать число без валюты
    (для элементов с классом price).
    """
    if not text:
        return None, None, None
    normalized = re.sub(r"\s+", " ", str(text).replace("\u00a0", " ")).strip()
    match = _PRICE_RE.search(normalized)
    if match:
        raw_number = re.sub(r"[\s\u00a0\u202f\u2009]", "", match.group(1))
        if match.group(2):
            raw_number += "." + match.group(2)
        try:
            value = float(raw_number)
        except ValueError:
            value = None
        if value is not None:
            price_text = re.sub(r"^от\s+", "", match.group(0).strip(), flags=re.I).strip()
            return value, _currency_code(match.group(3)), price_text
    if allow_bare:
        bare = re.search(r"(\d+(?:[.,]\d{1,2})?)", normalized)
        if bare:
            value = _to_float(bare.group(1))
            if value is not None:
                return value, None, normalized
    return None, None, None


def _grams(value: float, unit: str) -> int | None:
    grams = value * 1000 if unit.lower().startswith("кг") else value
    if 10 <= grams <= 15000:
        return int(round(grams))
    return None


def parse_weight_grams(text: Any) -> int | None:
    """Вес в граммах из текста: «250 г» → 250, «0,19 кг» → 190, «350-400 г» → 375."""
    if text is None:
        return None
    value = str(text)
    match = _WEIGHT_RANGE_RE.search(value)
    if match:
        first, second = _to_float(match.group(1)), _to_float(match.group(2))
        if first is not None and second is not None:
            grams = _grams((first + second) / 2, match.group(3))
            if grams is not None:
                return grams
    match = _WEIGHT_ONE_RE.search(value)
    if match:
        number = _to_float(match.group(1))
        if number is not None:
            return _grams(number, match.group(2))
    return None


# ---------------------------------------------------------------- мета-теги страницы


def meta_content(dom: Node, name: str) -> str | None:
    target = name.strip().lower()
    for node in dom.find_all("meta"):
        key = (node.get("property") or node.get("name") or "").strip().lower()
        if key == target:
            content = clean_text(node.get("content"))
            if content:
                return content
    return None


def extract_page_meta(dom: Node, base_url: str) -> dict[str, Any]:
    title = ""
    title_node = dom.find("title")
    if title_node is not None:
        title = clean_text(title_node.text())
    h1 = ""
    h1_node = dom.find("h1")
    if h1_node is not None:
        h1 = clean_text(h1_node.text())
    return {
        "title": title,
        "h1": h1,
        "site_name": meta_content(dom, "og:site_name"),
        "description": meta_content(dom, "og:description") or meta_content(dom, "description"),
        "image": resolve_url(base_url, meta_content(dom, "og:image")),
    }


# ---------------------------------------------------------------- JSON-скрипты и изображения


def _load_json_scripts(dom: Node, script_type: str) -> list[Any]:
    objects: list[Any] = []
    for node in dom.find_all("script"):
        if (node.get("type") or "").strip().lower() != script_type:
            continue
        raw = node.raw_text().strip().lstrip("\ufeff")
        if not raw:
            continue
        try:
            objects.append(json.loads(raw))
        except ValueError:
            continue
    return objects


def _flatten_jsonld(data: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def walk(obj: Any) -> None:
        if isinstance(obj, list):
            for item in obj:
                walk(item)
        elif isinstance(obj, dict):
            graph = obj.get("@graph")
            own = {k: v for k, v in obj.items() if k != "@graph"}
            if own:
                out.append(own)
            if graph is not None:
                walk(graph)

    walk(data)
    return out


def _image_from_value(value: Any, base_url: str) -> str | None:
    if isinstance(value, str):
        return resolve_url(base_url, value)
    if isinstance(value, dict):
        for key in ("url", "contentUrl", "@id", "src"):
            url = resolve_url(base_url, value.get(key))
            if url:
                return url
    if isinstance(value, list):
        for item in value:
            url = _image_from_value(item, base_url)
            if url:
                return url
    return None


# ---------------------------------------------------------------- JSON-LD (schema.org)


_VENUE_TYPES = {
    "restaurant", "fastfoodrestaurant", "cafeorcoffeecup", "bakery", "barorpub",
    "foodestablishment", "localbusiness", "organization",
}
_MENU_ITEM_TYPES = {"menuitem", "product", "dish", "individualproduct", "menuentry"}


def _types_of(obj: dict[str, Any]) -> set[str]:
    raw = obj.get("@type")
    items = raw if isinstance(raw, list) else [raw]
    return {str(x).strip().lower() for x in items if x}


def _price_from_offers(offers: Any) -> tuple[float | None, str | None, str | None, float | None]:
    """(цена, валюта, текст цены, старая цена) из offers JSON-LD."""
    if isinstance(offers, list):
        for offer in offers:
            price, currency, text, old = _price_from_offers(offer)
            if price is not None:
                return price, currency, text, old
        return None, None, None, None
    if not isinstance(offers, dict):
        return None, None, None, None
    currency_raw = offers.get("priceCurrency")
    currency = str(currency_raw).strip().upper() if isinstance(currency_raw, str) and currency_raw.strip() else None
    candidates: list[Any] = [offers.get("price"), offers.get("lowPrice"), offers.get("highPrice")]
    spec = offers.get("priceSpecification")
    if isinstance(spec, dict):
        candidates.insert(0, spec.get("price"))
    elif isinstance(spec, list):
        for item in spec:
            if isinstance(item, dict):
                candidates.insert(0, item.get("price"))
    for raw in candidates:
        if raw is None or raw == "":
            continue
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            value = float(raw)
            return value, currency or "RUB", format_price_text(value, currency or "RUB"), None
        price, parsed_currency, price_text = extract_price(str(raw))
        if price is not None:
            return price, currency or parsed_currency or "RUB", price_text, None
        value = _to_float(raw)
        if value is not None:
            return value, currency or "RUB", format_price_text(value, currency or "RUB"), None
    return None, None, None, None


def extract_json_ld(dom: Node, base_url: str) -> ExtractionResult:
    result = ExtractionResult()
    objects: list[dict[str, Any]] = []
    for data in _load_json_scripts(dom, "application/ld+json"):
        objects.extend(_flatten_jsonld(data))

    def add_dish(obj: dict[str, Any], section: str | None = None) -> None:
        name = clean_text(obj.get("name") or obj.get("headline"))
        if not name or len(name) > 250:
            return
        price, currency, price_text, old_price = _price_from_offers(obj.get("offers"))
        if price is None and obj.get("price") not in (None, ""):
            raw_price = obj.get("price")
            if isinstance(raw_price, (int, float)) and not isinstance(raw_price, bool):
                currency = str(obj.get("priceCurrency") or "RUB").strip().upper()
                price = float(raw_price)
                price_text = format_price_text(price, currency)
            else:
                parsed, parsed_currency, parsed_text = extract_price(str(raw_price))
                if parsed is not None:
                    currency = str(obj.get("priceCurrency") or parsed_currency or "RUB").strip().upper()
                    price, price_text = parsed, parsed_text
        if price is None:
            return
        description = clean_text(obj.get("description"))
        weight = parse_weight_grams(obj.get("weight") or obj.get("servingSize")) or parse_weight_grams(name)
        image = _image_from_value(obj.get("image"), base_url)
        raw_url = obj.get("url")
        if isinstance(raw_url, dict):
            raw_url = raw_url.get("@id") or raw_url.get("url")
        url = resolve_url(base_url, raw_url) if isinstance(raw_url, str) else None
        result.dishes.append(
            RawDish(
                title=name, description=description, price=price, old_price=old_price,
                currency=currency, price_text=price_text, weight=weight,
                image_url=image, url=url, section=section,
            )
        )

    for obj in objects:
        types = _types_of(obj)
        if not types:
            continue
        if types & _VENUE_TYPES:
            if not result.venue_name:
                result.venue_name = clean_text(obj.get("name")) or None
            if not result.venue_description:
                result.venue_description = clean_text(obj.get("description")) or None
            if not result.venue_image:
                result.venue_image = _image_from_value(obj.get("image") or obj.get("logo"), base_url)
            for key in ("hasMenu", "menu"):
                raw_menu = obj.get(key)
                urls: list[Any] = []
                if isinstance(raw_menu, str):
                    urls.append(raw_menu)
                elif isinstance(raw_menu, dict):
                    urls.append(raw_menu.get("url") or raw_menu.get("@id"))
                elif isinstance(raw_menu, list):
                    for item in raw_menu:
                        if isinstance(item, str):
                            urls.append(item)
                        elif isinstance(item, dict):
                            urls.append(item.get("url") or item.get("@id"))
                for raw in urls:
                    url = resolve_url(base_url, raw) if isinstance(raw, str) else None
                    if not url or _same_page(url, base_url):
                        continue
                    if not any(s.url == url for s in result.sections):
                        result.sections.append(SectionLink(title="Меню", url=url))
        if "menu" in types:
            for section in obj.get("hasMenuSection") or []:
                if not isinstance(section, dict):
                    continue
                section_name = clean_text(section.get("name")) or None
                for item in section.get("hasMenuItem") or section.get("itemListElement") or []:
                    if isinstance(item, dict):
                        if isinstance(item.get("item"), dict):
                            item = item["item"]
                        add_dish(item, section_name)
            for item in obj.get("hasMenuItem") or []:
                if isinstance(item, dict):
                    add_dish(item, clean_text(obj.get("name")) or None)
        if "menusection" in types:
            section_name = clean_text(obj.get("name")) or None
            for item in obj.get("hasMenuItem") or obj.get("itemListElement") or []:
                if isinstance(item, dict):
                    if isinstance(item.get("item"), dict):
                        item = item["item"]
                    add_dish(item, section_name)
        if ("itemlist" in types) and not (types & _VENUE_TYPES):
            for entry in obj.get("itemListElement") or []:
                if isinstance(entry, dict):
                    item = entry.get("item") if isinstance(entry.get("item"), dict) else entry
                    if isinstance(item, dict):
                        add_dish(item, None)
        if (types & _MENU_ITEM_TYPES) and not (types & _VENUE_TYPES) and "menu" not in types:
            add_dish(obj, None)
    return result


# ---------------------------------------------------------------- Next.js (__NEXT_DATA__)


def _next_data(dom: Node) -> dict[str, Any] | None:
    for node in dom.find_all("script"):
        if (node.get("id") or "") != "__NEXT_DATA__":
            continue
        try:
            data = json.loads(node.raw_text().strip())
        except ValueError:
            return None
        return data if isinstance(data, dict) else None
    return None


def dish_from_mapping(item: dict[str, Any], base_url: str) -> RawDish | None:
    """Товар из JSON-объекта (camelCase и snake_case): name/price/description/weight/image/url."""

    def pick(*keys: str) -> Any:
        for key in keys:
            if key in item and item[key] not in (None, ""):
                return item[key]
        return None

    title = clean_text(pick("name", "title", "productName", "product_name"))
    if not title or len(title) > 250:
        return None
    price: float | None = None
    currency: str | None = None
    price_text: str | None = None
    raw_price = pick("price", "priceText", "price_text", "price_formatted")
    if isinstance(raw_price, (int, float)) and not isinstance(raw_price, bool):
        price = float(raw_price)
        currency = "RUB"
        price_text = format_price_text(price, currency)
    elif raw_price is not None:
        parsed, parsed_currency, parsed_text = extract_price(str(raw_price))
        if parsed is not None:
            price, currency, price_text = parsed, parsed_currency, parsed_text
    if price is None:
        raw_number = pick("priceRaw", "price_raw", "priceValue", "price_value", "cost")
        value = _to_float(raw_number)
        if value is not None:
            price = value
            currency = "RUB"
            price_text = format_price_text(price, currency)
    if price is None and isinstance(item.get("offers"), (dict, list)):
        price, currency, price_text, _old = _price_from_offers(item.get("offers"))
    if price is None:
        return None
    description = clean_text(pick("description", "desc", "subtitle", "ingredients"))
    weight = parse_weight_grams(
        pick("weight", "defaultWeight", "default_weight", "mass", "servingSize")
    ) or parse_weight_grams(title)
    image = _image_from_value(
        pick("imageUrl", "image_url", "image", "img", "photo", "imageUrlOriginal", "image_url_original"),
        base_url,
    )
    raw_url = pick("url", "path", "link", "href")
    url = resolve_url(base_url, raw_url) if isinstance(raw_url, str) else None
    return RawDish(
        title=title, description=description, price=price, currency=currency,
        price_text=price_text, weight=weight, image_url=image, url=url,
    )


def _looks_like_product_mapping(obj: dict[str, Any]) -> bool:
    keys = set(obj.keys())
    has_name = isinstance(obj.get("name") or obj.get("title"), str)
    has_price = any(
        key in keys for key in ("price", "priceRaw", "price_raw", "priceText", "price_text", "cost", "offers")
    )
    return has_name and has_price


def _collect_mapping_products(obj: Any, base_url: str, out: list[RawDish], depth: int = 0) -> None:
    if depth > 12:
        return
    if isinstance(obj, list):
        for item in obj:
            _collect_mapping_products(item, base_url, out, depth + 1)
    elif isinstance(obj, dict):
        if _looks_like_product_mapping(obj):
            dish = dish_from_mapping(obj, base_url)
            if dish is not None:
                out.append(dish)
                return
        for value in obj.values():
            if isinstance(value, (dict, list)):
                _collect_mapping_products(value, base_url, out, depth + 1)


def _next_api_url(page_props: dict[str, Any], page: dict[str, Any], next_num: int) -> str | None:
    server_ctx = page_props.get("serverContext")
    api_url = server_ctx.get("apiUrl") if isinstance(server_ctx, dict) else None
    if not isinstance(api_url, str) or not api_url.startswith("http"):
        return None
    city_id = page_props.get("cityId") or page_props.get("city_id")
    entity_id = None
    entity = page.get("entityId")
    if isinstance(entity, dict):
        entity_id = entity.get("entityId")
    if entity_id is None and isinstance(page.get("entity_id"), dict):
        entity_id = page["entity_id"].get("entity_id")
    if city_id is None or not entity_id or str(entity_id) == "00000000-0000-0000-0000-000000000000":
        return None
    params = {"city_id": city_id, "entity_id": entity_id, "page": next_num, "is_qr": "false"}
    return f"{api_url.rstrip('/')}/products?{urlencode(params)}"


def extract_next_data(dom: Node, base_url: str) -> ExtractionResult:
    result = ExtractionResult()
    data = _next_data(dom)
    if data is None:
        return result
    props = data.get("props")
    page_props = props.get("pageProps") if isinstance(props, dict) else None
    if not isinstance(page_props, dict):
        return result
    settings = page_props.get("settings")
    if isinstance(settings, dict):
        name = clean_text(settings.get("companyName") or settings.get("company_name"))
        if name:
            result.venue_name = name
    page_data = page_props.get("pageData")
    if not isinstance(page_data, dict):
        return result
    page = page_data.get("page") if isinstance(page_data.get("page"), dict) else {}
    nav_block = page.get("nav")
    nav = nav_block.get("main") if isinstance(nav_block, dict) else None
    if isinstance(nav, list):
        for entry in nav:
            if not isinstance(entry, dict):
                continue
            if str(entry.get("type") or "").lower() != "group":
                continue
            title = clean_text(entry.get("name"))
            url = resolve_url(base_url, entry.get("url") or entry.get("path"))
            if title and url and not any(s.url == url for s in result.sections):
                result.sections.append(SectionLink(title=title, url=url))
    group = page_data.get("group") if isinstance(page_data.get("group"), dict) else {}
    items = group.get("items")
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict):
                dish = dish_from_mapping(item, base_url)
                if dish is not None:
                    result.dishes.append(dish)
    next_value = group.get("next")
    if isinstance(next_value, (int, str)) and str(next_value).strip().isdigit():
        next_num = int(str(next_value).strip())
        if next_num > 1:
            result.next_page = next_num
            result.next_api_url = _next_api_url(page_props, page, next_num)
    if not result.dishes:
        _collect_mapping_products(page_data, base_url, result.dishes)
    return result


# ---------------------------------------------------------------- микроразметка schema.org


def _microdata_prop(node: Node, *names: str) -> str | None:
    wanted = set(names)
    for el in node.elements():
        tokens = set((el.get("itemprop") or "").split())
        if not tokens & wanted:
            continue
        for attr in ("content", "href", "src"):
            value = el.get(attr)
            if value and value.strip():
                return value.strip()
        text = el.text()
        if text:
            return text
    return None


def extract_microdata(dom: Node, base_url: str, section: str | None = None) -> ExtractionResult:
    result = ExtractionResult()
    itemtypes: dict[int, str] = {}
    for node in dom.elements():
        itemtype = (node.get("itemtype") or "").lower()
        if itemtype:
            itemtypes[id(node)] = itemtype

    def is_dish_node(node: Node) -> bool:
        itemtype = itemtypes.get(id(node), "")
        if not itemtype or "offer" in itemtype:
            return False
        return any(token in itemtype for token in ("menuitem", "schema.org/product", "/product", "dish"))

    section_nodes: list[tuple[Node, str | None]] = []
    for node in dom.elements():
        if "menusection" in itemtypes.get(id(node), ""):
            section_nodes.append((node, _microdata_prop(node, "name")))

    for node in dom.elements():
        if not is_dish_node(node):
            continue
        if any(is_dish_node(anc) for anc in node.ancestors()):
            continue
        title = clean_text(_microdata_prop(node, "name", "headline"))
        if not title or len(title) > 250:
            continue
        raw_price = _microdata_prop(node, "price")
        currency_raw = _microdata_prop(node, "priceCurrency")
        price, currency, price_text = extract_price(raw_price or "", allow_bare=True)
        if price is None:
            continue
        if currency is None:
            currency = str(currency_raw).strip().upper() if currency_raw else "RUB"
        if price_text is None or (currency_raw and "₽" not in price_text and "руб" not in price_text.lower()):
            price_text = format_price_text(price, currency)
        description = clean_text(_microdata_prop(node, "description"))
        weight = parse_weight_grams(_microdata_prop(node, "weight", "servingSize")) or parse_weight_grams(title)
        image = resolve_url(base_url, _microdata_prop(node, "image"))
        raw_url = node.get("itemid") or _microdata_prop(node, "url")
        url = resolve_url(base_url, raw_url)
        if url is None:
            for anc in node.ancestors():
                if anc.tag == "a" and anc.get("href"):
                    url = resolve_url(base_url, anc.get("href"))
                    break
        node_section = section
        for section_node, section_name in section_nodes:
            if _is_ancestor(section_node, node) and section_name:
                node_section = section_name
                break
        result.dishes.append(
            RawDish(
                title=title, description=description, price=price, currency=currency,
                price_text=price_text, weight=weight, image_url=image, url=url,
                section=node_section,
            )
        )
    return result


# ---------------------------------------------------------------- HTML-карточки (эвристика)

_UI_PHRASES = (
    "в корзину", "добавить в корзину", "купить", "заказать", "подробнее", "смотреть",
    "выбрать", "добавить", "новинка", "хит продаж", "акция", "скидка", "нет в наличии",
    "в наличии", "оценить", "поделиться", "в избранное", "сравнить",
)
_UI_FULL = set(_UI_PHRASES)
_UI_RE = re.compile(r"\b(?:" + "|".join(re.escape(p) for p in _UI_PHRASES) + r")\b", re.I)
_BUTTONISH_CLASSES = (
    "button", "btn", "cart", "add", "buy", "order", "more", "compare", "favorite",
    "wish", "badge", "label", "tag", "icon",
)


def _valid_title(text: str) -> bool:
    title = clean_text(text)
    if not title or len(title) < 2 or len(title) > 150:
        return False
    low = title.lower()
    if low in _UI_FULL or low in _UI_PHRASES:
        return False
    if low.startswith(("в корзину", "добавить", "купить", "заказать", "подробнее", "смотреть")):
        return False
    if re.fullmatch(r"[\d\s.,₽рубр$\-–—]+", low):
        return False
    if re.fullmatch(r"\d+(?:[.,]\d+)?\s*(?:г|гр|кг|мл|л|шт|ккал)\b.*", low):
        return False
    return True


def _is_old_price_node(node: Node) -> bool:
    classes = _class_text(node)
    if any(token in classes for token in ("old", "compare", "before", "было")):
        return True
    return node.text().lower().startswith(("было", "старая цена", "прежняя цена"))


def _find_price_candidates(dom: Node) -> list[tuple[Node, float, str | None, str | None]]:
    candidates: list[tuple[Node, float, str | None, str | None]] = []
    for node in dom.elements():
        if node.tag in ("script", "style", "head", "meta", "link", "option", "select"):
            continue
        if _is_old_price_node(node):
            continue
        text = node.text()
        if not text or len(text) > 80:
            continue
        classes = _class_text(node)
        if any(token in classes for token in ("price", "cost", "цен")):
            price, currency, price_text = extract_price(text, allow_bare=True)
            if price is None:
                continue
            if currency is None and parse_weight_grams(text) is not None:
                continue
            candidates.append((node, price, currency, price_text))
        elif _PRICE_RE.search(text):
            price, currency, price_text = extract_price(text)
            if price is not None:
                candidates.append((node, price, currency, price_text))
    if not candidates:
        return []
    ids = {id(node) for node, *_ in candidates}
    deepest: list[tuple[Node, float, str | None, str | None]] = []
    for entry in candidates:
        node = entry[0]
        if any(id(descendant) in ids for descendant in node.elements()):
            continue
        deepest.append(entry)
    return deepest


def _find_title(card: Node, price_node: Node) -> tuple[str, Node] | None:
    best: tuple[tuple[int, int], str, Node] | None = None
    for node in card.elements():
        if node is price_node or _is_ancestor(node, price_node) or _is_ancestor(price_node, node):
            continue
        if node.tag in ("script", "style", "img", "picture", "source", "ul", "ol", "li", "table", "tr"):
            continue
        text = node.text()
        if not _valid_title(text):
            continue
        classes = _class_text(node)
        priority: int | None = None
        if any(token in classes for token in ("title", "name")) or (
            "link" in classes and not any(bad in classes for bad in _BUTTONISH_CLASSES)
        ):
            priority = 1
        elif node.tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            priority = 2
        elif node.tag == "a":
            priority = 3
        if priority is None:
            continue
        key = (priority, -len(text))
        if best is None or key < best[0]:
            best = (key, clean_text(text), node)
    if best is not None:
        return best[1], best[2]
    for img in card.find_all("img"):
        alt = clean_text(img.get("alt"))
        if _valid_title(alt) and not _skip_img(img):
            return alt, img
    return None


def _find_card(price_node: Node, price_ids: set[int]) -> Node | None:
    current = price_node
    found: Node | None = None
    for _ in range(9):
        parent = current.parent
        if parent is None or parent.tag in ("body", "html", "#document", "main"):
            break
        if parent.tag in ("header", "nav", "footer"):
            break
        if sum(1 for el in parent.elements() if id(el) in price_ids) > 1:
            break
        if len(parent.text()) > 1500:
            break
        current = parent
        if _find_title(current, price_node) is not None:
            found = current
            break
    if found is None:
        return None
    # если в найденном блоке нет картинки — поднимаемся на 1–2 уровня (обложка карточки)
    for _ in range(2):
        if any(not _skip_img(img) for img in found.find_all("img")):
            break
        parent = found.parent
        if parent is None or parent.tag in ("body", "html", "#document", "main", "header", "nav", "footer"):
            break
        if sum(1 for el in parent.elements() if id(el) in price_ids) > 1:
            break
        if len(parent.text()) > 1200:
            break
        found = parent
    return found


def _find_link(card: Node, title_info: tuple[str, Node] | None) -> str | None:
    if title_info is not None:
        current: Node | None = title_info[1]
        while current is not None and current is not card.parent:
            if current.tag == "a" and current.get("href"):
                return current.get("href")
            for anchor in current.find_all("a"):
                if anchor.get("href"):
                    return anchor.get("href")
            if current is card:
                break
            current = current.parent
    for anchor in card.find_all("a"):
        href = anchor.get("href")
        if not href or href.strip().startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        text = clean_text(anchor.text()).lower()
        if text in _UI_FULL or text in _UI_PHRASES:
            continue
        if not text and not anchor.find_all("img"):
            continue
        return href
    return None


def _skip_img(img: Node) -> bool:
    classes = _class_text(img)
    if any(token in classes for token in ("icon", "logo", "emoji", "sprite", "avatar")):
        return True
    src = (img.get("src") or img.get("data-src") or img.get("data-original") or "").lower()
    return ".svg" in src or src.startswith("data:image")


def _srcset_best(srcset: str) -> tuple[float, str] | None:
    best: tuple[float, str] | None = None
    for part in re.split(r",\s+", srcset.strip()):
        bits = part.strip().split()
        if not bits:
            continue
        url = bits[0]
        score = 1.0
        if len(bits) > 1:
            match = re.fullmatch(r"(\d+(?:\.\d+)?)([xw])", bits[1].lower())
            if match:
                number = float(match.group(1))
                score = number if match.group(2) == "x" else number / 100.0
        if best is None or score > best[0]:
            best = (score, url)
    return best


def _best_image(card: Node, base_url: str) -> str | None:
    best: tuple[float, str] | None = None
    for img in card.find_all("img"):
        if _skip_img(img):
            continue
        for attr in ("data-src", "data-original", "data-lazy-src", "src"):
            raw = img.get(attr)
            if raw and not raw.strip().startswith("data:"):
                url = resolve_url(base_url, raw)
                if url and (best is None or 0.5 > best[0]):
                    best = (0.5, url)
                break
        for attr in ("data-srcset", "srcset"):
            raw = img.get(attr)
            if raw:
                candidate = _srcset_best(raw)
                if candidate:
                    url = resolve_url(base_url, candidate[1])
                    if url and (best is None or candidate[0] > best[0]):
                        best = (candidate[0], url)
    for source in card.find_all("source"):
        raw = source.get("srcset") or source.get("data-srcset")
        if raw:
            candidate = _srcset_best(raw)
            if candidate:
                url = resolve_url(base_url, candidate[1])
                if url and (best is None or candidate[0] > best[0]):
                    best = (candidate[0], url)
    return best[1] if best else None


def _find_description(
    card: Node, title: str, price_text: str | None, title_node: Node, price_node: Node
) -> str:
    for node in card.elements():
        if node is title_node or node is price_node:
            continue
        if _is_ancestor(node, title_node) or _is_ancestor(title_node, node):
            continue
        if _is_ancestor(node, price_node) or _is_ancestor(price_node, node):
            continue
        classes = _class_text(node)
        if any(token in classes for token in ("desc", "composition", "sostav", "ingredient", "состав")):
            text = node.text()
            if text and text != title and len(text) >= 2:
                return text
    leftover = card.text()
    for piece in filter(None, (title, price_text)):
        leftover = leftover.replace(piece, " ")
    leftover = _UI_RE.sub(" ", leftover)
    leftover = re.sub(r"\s+", " ", leftover).strip(" ·|-—,.;")
    if len(leftover) >= 10 and not _PRICE_RE.fullmatch(leftover):
        return leftover
    return ""


def _find_old_price(card: Node) -> float | None:
    for node in card.elements():
        classes = _class_text(node)
        text = node.text()
        if "price" in classes and any(token in classes for token in ("old", "compare", "before", "было")):
            price, _currency, _text = extract_price(text, allow_bare=True)
            if price is not None:
                return price
    return None


def extract_html_cards(dom: Node, base_url: str, section: str | None = None) -> ExtractionResult:
    result = ExtractionResult()
    candidates = _find_price_candidates(dom)
    if not candidates:
        return result
    price_ids = {id(node) for node, *_ in candidates}
    for price_node, price, currency, price_text in candidates:
        card = _find_card(price_node, price_ids)
        if card is None:
            continue
        title_info = _find_title(card, price_node)
        if title_info is None:
            continue
        title, title_node = title_info
        link = _find_link(card, title_info)
        image = _best_image(card, base_url)
        description = _find_description(card, title, price_text, title_node, price_node)
        weight = parse_weight_grams(card.text()) or parse_weight_grams(description)
        old_price = _find_old_price(card)
        url = resolve_url(base_url, link) if link else None
        result.dishes.append(
            RawDish(
                title=title, description=description, price=price, old_price=old_price,
                currency=currency, price_text=price_text, weight=weight,
                image_url=image, url=url, section=section,
            )
        )
    return result


# ---------------------------------------------------------------- дедупликация блюд


def dish_identity(dish: RawDish) -> tuple:
    if dish.url:
        return ("url", dish.url.split("#")[0].rstrip("/").lower())
    return ("title", dish.title.strip().lower(), dish.price)


def merge_dishes(target: list[RawDish], incoming: list[RawDish]) -> int:
    """Добавляет блюда в target, объединяя дубли; возвращает число новых блюд."""
    index = {dish_identity(d): d for d in target}
    added = 0
    for dish in incoming:
        key = dish_identity(dish)
        existing = index.get(key)
        if existing is None:
            target.append(dish)
            index[key] = dish
            added += 1
            continue
        if not existing.description and dish.description:
            existing.description = dish.description
        if existing.weight is None and dish.weight is not None:
            existing.weight = dish.weight
        if existing.old_price is None and dish.old_price is not None:
            existing.old_price = dish.old_price
        if not existing.image_url and dish.image_url:
            existing.image_url = dish.image_url
        if not existing.url and dish.url:
            existing.url = dish.url
        if not existing.section and dish.section:
            existing.section = dish.section
        if existing.price is None and dish.price is not None:
            existing.price = dish.price
    return added


# ---------------------------------------------------------------- ссылки на разделы и пагинация

_NOISE_LINK_TEXT = re.compile(
    r"^(?:главная|на главную|о нас|о компании|контакты|обратная связь|"
    r"доставка(?:\s+и\s+оплата)?|оплата|условия доставки|акции(?:\s+и\s+скидки)?|"
    r"вакансии|адреса|вход|войти|регистрация|корзина|поиск|найти|"
    r"политика.*|соглашение.*|пользовательское соглашение|публичная оферта|оферта|"
    r"договор\s+оферты|реквизиты|возврат.*|правила.*|документы|"
    r"наверх|назад|меню каталога|личный кабинет|"
    r"избранное|сравнение)\s*$",
    re.I,
)
_PATH_MENU_WORDS = (
    "categor", "kategor", "catalog", "katalog", "menu", "menyu", "collection",
    "razdel", "section", "products", "product", "tovar", "goods", "assortiment",
)


def _link_context_hint(anchor: Node) -> bool:
    for ancestor in anchor.ancestors():
        blob = _class_text(ancestor) + " " + (ancestor.get("id") or "").lower()
        if ancestor.tag == "nav" or any(
            key in blob for key in ("catalog", "categor", "menu", "nav", "products", "collection")
        ):
            return True
    return False


def discover_section_links(dom: Node, base_url: str) -> list[SectionLink]:
    host = (urlsplit(base_url).hostname or "").lower()
    base_key = base_url.split("#")[0].rstrip("/")
    found: dict[str, SectionLink] = {}
    for anchor in dom.find_all("a"):
        href = anchor.get("href")
        if not href or href.strip().startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        url = resolve_url(base_url, href)
        if not url:
            continue
        parts = urlsplit(url)
        if (parts.hostname or "").lower() != host:
            continue
        text = clean_text(anchor.text())
        if len(text) < 2 or len(text) > 80:
            continue
        if _NOISE_LINK_TEXT.match(text):
            continue
        path = parts.path.lower()
        query = parts.query.lower()
        if re.search(r"\.(?:jpg|jpeg|png|webp|gif|svg|pdf|zip|css|js|xml)$", path):
            continue
        if any(key in query for key in ("page=", "sort=", "order=", "add=", "cart", "login", "auth", "filter")):
            continue
        path_hint = any(word in path for word in _PATH_MENU_WORDS)
        context_hint = _link_context_hint(anchor) and len(text) <= 40
        if not (path_hint or context_hint):
            continue
        clean_url = url.split("#")[0]
        if clean_url.rstrip("/") == base_key:
            continue
        if clean_url not in found:
            found[clean_url] = SectionLink(title=text, url=clean_url)
    return list(found.values())


def find_next_page_url(dom: Node, page_url: str, current_page: int = 1) -> str | None:
    host = (urlsplit(page_url).hostname or "").lower()
    page_part = urlsplit(page_url).path.rstrip("/")
    best: tuple[int, str] | None = None
    for anchor in dom.find_all("a"):
        href = anchor.get("href")
        if not href:
            continue
        url = resolve_url(page_url, href)
        if not url:
            continue
        parts = urlsplit(url)
        if (parts.hostname or "").lower() != host or parts.path.rstrip("/") != page_part:
            continue
        rel = (anchor.get("rel") or "").lower().split()
        text = clean_text(anchor.text()).lower()
        classes = _class_text(anchor)
        if (
            "next" in rel
            or text in ("следующая", "следующая →", "следующая страница", "далее", "вперёд", "»", "›", "→", ">", "next")
            or "next" in classes
        ):
            clean_url = url.split("#")[0]
            if clean_url.rstrip("/") != page_url.rstrip("/"):
                return clean_url
        query = parse_qs(parts.query)
        number: int | None = None
        if query.get("page") and str(query["page"][0]).isdigit():
            number = int(query["page"][0])
        else:
            match = re.search(r"/(?:page|p)/(\d+)/?$", parts.path)
            if match:
                number = int(match.group(1))
        if number is not None and number > current_page:
            if best is None or number < best[0]:
                best = (number, url.split("#")[0])
    if best is not None and best[0] == current_page + 1:
        return best[1]
    return None


# ---------------------------------------------------------------- страница товара


def extract_product_details(dom: Node, base_url: str) -> dict[str, Any]:
    """Описание, вес и картинка со страницы товара (для уточнения карточки каталога)."""
    details: dict[str, Any] = {"name": None, "description": "", "weight": None, "image": None}
    objects: list[dict[str, Any]] = []
    for data in _load_json_scripts(dom, "application/ld+json"):
        objects.extend(_flatten_jsonld(data))
    for obj in objects:
        types = _types_of(obj)
        if not (types & (_MENU_ITEM_TYPES | {"product"})):
            continue
        if not details["name"]:
            details["name"] = clean_text(obj.get("name")) or None
        if not details["description"]:
            details["description"] = clean_text(obj.get("description"))
        if details["weight"] is None:
            details["weight"] = parse_weight_grams(obj.get("weight") or obj.get("servingSize"))
        if not details["image"]:
            details["image"] = _image_from_value(obj.get("image"), base_url)
    if not details["description"]:
        for node in dom.elements():
            if node.tag in ("meta", "input", "script", "style", "head", "title"):
                continue
            classes = _class_text(node)
            if any(
                token in classes
                for token in ("product-description", "description", "product__desc", "composition", "sostav", "состав", "ingredient")
            ):
                text = node.text()
                if 10 <= len(text) <= 3000:
                    details["description"] = text
                    break
    if not details["description"]:
        for key in ("og:description", "description"):
            content = meta_content(dom, key)
            if content and len(content) >= 5:
                details["description"] = content
                break
    if not details["image"]:
        og_image = meta_content(dom, "og:image")
        if og_image:
            details["image"] = resolve_url(base_url, og_image)
    description = clean_text(details["description"])
    details["description"] = description
    if details["weight"] is None and description:
        match = re.search(
            r"(?:вес|масса|выход)\s*[:\-—]?\s*(\d{1,4}(?:[.,]\d+)?\s*(?:кг|г|гр|грамм\w*))",
            description,
            re.I,
        )
        if match:
            details["weight"] = parse_weight_grams(match.group(1))
        if details["weight"] is None:
            details["weight"] = parse_weight_grams(description)
    return details

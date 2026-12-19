"""Парсинг меню с обычных сайтов заведений (HTML, JSON-LD, Next.js-данные, эвристика карточек)."""
from .extract import (
    discover_section_links,
    extract_html_cards,
    extract_json_ld,
    extract_microdata,
    extract_next_data,
    extract_product_details,
    parse_weight_grams,
)
from .parser import (
    WebFetcher,
    WebFetchError,
    WebPage,
    WebParseError,
    parse_website,
    web_venue_key,
)

__all__ = [
    "WebFetcher",
    "WebFetchError",
    "WebPage",
    "WebParseError",
    "discover_section_links",
    "extract_html_cards",
    "extract_json_ld",
    "extract_microdata",
    "extract_next_data",
    "extract_product_details",
    "parse_weight_grams",
    "parse_website",
    "web_venue_key",
]

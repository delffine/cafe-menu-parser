"""Настройка логирования в data/logs/parser.log (общая для CLI и GUI)."""
from __future__ import annotations

import logging

from .config import Settings


def setup_logging(settings: Settings) -> None:
    """Перенастраивает логгер «cafeparser» на запись в data/logs/parser.log (UTF-8)."""
    settings.logs_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("cafeparser")
    logger.setLevel(logging.INFO)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    handler = logging.FileHandler(settings.logs_dir / "parser.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)

"""Оркестратор этапа 1: проходит по списку групп, сохраняет меню и собирает отчёт о запуске."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from .config import Settings
from .groups import normalize_group_input
from .images import FetchBytes
from .menu_parser import ProgressCallback, emit_event, parse_venue, venue_key
from .storage import save_menu, write_index
from .vk_client import VKAuthError, VKClient, VKError

log = logging.getLogger("cafeparser")


@dataclass
class GroupResult:
    """Итог обработки одной группы."""

    input: str
    identifier: str
    status: str  # "ok" | "error"
    venue_name: str | None = None
    screen_name: str | None = None
    menu_file: str | None = None
    dishes: int = 0
    photos_downloaded: int = 0
    photos_failed: int = 0
    warnings: int = 0
    error: str | None = None


@dataclass
class RunReport:
    results: list[GroupResult] = field(default_factory=list)

    @property
    def ok(self) -> int:
        return sum(1 for r in self.results if r.status == "ok")

    @property
    def failed(self) -> int:
        return sum(1 for r in self.results if r.status == "error")


def make_client(settings: Settings) -> VKClient:
    return VKClient(
        settings.vk_access_token,
        api_version=settings.vk_api_version,
        request_interval=settings.vk_request_interval,
        max_retries=settings.vk_max_retries,
        timeout=settings.vk_timeout,
    )


def run_stage1(
    settings: Settings,
    identifiers: list[str],
    *,
    download_images: bool = True,
    limit: int | None = None,
    on_event: ProgressCallback | None = None,
    client: VKClient | None = None,
    fetch_bytes: FetchBytes | None = None,
) -> RunReport:
    """Этап 1 целиком: парсинг всех групп из списка и запись index.json.

    Ошибки отдельных групп не прерывают обработку остальных.
    Фатальные ошибки токена (VKAuthError) пробрасываются наружу.
    """
    client = client or make_client(settings)
    report = RunReport()
    total = len(identifiers)
    try:
        for index, raw in enumerate(identifiers, start=1):
            raw = str(raw).strip()
            try:
                identifier = normalize_group_input(raw)
            except ValueError as exc:
                message = str(exc)
                log.warning("Группа %r пропущена: %s", raw, message)
                report.results.append(
                    GroupResult(input=raw, identifier=raw, status="error", error=message)
                )
                emit_event(on_event, "group_error", raw, message)
                continue

            emit_event(on_event, "group_started", identifier, f"[{index}/{total}] Группа «{identifier}»")
            try:
                menu = parse_venue(
                    client,
                    identifier,
                    project_root=settings.project_root,
                    images_dir=settings.images_dir,
                    download_images=download_images,
                    max_items=limit,
                    on_event=on_event,
                    fetch_bytes=fetch_bytes,
                    image_timeout=settings.image_timeout,
                )
                path = save_menu(menu, settings.menus_dir)
                report.results.append(
                    GroupResult(
                        input=raw,
                        identifier=identifier,
                        status="ok",
                        venue_name=menu.venue.name,
                        screen_name=menu.venue.screen_name,
                        menu_file=path.name,
                        dishes=len(menu.dishes),
                        photos_downloaded=menu.photos_downloaded,
                        photos_failed=menu.photos_failed,
                        warnings=len(menu.warnings),
                    )
                )
                log.info(
                    "Группа %s: %s — товаров %d, фото скачано %d, ошибок фото %d → %s",
                    identifier, menu.venue.name, len(menu.dishes),
                    menu.photos_downloaded, menu.photos_failed, path,
                )
                emit_event(
                    on_event, "group_finished", identifier,
                    f"{menu.venue.name}: сохранено товаров {len(menu.dishes)}, "
                    f"фото {menu.photos_downloaded} → {path.name}",
                    current=len(menu.dishes), total=len(menu.dishes),
                )
            except VKAuthError as exc:
                log.error("Критическая ошибка доступа VK API: %s", exc)
                emit_event(on_event, "fatal", identifier, str(exc))
                raise
            except (VKError, OSError) as exc:
                message = str(exc)
                log.error("Группа %s: ошибка — %s", identifier, message)
                report.results.append(
                    GroupResult(input=raw, identifier=identifier, status="error", error=message)
                )
                emit_event(on_event, "group_error", identifier, message)
    finally:
        try:
            write_index(settings.menus_dir)
        except OSError as exc:
            log.warning("Не удалось записать index.json: %s", exc)
    return report

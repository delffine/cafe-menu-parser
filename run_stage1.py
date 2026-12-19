#!/usr/bin/env python3
"""Этап 1: парсинг меню заведений из «Товаров» ВКонтакте, с сайтов и с картинок/PDF (ИИ).

Примеры запуска:
    python run_stage1.py                          # взять список из groups.txt
    python run_stage1.py --group surfcoffee       # одна группа ВК (флаг можно повторять)
    python run_stage1.py --group https://na-ogne.com/
    python run_stage1.py --group menu_pic/na_ogne_1.jpg
    python run_stage1.py --groups my_groups.txt --no-images
    python run_stage1.py --limit 5                # по 5 блюд на заведение (быстрая проверка)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cafeparser.config import ConfigError, Settings, load_settings, require_vk_token  # noqa: E402
from cafeparser.config import TOKEN_HINT  # noqa: E402
from cafeparser.groups import VenueTask, parse_sources_text  # noqa: E402
from cafeparser.logsetup import setup_logging  # noqa: E402
from cafeparser.menu_parser import ProgressEvent  # noqa: E402
from cafeparser.runner import AI_NOT_CONFIGURED_MESSAGE, RunReport, ai_configured, run_stage1  # noqa: E402
from cafeparser.vk_client import VKAuthError, VKMethodUnavailableError  # noqa: E402


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Парсер меню заведений: «Товары» ВКонтакте, сайты и картинки/PDF меню (этап 1)"
    )
    parser.add_argument(
        "--groups", metavar="FILE",
        help="файл со списком заведений и источников (по умолчанию groups.txt в корне проекта)",
    )
    parser.add_argument(
        "--group", action="append", metavar="ID",
        help="заведение или источник (группа ВК, URL сайта, путь к картинке/PDF); флаг можно повторять",
    )
    parser.add_argument("--no-images", action="store_true", help="не скачивать фотографии блюд")
    parser.add_argument(
        "--limit", type=int, default=None, metavar="N",
        help="ограничить число блюд на заведение (для проверки)",
    )
    parser.add_argument("--quiet", action="store_true", help="печатать только итоговую сводку")
    return parser


def make_progress_printer(quiet: bool):
    def printer(event: ProgressEvent) -> None:
        if quiet:
            return
        if event.kind == "group_started":
            print(f"\n{event.message}")
        elif event.kind == "group_resolved":
            print(f"  {event.message}")
        elif event.kind == "page":
            print(f"  {event.message}")
        elif event.kind == "group_finished":
            print(f"  Готово: {event.message}")
        elif event.kind == "group_error":
            print(f"  ОШИБКА: {event.message}")

    return printer


def load_tasks(args: argparse.Namespace, settings: Settings) -> list[VenueTask]:
    if args.group:
        text = "\n".join(args.group)
    else:
        groups_file = Path(args.groups) if args.groups else settings.groups_file
        if not groups_file.is_file():
            raise ConfigError(f"файл со списком групп не найден: {groups_file}")
        text = groups_file.read_text(encoding="utf-8-sig")
    try:
        tasks = parse_sources_text(text)
    except ValueError as exc:
        raise ConfigError(f"ошибка в списке групп: {exc}") from exc
    if not tasks:
        raise ConfigError("список групп пуст — добавьте хотя бы одно заведение")
    return tasks


def print_report(report: RunReport, settings: Settings) -> None:
    menus_rel = "data/menus"
    try:
        menus_rel = settings.menus_dir.relative_to(settings.project_root).as_posix()
    except ValueError:
        pass
    print("\nИтог:")
    for index, res in enumerate(report.results, start=1):
        if res.status == "ok":
            line = (
                f"  {index}. OK   {res.venue_name} ({res.identifier}): "
                f"блюд {res.dishes}, фото скачано {res.photos_downloaded}"
            )
            if res.photos_failed:
                line += f", ошибок фото {res.photos_failed}"
            line += f" → {menus_rel}/{res.menu_file}"
            print(line)
        else:
            print(f"  {index}. ОШИБКА {res.identifier}: {res.error}")
    print(f"Успешно: {report.ok}, с ошибками: {report.failed}. Каталог меню: {settings.menus_dir}")


def main(
    argv: list[str] | None = None,
    *,
    settings: Settings | None = None,
    client=None,
    fetch_bytes=None,
    web_fetcher=None,
    ai_client=None,
) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:  # noqa: BLE001 — поток может не поддерживать reconfigure
            pass

    args = build_arg_parser().parse_args(argv)
    settings = settings or load_settings(ROOT)

    try:
        tasks = load_tasks(args, settings)
        if any(task.has_kind("vk") for task in tasks):
            require_vk_token(settings)
        if any(task.has_kind("menu") for task in tasks) and ai_client is None and not ai_configured(settings):
            raise ConfigError(AI_NOT_CONFIGURED_MESSAGE)
    except ConfigError as exc:
        print(f"Ошибка конфигурации: {exc}", file=sys.stderr)
        return 2
    if args.limit is not None and args.limit < 1:
        print("Ошибка: --limit должен быть положительным числом", file=sys.stderr)
        return 2

    try:
        setup_logging(settings)
    except OSError as exc:
        print(f"Предупреждение: не удалось открыть лог-файл: {exc}", file=sys.stderr)

    print(f"Парсер меню (этап 1): заведений в задании — {len(tasks)}")
    try:
        report = run_stage1(
            settings,
            tasks,
            download_images=not args.no_images,
            limit=args.limit,
            on_event=make_progress_printer(args.quiet),
            client=client,
            fetch_bytes=fetch_bytes,
            web_fetcher=web_fetcher,
            ai_client=ai_client,
        )
    except VKMethodUnavailableError as exc:
        sys.stdout.flush()
        print(f"\nОшибка доступа к VK API: {exc}", file=sys.stderr)
        print(TOKEN_HINT, file=sys.stderr)
        return 2
    except VKAuthError as exc:
        sys.stdout.flush()
        print(f"\nОшибка авторизации VK API: {exc}", file=sys.stderr)
        print("Проверьте токен в файле .env (VK_USER_TOKEN / VK_TOKEN).", file=sys.stderr)
        return 2

    print_report(report, settings)
    return 0 if report.ok > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

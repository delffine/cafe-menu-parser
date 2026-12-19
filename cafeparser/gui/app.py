"""Десктопное приложение (tkinter): парсинг меню с журналом и просмотр меню по иерархии.

Вкладка «Парсинг»: список групп, запуск/остановка парсинга, журнал выполнения.
Вкладка «Меню»: дерево заведение → категории → блюда и полное описание выбранного блюда
(фото, цена, категория, подборки, вес, наличие, описание, ссылка на товар в ВК).
"""
from __future__ import annotations

import argparse
import json
import queue
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path
from tkinter import messagebox, ttk
import tkinter as tk

from ..config import ConfigError, Settings, TOKEN_HINT, load_settings, require_vk_token
from ..groups import parse_sources_text
from ..logsetup import setup_logging
from ..menu_parser import ProgressEvent
from ..runner import AI_NOT_CONFIGURED_MESSAGE, ai_configured, run_stage1
from ..stage2.comparator import Stage2Options, run_stage2
from ..stage2.report import save_report as save_stage2_report
from ..vk_client import VKAuthError, VKMethodUnavailableError
from . import model

APP_TITLE = "Парсер меню кафе — ВКонтакте и сайты"
PHOTO_W, PHOTO_H = 360, 280
LOG_MAX_LINES = 5000

DEFAULT_GROUPS_TEXT = (
    "# Список заведений и источников (по одному заведению — обычная строка или секция [Название]).\n"
    "# Обычная строка: сообщество ВК, сайт с меню или файл меню (картинка/PDF).\n"
    "# Примеры строк: https://vk.com/name, vk.com/name, name, @name, 464371\n"
    "#                 https://shef-lavash.ru/products, menu_pic/na_ogne_1.jpg\n"
    "# Заведение с несколькими источниками (меню объединяются):\n"
    "#   [На огне]\n"
    "#   vk = https://vk.ru/na_ogne\n"
    "#   web = https://na-ogne.com/\n"
    "#   menu = menu_pic/na_ogne_1.jpg\n"
    "#   menu = menu_pic/na_ogne_2.jpg\n"
)


class ParsingCancelled(Exception):
    """Пользователь нажал «Остановить» — прерываем парсинг после текущего шага."""


class Stage2Cancelled(Exception):
    """Пользователь нажал «Остановить» — прерываем сравнение после текущего шага."""


def _enable_dpi_awareness() -> None:
    """Чёткий текст на мониторах с масштабированием Windows (до создания окна Tk)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001 — старые версии Windows
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:  # noqa: BLE001
        pass


class CafeParserApp:
    """Главное окно приложения."""

    def __init__(self, root: tk.Tk, settings: Settings, *, client_factory=None, fetch_bytes=None, ai_client_factory=None, web_fetcher_factory=None):
        self.root = root
        self.settings = settings
        self._client_factory = client_factory
        self._fetch_bytes = fetch_bytes
        self._ai_client_factory = ai_client_factory
        self._web_fetcher_factory = web_fetcher_factory
        self._queue: queue.Queue = queue.Queue()
        self._worker: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._stage2_report: dict | None = None
        self._stage2_worker: threading.Thread | None = None
        self._stage2_stop = threading.Event()
        self._tree_items: dict[str, tuple[str, object]] = {}
        self._menus: list[dict] = []
        self._venues: list[model.VenueNode] = []
        self._current_dish: dict | None = None
        self._current_photos: list[dict] = []
        self._photo_index = 0
        self._photo_image = None  # держим ссылку на ImageTk.PhotoImage
        self._group_total = 0
        self._groups_started = 0
        self._full_cycle_active = False
        self._price_report: dict | None = None
        self._price_dish_by_iid: dict[str, str] = {}
        self._price_venue_cols: dict[str, str] = {}
        self._price_current_sort: str | None = None
        self._price_updating = False

        root.title(APP_TITLE)
        root.geometry("1300x860")
        root.minsize(1060, 700)

        self._build_ui()
        self._load_groups_into_editor()
        self.reload_menus()
        self.reload_stage2()
        self.reload_prices()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(80, self._drain_queue)

    # ================================================================== построение интерфейса

    def _build_ui(self) -> None:
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=8, pady=(8, 4))
        self.tab_parse = ttk.Frame(self.notebook, padding=10)
        self.tab_menu = ttk.Frame(self.notebook, padding=10)
        self.tab_prices = ttk.Frame(self.notebook, padding=10)
        self.tab_top = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(self.tab_parse, text="  Парсинг  ")
        self.notebook.add(self.tab_menu, text="  Меню  ")
        self.notebook.add(self.tab_prices, text="  Цены  ")
        self.notebook.add(self.tab_top, text="  Рейтинг  ")

        self._build_parse_tab()
        self._build_menu_tab()
        self._build_prices_tab()
        self._build_top_tab()

        self.status_var = tk.StringVar(value="Готово")
        ttk.Label(
            self.root, textvariable=self.status_var, anchor="w", relief="sunken", padding=(10, 4)
        ).pack(fill="x", side="bottom", before=self.notebook)

    def _build_parse_tab(self) -> None:
        frame = self.tab_parse
        ttk.Label(
            frame,
            text="Заведения и источники (по одному заведению в строке: ВК, сайт или файл меню; секция [Название] — несколько источников):",
        ).pack(anchor="w")

        file_row = ttk.Frame(frame)
        file_row.pack(fill="x", pady=(4, 0))
        ttk.Label(file_row, text="Файл источников:").pack(side="left")
        self.groups_file_var = tk.StringVar(value="groups.txt")
        self.groups_file_combo = ttk.Combobox(
            file_row, textvariable=self.groups_file_var, values=["groups.txt"], state="readonly", width=24
        )
        self.groups_file_combo.pack(side="left", padx=(4, 0))
        self.groups_file_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_groups_file_selected())
        ttk.Button(file_row, text="⟳", width=3, command=self._refresh_groups_files).pack(side="left", padx=(4, 0))
        ttk.Label(
            file_row, text="(можно разложить по файлам groups.txt, groups_2.txt, groups_3.txt …)"
        ).pack(side="left", padx=(8, 0))

        editor_frame = ttk.Frame(frame)
        editor_frame.pack(fill="x", pady=(4, 8))
        self.groups_text = tk.Text(editor_frame, height=6, wrap="none", font=("Consolas", 10), undo=True)
        esb = ttk.Scrollbar(editor_frame, orient="vertical", command=self.groups_text.yview)
        self.groups_text.configure(yscrollcommand=esb.set)
        self.groups_text.pack(side="left", fill="x", expand=True)
        esb.pack(side="right", fill="y")

        opts = ttk.Frame(frame)
        opts.pack(fill="x", pady=(0, 8))
        self.download_images_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(opts, text="Скачивать фотографии блюд", variable=self.download_images_var).pack(side="left")
        ttk.Label(opts, text="   Лимит блюд на заведение:").pack(side="left", padx=(18, 0))
        self.limit_var = tk.StringVar(value="")
        ttk.Entry(opts, textvariable=self.limit_var, width=7).pack(side="left", padx=(4, 0))
        ttk.Label(opts, text="(пусто — без лимита)").pack(side="left", padx=(4, 0))

        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(0, 8))
        self.start_button = ttk.Button(buttons, text="▶  Запустить парсинг", command=self.start_parsing)
        self.full_cycle_button = ttk.Button(
            buttons, text="▶  Полный цикл: парсинг + рейтинг", command=self.start_full_cycle
        )
        self.stop_button = ttk.Button(buttons, text="■  Остановить", command=self.stop_parsing, state="disabled")
        self.save_groups_button = ttk.Button(
            buttons, text="Сохранить список", command=self.save_groups_file
        )
        self.clear_log_button = ttk.Button(buttons, text="Очистить журнал", command=self.clear_log)
        self.start_button.pack(side="left")
        self.full_cycle_button.pack(side="left", padx=(8, 0))
        self.stop_button.pack(side="left", padx=(8, 0))
        self.save_groups_button.pack(side="left", padx=(24, 0))
        self.clear_log_button.pack(side="right")

        ttk.Label(frame, text="Журнал выполнения:").pack(anchor="w")
        log_frame = ttk.Frame(frame)
        log_frame.pack(fill="both", expand=True, pady=(4, 0))
        self.log_text = tk.Text(
            log_frame,
            wrap="word",
            font=("Consolas", 10),
            state="disabled",
            bg="#1e1e1e",
            fg="#d4d4d4",
            insertbackground="#d4d4d4",
            padx=8,
            pady=6,
        )
        lsb = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=lsb.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        lsb.pack(side="right", fill="y")
        self.log_text.tag_configure("info", foreground="#d4d4d4")
        self.log_text.tag_configure("head", foreground="#4fc1ff", font=("Consolas", 10, "bold"))
        self.log_text.tag_configure("ok", foreground="#6a9955")
        self.log_text.tag_configure("error", foreground="#f14c4c")
        self.log_text.tag_configure("warn", foreground="#d7ba7d")
        self.log_text.tag_configure("summary", foreground="#ffffff", font=("Consolas", 10, "bold"))

        self._log_menu = tk.Menu(self.root, tearoff=0)
        self._log_menu.add_command(label="Копировать выделенное", command=self._copy_log_selection)
        self._log_menu.add_command(label="Очистить журнал", command=self.clear_log)
        self.log_text.bind("<Button-3>", self._show_log_menu)

    def _show_log_menu(self, event) -> None:
        try:
            self._log_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._log_menu.grab_release()

    def _copy_log_selection(self) -> None:
        try:
            text = self.log_text.get("sel.first", "sel.last")
        except tk.TclError:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)

    def _build_menu_tab(self) -> None:
        frame = self.tab_menu
        top = ttk.Frame(frame)
        top.pack(fill="x", pady=(0, 8))
        ttk.Button(top, text="⟳  Обновить", command=self.reload_menus).pack(side="left")
        ttk.Label(top, text="   Группировка:").pack(side="left")
        self.group_mode_var = tk.StringVar(value=model.GROUP_MODE_LABELS[model.GROUP_ALBUMS])
        self.group_combo = ttk.Combobox(
            top,
            textvariable=self.group_mode_var,
            values=list(model.GROUP_MODE_LABELS.values()),
            state="readonly",
            width=26,
        )
        self.group_combo.pack(side="left", padx=(4, 0))
        self.group_combo.bind("<<ComboboxSelected>>", lambda _e: self._rebuild_hierarchy())
        ttk.Label(top, text="   Поиск по названию блюда:").pack(side="left", padx=(18, 0))
        self.search_var = tk.StringVar(value="")
        ttk.Entry(top, textvariable=self.search_var, width=26).pack(side="left", padx=(4, 0))
        self.search_var.trace_add("write", lambda *_: self._refresh_tree())

        paned = ttk.PanedWindow(frame, orient="horizontal")
        paned.pack(fill="both", expand=True)
        left = ttk.Frame(paned)
        right = ttk.Frame(paned, padding=(12, 0, 0, 0))
        paned.add(left, weight=3)
        paned.add(right, weight=2)

        self.tree = ttk.Treeview(left, show="tree", selectmode="browse")
        tsb = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=tsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        tsb.pack(side="right", fill="y")
        self.tree.tag_configure("venue", font=("Segoe UI", 11, "bold"))
        self.tree.tag_configure("category", font=("Segoe UI", 10, "bold"), foreground="#1f4e79")
        self.tree.tag_configure("dish", font=("Segoe UI", 10))
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.tree.bind("<Double-1>", self._on_tree_activate)
        self.tree.bind("<Return>", self._on_tree_activate)

        self._build_detail_panel(right)

    def _build_detail_panel(self, parent: ttk.Frame) -> None:
        self.photo_holder = tk.Frame(
            parent, width=PHOTO_W + 4, height=PHOTO_H + 4, bg="#f3f3f3", highlightbackground="#c8c8c8",
            highlightthickness=1,
        )
        self.photo_holder.pack(anchor="w")
        self.photo_holder.pack_propagate(False)
        self.photo_label = tk.Label(
            self.photo_holder,
            text="Выберите блюдо в списке слева",
            bg="#f3f3f3",
            fg="#888888",
            font=("Segoe UI", 10),
            image=None,
            compound="center",
        )
        self.photo_label.pack(fill="both", expand=True)

        nav = ttk.Frame(parent)
        nav.pack(fill="x", pady=(4, 6))
        self.prev_photo_button = ttk.Button(nav, text="◀", width=3, command=lambda: self._step_photo(-1), state="disabled")
        self.next_photo_button = ttk.Button(nav, text="▶", width=3, command=lambda: self._step_photo(+1), state="disabled")
        self.photo_counter_var = tk.StringVar(value="")
        self.prev_photo_button.pack(side="left")
        ttk.Label(nav, textvariable=self.photo_counter_var).pack(side="left", padx=8)
        self.next_photo_button.pack(side="left")

        self.title_var = tk.StringVar(value="")
        tk.Label(
            parent, textvariable=self.title_var, font=("Segoe UI", 13, "bold"), anchor="w", justify="left",
            wraplength=430, bg=self.root.cget("bg"),
        ).pack(fill="x", anchor="w")
        self.price_var = tk.StringVar(value="")
        tk.Label(
            parent, textvariable=self.price_var, font=("Segoe UI", 12, "bold"), anchor="w", justify="left",
            fg="#8b1a1a", wraplength=430, bg=self.root.cget("bg"),
        ).pack(fill="x", anchor="w", pady=(2, 4))
        self.meta_var = tk.StringVar(value="")
        tk.Label(
            parent, textvariable=self.meta_var, font=("Segoe UI", 10), anchor="w", justify="left",
            wraplength=430, bg=self.root.cget("bg"),
        ).pack(fill="x", anchor="w", pady=(0, 6))

        ttk.Label(parent, text="Описание:").pack(anchor="w")
        desc_frame = ttk.Frame(parent)
        desc_frame.pack(fill="both", expand=True, pady=(2, 6))
        self.desc_text = tk.Text(
            desc_frame, height=7, wrap="word", font=("Segoe UI", 10), state="disabled", relief="solid",
            borderwidth=1, padx=6, pady=4,
        )
        dsb = ttk.Scrollbar(desc_frame, orient="vertical", command=self.desc_text.yview)
        self.desc_text.configure(yscrollcommand=dsb.set)
        self.desc_text.pack(side="left", fill="both", expand=True)
        dsb.pack(side="right", fill="y")

        link_row = ttk.Frame(parent)
        link_row.pack(fill="x")
        self.link_button = ttk.Button(link_row, text="Открыть товар в ВК", command=self._open_link, state="disabled")
        self.link_button.pack(side="left")
        self.link_var = tk.StringVar(value="")
        tk.Label(
            link_row, textvariable=self.link_var, font=("Segoe UI", 8), fg="#777777", anchor="w",
        ).pack(side="left", padx=(8, 0), fill="x", expand=True)

    # ================================================================== вкладка «Парсинг»

    def _refresh_groups_files(self) -> None:
        """Пересканирует корень проекта на файлы groups*.txt и обновляет список выбора."""
        names = model.list_source_files(self.settings.project_root)
        self.groups_file_combo.configure(values=names)
        if self.groups_file_var.get() not in names:
            self.groups_file_var.set(names[0] if names else "groups.txt")
        self._update_save_button_text()

    def _selected_groups_path(self) -> Path:
        name = self.groups_file_var.get().strip() or "groups.txt"
        if Path(name).name != name:  # только имя файла в корне проекта, без путей
            name = Path(name).name
            self.groups_file_var.set(name)
        return self.settings.project_root / name

    def _update_save_button_text(self) -> None:
        self.save_groups_button.configure(text=f"Сохранить список в {self.groups_file_var.get()}")

    def _load_groups_into_editor(self, *, log: bool = False) -> None:
        self._refresh_groups_files()
        path = self._selected_groups_path()
        text = DEFAULT_GROUPS_TEXT if path.name == "groups.txt" else ""
        if path.is_file():
            try:
                text = path.read_text(encoding="utf-8-sig")
            except OSError:
                pass
        self.groups_text.delete("1.0", "end")
        self.groups_text.insert("1.0", text)
        self._update_save_button_text()
        if log:
            self._append_log(f"Загружен список источников: {path.name}", "info")

    def _on_groups_file_selected(self) -> None:
        self._load_groups_into_editor(log=True)

    def save_groups_file(self) -> None:
        path = self._selected_groups_path()
        text = self.groups_text.get("1.0", "end").rstrip() + "\n"
        try:
            path.write_text(text, encoding="utf-8")
        except OSError as exc:
            messagebox.showerror(APP_TITLE, f"Не удалось сохранить {path.name}:\n{exc}")
            return
        self._refresh_groups_files()
        self._append_log(f"Список групп сохранён: {path}", "ok")

    def _append_log(self, text: str, tag: str = "info") -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text + "\n", (tag,))
        line_count = int(self.log_text.index("end-1c").split(".")[0])
        if line_count > LOG_MAX_LINES:
            self.log_text.delete("1.0", f"{line_count - LOG_MAX_LINES + 1}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def start_parsing(self) -> None:
        self._start_parse_cycle(full_cycle=False)

    def start_full_cycle(self) -> None:
        """Полный цикл по одной кнопке: парсинг всех источников, затем сразу рейтинг (этап 2)."""
        self._start_parse_cycle(full_cycle=True)

    def _start_parse_cycle(self, *, full_cycle: bool) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        if self._stage2_worker is not None and self._stage2_worker.is_alive():
            self._append_log("Идёт построение рейтинга — дождитесь завершения или остановите его.", "warn")
            return
        try:
            tasks = parse_sources_text(self.groups_text.get("1.0", "end"))
        except ValueError as exc:
            self._append_log(f"Ошибка в списке групп: {exc}", "error")
            messagebox.showerror(APP_TITLE, f"Ошибка в списке групп:\n{exc}")
            return
        if not tasks:
            self._append_log("Список групп пуст — добавьте хотя бы одно заведение.", "warn")
            messagebox.showwarning(APP_TITLE, "Список групп пуст — добавьте хотя бы одно заведение.")
            return
        limit: int | None = None
        limit_raw = self.limit_var.get().strip()
        if limit_raw:
            try:
                limit = int(limit_raw)
            except ValueError:
                limit = 0
            if limit < 1:
                messagebox.showerror(
                    APP_TITLE,
                    "Лимит блюд должен быть положительным целым числом (или оставьте поле пустым).",
                )
                return
        try:
            if any(task.has_kind("vk") for task in tasks):
                require_vk_token(self.settings)
            if (
                any(task.has_kind("menu") for task in tasks)
                and self._ai_client_factory is None
                and not ai_configured(self.settings)
            ):
                raise ConfigError(AI_NOT_CONFIGURED_MESSAGE)
        except ConfigError as exc:
            self._append_log(f"Ошибка конфигурации: {exc}", "error")
            messagebox.showerror(APP_TITLE, f"Ошибка конфигурации:\n{exc}")
            return
        try:
            setup_logging(self.settings)
        except OSError as exc:
            self._append_log(f"Предупреждение: не удалось открыть лог-файл: {exc}", "warn")

        download_images = bool(self.download_images_var.get())
        self._full_cycle_active = full_cycle
        self._stop_event.clear()
        self._group_total = len(tasks)
        self._groups_started = 0
        self.start_button.configure(state="disabled")
        self.full_cycle_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.status_var.set(f"Парсинг: 0 из {self._group_total}")
        self._append_log("─" * 72, "info")
        self._append_log(
            f"Запуск парсинга: заведений — {len(tasks)}, фото — "
            f"{'скачивать' if download_images else 'не скачивать'}, "
            f"лимит блюд — {limit if limit is not None else 'без лимита'} "
            f"(файл: {self.groups_file_var.get()})",
            "head",
        )
        if full_cycle:
            self._append_log("Полный цикл: после парсинга сразу будет построен рейтинг (этап 2).", "head")
        self._worker = threading.Thread(
            target=self._worker_main,
            args=(tasks, download_images, limit),
            daemon=True,
        )
        self._worker.start()

    def stop_parsing(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            self._stop_event.set()
            self.stop_button.configure(state="disabled")
            self._append_log("Запрошена остановка — завершаем текущее блюдо…", "warn")
            self.status_var.set("Остановка…")
        elif self._full_cycle_active and self._stage2_worker is not None and self._stage2_worker.is_alive():
            self.stop_button.configure(state="disabled")
            self._append_log("Запрошена остановка — завершаем построение рейтинга…", "warn")
            self.stop_stage2()

    def _worker_main(self, identifiers, download_images: bool, limit: int | None) -> None:
        def on_event(event: ProgressEvent) -> None:
            self._queue.put(("event", event))
            if self._stop_event.is_set():
                raise ParsingCancelled()

        try:
            client = self._client_factory() if self._client_factory else None
            web_fetcher = self._web_fetcher_factory() if self._web_fetcher_factory else None
            ai_client = self._ai_client_factory() if self._ai_client_factory else None
            report = run_stage1(
                self.settings,
                identifiers,
                download_images=download_images,
                limit=limit,
                on_event=on_event,
                client=client,
                fetch_bytes=self._fetch_bytes,
                web_fetcher=web_fetcher,
                ai_client=ai_client,
            )
            self._queue.put(("finished", report))
        except ParsingCancelled:
            self._queue.put(("cancelled", None))
        except (VKMethodUnavailableError, VKAuthError) as exc:
            self._queue.put(("fatal_token", exc))
        except Exception as exc:  # noqa: BLE001 — любую ошибку показываем в журнале
            self._queue.put(("fatal", (exc, traceback.format_exc())))

    def _drain_queue(self) -> None:
        try:
            while True:
                kind, payload = self._queue.get_nowait()
                self._handle_message(kind, payload)
        except queue.Empty:
            pass
        try:
            if self.root.winfo_exists():
                self.root.after(80, self._drain_queue)
        except tk.TclError:
            pass  # окно уже закрыто

    def _handle_message(self, kind: str, payload) -> None:
        if kind == "event":
            event: ProgressEvent = payload
            text, tag = model.format_event(event, time.strftime("%H:%M:%S"))
            self._append_log(text, tag)
            if event.kind == "group_started":
                self._groups_started += 1
                self.status_var.set(f"Парсинг: группа {self._groups_started} из {self._group_total}")
            elif event.kind == "page":
                self.status_var.set(f"Парсинг: {event.group} — {event.current} из {event.total} товаров")
            elif event.kind == "group_done":
                self.status_var.set(f"Парсинг: {event.group} — готово ({event.current} товаров)")
        elif kind == "finished":
            report = payload
            self._append_log("", "info")
            self._append_log("ИТОГ:", "summary")
            for index, res in enumerate(report.results, start=1):
                if res.status == "ok":
                    line = (
                        f"  {index}. OK   {res.venue_name} ({res.identifier}): блюд {res.dishes}, "
                        f"фото скачано {res.photos_downloaded}"
                    )
                    if res.photos_failed:
                        line += f", ошибок фото {res.photos_failed}"
                    line += f" → {res.menu_file}"
                    self._append_log(line, "ok")
                else:
                    self._append_log(f"  {index}. ОШИБКА {res.identifier}: {res.error}", "error")
            self._append_log(
                f"Успешно: {report.ok}, с ошибками: {report.failed}. Меню сохранены в {self.settings.menus_dir}",
                "summary",
            )
            self.status_var.set(f"Готово: успешно {report.ok}, с ошибками {report.failed}")
            self._finish_run()
            self.reload_menus()
            if self._full_cycle_active:
                self._start_rating_after_parsing(report)
        elif kind == "cancelled":
            self._append_log("Парсинг остановлен пользователем.", "warn")
            self.status_var.set("Парсинг остановлен")
            self._finish_run()
            self.reload_menus()
            if self._full_cycle_active:
                self._append_log("Полный цикл остановлен на этапе парсинга.", "warn")
                self._finish_full_cycle()
        elif kind == "fatal_token":
            self._append_log(f"Ошибка доступа к VK API: {payload}", "error")
            self._append_log(TOKEN_HINT, "warn")
            self.status_var.set("Ошибка доступа к VK API")
            self._finish_run()
            self._finish_full_cycle()
        elif kind == "fatal":
            exc, tb = payload
            self._append_log(f"Непредвиденная ошибка: {exc!r}", "error")
            self._append_log(str(tb), "error")
            self.status_var.set("Ошибка")
            self._finish_run()
            self._finish_full_cycle()
        elif kind == "s2_event":
            event = payload
            text, tag = model.format_stage2_event(event, time.strftime("%H:%M:%S"))
            self._append_stage2_log(text, tag)
            self.status_var.set(f"Сравнение: {event.message}")
        elif kind == "s2_finished":
            report = payload
            try:
                paths = save_stage2_report(report, self.settings.reports_dir)
                self._append_stage2_log(f"  ✔ Готово: отчёт сохранён — {paths['markdown']}", "ok")
            except OSError as exc:
                self._append_stage2_log(f"  Не удалось сохранить отчёт: {exc}", "error")
            for venue in (report.get("venues") or [])[:3]:
                self._append_stage2_log(
                    f"  {venue.get('rank')}. {venue.get('name')} — {model.fmt_score(venue.get('total_score'))}", "ok"
                )
            self.status_var.set("Сравнение завершено")
            self._finish_stage2()
            self.reload_stage2()
            self.reload_prices()
            if self._full_cycle_active:
                self._append_log("Полный цикл завершён: рейтинг построен (вкладка «Рейтинг»).", "ok")
                self.status_var.set("Полный цикл завершён: парсинг и рейтинг готовы")
                self._finish_full_cycle()
        elif kind == "s2_cancelled":
            self._append_stage2_log("Сравнение остановлено пользователем.", "warn")
            self.status_var.set("Сравнение остановлено")
            self._finish_stage2()
            self.reload_stage2()
            self.reload_prices()
            if self._full_cycle_active:
                self._append_log("Полный цикл остановлен на этапе рейтинга.", "warn")
                self._finish_full_cycle()
        elif kind == "s2_failed":
            exc, tb = payload
            self._append_stage2_log(f"ОШИБКА: {exc}", "error")
            self._append_stage2_log(str(tb), "error")
            self.status_var.set("Ошибка сравнения")
            self._finish_stage2()
            if self._full_cycle_active:
                self._append_log(f"Полный цикл: ошибка построения рейтинга — {exc}", "error")
                self._finish_full_cycle()

    def _start_rating_after_parsing(self, report) -> None:
        """Полный цикл: парсинг завершён → запускаем построение рейтинга (этап 2)."""
        if report.ok <= 0:
            self._append_log(
                "Полный цикл: нет успешно обработанных заведений — рейтинг не строится.", "warn"
            )
            self.status_var.set("Полный цикл: парсинг завершился без результата")
            self._finish_full_cycle()
            return
        self._append_log("Полный цикл: парсинг завершён — построение рейтинга (этап 2)…", "head")
        started = self.start_stage2()
        if started:
            self.start_button.configure(state="disabled")
            self.full_cycle_button.configure(state="disabled")
            self.stop_button.configure(state="normal")
        else:
            self._finish_full_cycle()

    def _finish_full_cycle(self) -> None:
        """Завершение полного цикла: возвращаем кнопки в исходное состояние."""
        self._full_cycle_active = False
        self.start_button.configure(state="normal")
        self.full_cycle_button.configure(state="normal")
        if self._worker is None and (self._stage2_worker is None or not self._stage2_worker.is_alive()):
            self.stop_button.configure(state="disabled")

    def _finish_run(self) -> None:
        self.start_button.configure(state="normal")
        self.full_cycle_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        self._worker = None

    def _finish_stage2(self) -> None:
        self.stage2_start_button.configure(state="normal")
        self.stage2_stop_button.configure(state="disabled")
        self._stage2_worker = None

    def _on_close(self) -> None:
        workers = [
            (self._worker, self._stop_event, "Парсинг"),
            (self._stage2_worker, self._stage2_stop, "Сравнение"),
        ]
        active = [(w, ev, name) for w, ev, name in workers if w is not None and w.is_alive()]
        if active and not messagebox.askokcancel(
            APP_TITLE, f"{active[0][2]} ещё выполняется. Остановить и закрыть окно?"
        ):
            return
        for _worker, stop_event, _name in active:
            stop_event.set()
        self.root.destroy()

    # ================================================================== вкладка «Меню»

    def _current_mode(self) -> str:
        label = self.group_mode_var.get()
        for key, value in model.GROUP_MODE_LABELS.items():
            if value == label:
                return key
        return model.GROUP_ALBUMS

    def reload_menus(self) -> None:
        """Перечитывает data/menus/*.json и перестраивает дерево."""
        self._menus, warnings = model.load_venues(self.settings.menus_dir)
        self._rebuild_hierarchy()
        if warnings:
            self._append_log("Предупреждения при чтении меню: " + "; ".join(warnings), "warn")
        if self._menus:
            total_dishes = sum(len(m.get("dishes") or []) for m in self._menus)
            self.title_var.set("" if self._current_dish else f"Загружено заведений: {len(self._menus)}, блюд: {total_dishes}")

    def _rebuild_hierarchy(self) -> None:
        self._venues = model.build_hierarchy(self._menus, self._current_mode())
        self._refresh_tree()

    def _refresh_tree(self) -> None:
        query = self.search_var.get().strip()
        venues = model.filter_hierarchy(self._venues, query)
        self.tree.delete(*self.tree.get_children())
        self._tree_items.clear()
        open_level = bool(query)
        if not venues:
            text = "Ничего не найдено" if query else "Меню не найдено — запустите парсинг на вкладке «Парсинг»"
            self.tree.insert("", "end", iid="placeholder", text=text, tags=("dish",))
            return
        for vi, venue in enumerate(venues):
            vid = f"v{vi}"
            self.tree.insert(
                "", "end", iid=vid, text=f"{venue.name}  ({venue.dishes_total})", tags=("venue",),
                open=(vi == 0 or open_level),
            )
            self._tree_items[vid] = ("venue", venue)
            for ci, cat in enumerate(venue.categories):
                cid = f"{vid}c{ci}"
                self.tree.insert(vid, "end", iid=cid, text=f"{cat.title}  ({len(cat.dishes)})", tags=("category",), open=open_level)
                self._tree_items[cid] = ("category", cat)
                for di, dish in enumerate(cat.dishes):
                    did = f"{cid}d{di}"
                    self.tree.insert(cid, "end", iid=did, text=model.dish_line(dish), tags=("dish",))
                    self._tree_items[did] = ("dish", dish)

    def _on_tree_select(self, _event=None) -> None:
        selection = self.tree.selection()
        if not selection:
            return
        kind, payload = self._tree_items.get(selection[0], (None, None))
        if kind == "dish":
            self.show_dish(payload)
        elif kind == "category":
            cat: model.CategoryNode = payload
            lines = []
            price_range = model.category_price_range(cat.dishes)
            if price_range:
                lines.append(price_range)
            lines.append(f"Блюд в разделе: {len(cat.dishes)}")
            self._show_summary(cat.title, lines, "\n".join(f"• {model.dish_line(d)}" for d in cat.dishes))
        elif kind == "venue":
            venue: model.VenueNode = payload
            lines = [
                f"Блюд: {venue.dishes_total}",
                f"Разделов: {len(venue.categories)}",
                f"Файл: {venue.file}",
                f"Обновлено: {venue.parsed_at}",
            ]
            body = "\n".join(f"• {c.title} — {len(c.dishes)}" for c in venue.categories)
            self._show_summary(venue.name, lines, body)

    def _on_tree_activate(self, _event=None) -> str:
        selection = self.tree.selection()
        if selection:
            kind, payload = self._tree_items.get(selection[0], (None, None))
            if kind == "dish":
                self._open_url(str(payload.get("url") or ""))
                return "break"
            # двойной клик по заведению/категории — раскрыть/свернуть
            self.tree.item(selection[0], open=not self.tree.item(selection[0], "open"))
        return "break"

    def _open_link(self) -> None:
        if self._current_dish:
            self._open_url(str(self._current_dish.get("url") or ""))

    @staticmethod
    def _open_url(url: str) -> None:
        if url.startswith("http"):
            try:
                webbrowser.open(url)
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _set_text(widget: tk.Text, text: str) -> None:
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", text)
        widget.configure(state="disabled")

    def _show_summary(self, title: str, lines: list[str], body: str = "") -> None:
        self._current_dish = None
        self._current_photos = []
        self._photo_index = 0
        self._photo_image = None
        self.photo_label.configure(image="", text="")
        self.photo_counter_var.set("")
        self.prev_photo_button.configure(state="disabled")
        self.next_photo_button.configure(state="disabled")
        self.title_var.set(title)
        self.price_var.set("")
        self.meta_var.set("\n".join(lines))
        self._set_text(self.desc_text, body)
        self.link_button.configure(state="disabled")
        self.link_var.set("")

    def show_dish(self, dish: dict) -> None:
        """Показывает полное описание блюда в правой панели."""
        self._current_dish = dish
        self._current_photos = list(dish.get("photos") or [])
        self._photo_index = 0
        self.title_var.set(str(dish.get("title") or "Без названия"))
        price = model.format_price(dish)
        old = model.format_old_price(dish)
        self.price_var.set(f"{price}    ({old})" if old else price)
        lines = [
            f"{label}: {value}"
            for label, value in model.dish_details(dish)
            if label not in ("Название", "Цена", "Старая цена")
        ]
        self.meta_var.set("\n".join(lines))
        description = str(dish.get("description") or "").strip()
        self._set_text(self.desc_text, description or "Описание отсутствует")
        url = str(dish.get("url") or "")
        is_vk = "vk.com/" in url or "vk.ru/" in url
        self.link_button.configure(
            text="Открыть товар в ВК" if is_vk else "Открыть на сайте",
            state="normal" if url else "disabled",
        )
        self.link_var.set(url)
        self._show_photo(0)

    def _step_photo(self, delta: int) -> None:
        if not self._current_photos:
            return
        self._show_photo((self._photo_index + delta) % len(self._current_photos))

    def _show_photo(self, index: int) -> None:
        self._photo_image = None
        photos = self._current_photos
        count = len(photos)
        if not photos:
            self.photo_label.configure(image="", text="Фото отсутствует")
        else:
            index %= count
            self._photo_index = index
            photo = photos[index]
            local = photo.get("local_path")
            path = Path(local) if local else None
            if path is not None and not path.is_absolute():
                path = self.settings.project_root / path
            if path is not None and path.is_file():
                try:
                    from PIL import Image, ImageTk

                    with Image.open(path) as img:
                        img = img.convert("RGB")
                        img.thumbnail((PHOTO_W, PHOTO_H), Image.LANCZOS)
                        self._photo_image = ImageTk.PhotoImage(img)
                    self.photo_label.configure(image=self._photo_image, text="")
                except Exception as exc:  # noqa: BLE001
                    self.photo_label.configure(image="", text=f"Не удалось открыть фото:\n{exc}")
            elif photo.get("downloaded") is False and local:
                self.photo_label.configure(image="", text="Фото не скачано (ошибка загрузки)")
            else:
                self.photo_label.configure(
                    image="",
                    text="Фото не скачано.\nВключите «Скачивать фотографии блюд» и перезапустите парсинг.",
                )
        self.photo_counter_var.set(f"Фото {index + 1} из {count}" if count else "")
        state = "normal" if count > 1 else "disabled"
        self.prev_photo_button.configure(state=state)
        self.next_photo_button.configure(state=state)


    # ================================================================== вкладка «Цены» (общие блюда)

    def _build_prices_tab(self) -> None:
        frame = self.tab_prices
        top = ttk.Frame(frame)
        top.pack(fill="x", pady=(0, 6))
        ttk.Button(top, text="⟳  Обновить", command=self.reload_prices).pack(side="left")
        ttk.Label(top, text="   Показывать:").pack(side="left", padx=(18, 0))
        self.price_mode_var = tk.StringVar(value=model.PRICE_MODE_PRICE)
        ttk.Radiobutton(
            top, text="Цены", variable=self.price_mode_var, value=model.PRICE_MODE_PRICE,
            command=self._on_price_mode_changed,
        ).pack(side="left", padx=(4, 0))
        ttk.Radiobutton(
            top, text="Цена за грамм", variable=self.price_mode_var, value=model.PRICE_MODE_PER_GRAM,
            command=self._on_price_mode_changed,
        ).pack(side="left", padx=(4, 0))
        ttk.Label(top, text="   Сортировать заведения по блюду:").pack(side="left", padx=(18, 0))
        self.price_sort_var = tk.StringVar(value=model.NO_SORT_LABEL)
        self.price_sort_combo = ttk.Combobox(
            top, textvariable=self.price_sort_var, values=[model.NO_SORT_LABEL],
            state="readonly", width=34,
        )
        self.price_sort_combo.pack(side="left", padx=(4, 0))
        self.price_sort_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_price_sort_selected())

        self.price_hint_var = tk.StringVar(value="")
        ttk.Label(frame, textvariable=self.price_hint_var, foreground="#555555", wraplength=1200).pack(
            anchor="w", pady=(0, 6)
        )

        table_frame = ttk.Frame(frame)
        table_frame.pack(fill="both", expand=True)
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)
        self.price_tree = ttk.Treeview(table_frame, columns=("dish", "avg"), show="headings", selectmode="browse")
        vsb = ttk.Scrollbar(table_frame, orient="vertical", command=self.price_tree.yview)
        hsb = ttk.Scrollbar(table_frame, orient="horizontal", command=self.price_tree.xview)
        self.price_tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.price_tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        self.price_tree.bind("<<TreeviewSelect>>", self._on_price_select)

    def reload_prices(self) -> None:
        """Перечитывает отчёт этапа 2 и перестраивает таблицу цен на общие блюда."""
        self._price_report = model.load_stage2_report(self.settings.reports_dir)
        names: list[str] = []
        for concept in (self._price_report or {}).get("common_dishes") or []:
            if isinstance(concept, dict):
                name = str(concept.get("name") or "").strip()
                if name and name not in names:
                    names.append(name)
        self.price_sort_combo.configure(values=[model.NO_SORT_LABEL] + names)
        current = self.price_sort_var.get()
        sort_by = current if current in names else None
        self._render_price_table(sort_by)

    def _render_price_table(self, sort_by: str | None = None) -> None:
        mode = self.price_mode_var.get()
        if mode not in model.PRICE_MODES:
            mode = model.PRICE_MODE_PRICE
        table = model.build_price_table(self._price_report, sort_by=sort_by, mode=mode)
        per_gram = table.get("mode") == model.PRICE_MODE_PER_GRAM
        average_header = table.get("average_header") or "Средняя цена"
        self._price_updating = True
        try:
            tree = self.price_tree
            tree.delete(*tree.get_children())
            self._price_dish_by_iid = {}
            self._price_venue_cols = {}
            self._price_current_sort = table.get("sort_by")
            self.price_sort_var.set(table.get("sort_by") or model.NO_SORT_LABEL)

            if not table["rows"]:
                if self._price_report is None:
                    self.price_hint_var.set(
                        "Отчёт этапа 2 ещё не сформирован — запустите сравнение на вкладке «Рейтинг», "
                        "чтобы найти общие блюда и сравнить цены."
                    )
                else:
                    self.price_hint_var.set(
                        "В отчёте нет общих блюд — запустите сравнение с ИИ на вкладке «Рейтинг»."
                    )
                tree.configure(columns=("dish", "avg"), displaycolumns=("dish", "avg"))
                tree.heading("dish", text="Блюдо", anchor="w")
                tree.heading("avg", text=average_header, anchor="center")
                tree.column("dish", width=260, minwidth=140, anchor="w", stretch=False)
                tree.column("avg", width=140, minwidth=110, anchor="center", stretch=False)
                return

            venues = table["venues"]
            venue_cols = [f"v{index}" for index in range(len(venues))]
            for venue, col in zip(venues, venue_cols):
                self._price_venue_cols[venue["key"]] = col
            columns = ["dish", *venue_cols, "avg"]
            display = ["dish", *[self._price_venue_cols[venue["key"]] for venue in venues], "avg"]
            tree.configure(columns=columns, displaycolumns=display)

            tree.heading("dish", text="Блюдо", anchor="w")
            tree.heading("avg", text=average_header, anchor="center")
            # ширины колонок подгоняем под окно, чтобы последняя колонка была видна без прокрутки
            dish_width, avg_width, available = 230, 130, 1240
            venue_width = max(110, min(160, (available - dish_width - avg_width) // max(1, len(venues))))
            tree.column("dish", width=dish_width, minwidth=150, anchor="w", stretch=False)
            tree.column("avg", width=avg_width, minwidth=110, anchor="center", stretch=False)
            for venue, col in zip(venues, venue_cols):
                tree.heading(col, text=venue["name"], anchor="center")
                tree.column(col, width=venue_width, minwidth=110, anchor="center", stretch=False)

            for index, row in enumerate(table["rows"]):
                iid = f"p{index}"
                values = (
                    [row["name"]]
                    + [row["cells"].get(venue["key"], "") for venue in venues]
                    + [row["average_text"]]
                )
                tree.insert("", "end", iid=iid, values=values)
                self._price_dish_by_iid[iid] = row["name"]

            if table["sort_by"]:
                if per_gram:
                    self.price_hint_var.set(
                        f"Сортировка: заведения по цене за грамм блюда «{table['sort_by']}» — от дешёвой "
                        "к дорогой; блюда без веса не участвуют. Выберите другую строку или сбросьте "
                        "сортировку в списке выше."
                    )
                else:
                    self.price_hint_var.set(
                        f"Сортировка: заведения по цене блюда «{table['sort_by']}» — от дешёвой к дорогой. "
                        "Выберите другую строку или сбросьте сортировку в списке выше."
                    )
                for iid, dish_name in self._price_dish_by_iid.items():
                    if dish_name == table["sort_by"]:
                        tree.selection_set(iid)
                        tree.see(iid)
                        break
            elif per_gram:
                self.price_hint_var.set(
                    "Показана цена за грамм (только блюда с указанным весом; без веса заведение "
                    "не выводится). Кликните по строке с блюдом, чтобы отсортировать заведения по цене "
                    "за грамм; колонка «Средняя цена/г» всегда последняя."
                )
            else:
                self.price_hint_var.set(
                    "Кликните по строке с блюдом, чтобы отсортировать заведения по его цене "
                    "(от дешёвой к дорогой); колонка «Средняя цена» всегда последняя."
                )
        finally:
            self._price_updating = False

    def _on_price_mode_changed(self) -> None:
        current = self.price_sort_var.get()
        sort_by = None if current == model.NO_SORT_LABEL else current
        self._render_price_table(sort_by)

    def _on_price_sort_selected(self) -> None:
        value = self.price_sort_var.get()
        self._render_price_table(None if value == model.NO_SORT_LABEL else value)

    def _on_price_select(self, _event=None) -> None:
        if self._price_updating:
            return
        selection = self.price_tree.selection()
        if not selection:
            return
        dish_name = self._price_dish_by_iid.get(selection[0])
        if not dish_name or dish_name == self._price_current_sort:
            return
        self._render_price_table(dish_name)

    # ================================================================== вкладка «Рейтинг» (этап 2)

    def _build_top_tab(self) -> None:
        frame = self.tab_top
        top = ttk.Frame(frame)
        top.pack(fill="x", pady=(0, 8))
        self.stage2_start_button = ttk.Button(top, text="▶  Запустить сравнение", command=self.start_stage2)
        self.stage2_stop_button = ttk.Button(top, text="■  Остановить", command=self.stop_stage2, state="disabled")
        self.stage2_use_ai_var = tk.BooleanVar(value=True)
        self.stage2_use_ai_check = ttk.Checkbutton(
            top, text="Использовать ИИ (PlusVibe)", variable=self.stage2_use_ai_var
        )
        self.stage2_start_button.pack(side="left")
        self.stage2_stop_button.pack(side="left", padx=(8, 0))
        self.stage2_use_ai_check.pack(side="left", padx=(18, 0))
        ttk.Label(top, text=f"Модель: {self.settings.plusvibe_model or 'не настроена'}").pack(side="left", padx=(12, 0))
        ttk.Button(top, text="⟳  Обновить", command=self.reload_stage2).pack(side="right")

        log_frame = ttk.Frame(frame)
        log_frame.pack(fill="x", side="bottom", pady=(8, 0))
        self.stage2_log_text = tk.Text(
            log_frame, height=6, wrap="word", font=("Consolas", 10), state="disabled",
            bg="#1e1e1e", fg="#d4d4d4", padx=8, pady=4,
        )
        slsb = ttk.Scrollbar(log_frame, orient="vertical", command=self.stage2_log_text.yview)
        self.stage2_log_text.configure(yscrollcommand=slsb.set)
        self.stage2_log_text.pack(side="left", fill="both", expand=True)
        slsb.pack(side="right", fill="y")
        for tag, color in (
            ("info", "#d4d4d4"), ("head", "#4fc1ff"), ("ok", "#6a9955"),
            ("error", "#f14c4c"), ("warn", "#d7ba7d"),
        ):
            self.stage2_log_text.tag_configure(tag, foreground=color)

        paned = ttk.PanedWindow(frame, orient="horizontal")
        paned.pack(fill="both", expand=True)
        left = ttk.Frame(paned)
        right = ttk.Frame(paned, padding=(12, 0, 0, 0))
        paned.add(left, weight=3)
        paned.add(right, weight=2)

        columns = ("rank", "venue", "total") + tuple(model.STAGE2_CRITERIA)
        headers = {"rank": ("№", 34), "venue": ("Заведение", 190), "total": ("Итог", 52)}
        for crit in model.STAGE2_CRITERIA:
            headers[crit] = (model.CRITERIA_LABELS[crit][0], 56)
        headers["balance"] = ("Сбаланс.", 62)
        headers["description_detail"] = ("Описан.", 56)
        headers["description_quality"] = ("Кач. опис.", 68)
        headers["photo_quality"] = ("Кач. фото", 64)
        self.stage2_tree = ttk.Treeview(left, columns=columns, show="headings", selectmode="browse")
        for col in columns:
            title, width = headers[col]
            self.stage2_tree.heading(col, text=title)
            self.stage2_tree.column(
                col, width=width, minwidth=width, anchor="w" if col == "venue" else "center", stretch=(col == "venue")
            )
        tree_sb = ttk.Scrollbar(left, orient="vertical", command=self.stage2_tree.yview)
        self.stage2_tree.configure(yscrollcommand=tree_sb.set)
        self.stage2_tree.pack(side="left", fill="both", expand=True)
        tree_sb.pack(side="right", fill="y")
        self.stage2_tree.bind("<<TreeviewSelect>>", lambda _e: self._on_stage2_select())

        detail_frame = ttk.Frame(right)
        detail_frame.pack(fill="both", expand=True)
        self.stage2_details_text = tk.Text(
            detail_frame, width=42, wrap="word", font=("Segoe UI", 10), state="disabled", relief="solid",
            borderwidth=1, padx=8, pady=6,
        )
        dsb = ttk.Scrollbar(detail_frame, orient="vertical", command=self.stage2_details_text.yview)
        self.stage2_details_text.configure(yscrollcommand=dsb.set)
        self.stage2_details_text.pack(side="left", fill="both", expand=True)
        dsb.pack(side="right", fill="y")

    def _append_stage2_log(self, text: str, tag: str = "info") -> None:
        self.stage2_log_text.configure(state="normal")
        self.stage2_log_text.insert("end", text + "\n", (tag,))
        self.stage2_log_text.see("end")
        self.stage2_log_text.configure(state="disabled")

    def reload_stage2(self) -> None:
        """Загружает последний отчёт этапа 2 (data/reports/stage2_latest.json) и заполняет таблицу."""
        self._stage2_report = model.load_stage2_report(self.settings.reports_dir)
        self.stage2_tree.delete(*self.stage2_tree.get_children())
        report = self._stage2_report
        if not report:
            self._set_text(
                self.stage2_details_text,
                "Отчёт ещё не сформирован.\n\n"
                "Нажмите «Запустить сравнение»: программа рассчитает показатели без ИИ "
                "(число блюд, категорий, описаний и др.), попросит ИИ оценить сбалансированность ассортимента "
                "и подробность описаний, найдёт общие блюда и сравнит их цены, цену за грамм, качество описания "
                "и фото — и построит топ заведений.",
            )
            return
        for row in model.stage2_table_rows(report):
            self.stage2_tree.insert(
                "", "end", iid=row["iid"],
                values=[row["rank"], row["venue"], row["total"]] + [row[c] for c in model.STAGE2_CRITERIA],
            )
        self._set_text(
            self.stage2_details_text,
            f"Отчёт от {report.get('generated_at', '—')} (модель ИИ: {report.get('model') or 'не использовалась'}).\n"
            "Выберите заведение в таблице слева, чтобы посмотреть расшифровку баллов и общие блюда.",
        )

    def _on_stage2_select(self) -> None:
        if not self._stage2_report:
            return
        selection = self.stage2_tree.selection()
        if not selection:
            return
        self._set_text(self.stage2_details_text, model.stage2_venue_details(self._stage2_report, selection[0]))

    def start_stage2(self) -> bool:
        if self._stage2_worker is not None and self._stage2_worker.is_alive():
            return False
        use_ai = bool(self.stage2_use_ai_var.get())
        if use_ai and self._ai_client_factory is None and not (
            self.settings.plusvibe_token and self.settings.plusvibe_base_url and self.settings.plusvibe_model
        ):
            self._append_stage2_log("ИИ-шлюз не настроен (PLUSVIBE_*) — сравнение будет выполнено без ИИ.", "warn")
            use_ai = False
        try:
            setup_logging(self.settings)
        except OSError:
            pass
        options = Stage2Options(use_ai=use_ai)
        self._stage2_stop.clear()
        self.stage2_start_button.configure(state="disabled")
        self.stage2_stop_button.configure(state="normal")
        self.status_var.set("Сравнение: подготовка…")
        self._append_stage2_log("─" * 72, "info")
        header = f"Запуск сравнения: ИИ — {'вкл' if use_ai else 'выкл'}"
        if use_ai and self.settings.plusvibe_model:
            header += f", модель — {self.settings.plusvibe_model}"
        self._append_stage2_log(header, "head")
        self._stage2_worker = threading.Thread(target=self._stage2_worker_main, args=(options,), daemon=True)
        self._stage2_worker.start()
        return True

    def stop_stage2(self) -> None:
        if self._stage2_worker is not None and self._stage2_worker.is_alive():
            self._stage2_stop.set()
            self.stage2_stop_button.configure(state="disabled")
            self._append_stage2_log("Запрошена остановка — завершаем текущий шаг…", "warn")
            self.status_var.set("Остановка…")

    def _stage2_worker_main(self, options: Stage2Options) -> None:
        def on_event(event) -> None:
            self._queue.put(("s2_event", event))
            if self._stage2_stop.is_set():
                raise Stage2Cancelled()

        try:
            ai = self._ai_client_factory() if self._ai_client_factory else None
            report = run_stage2(self.settings, options=options, on_event=on_event, ai_client=ai)
            self._queue.put(("s2_finished", report))
        except Stage2Cancelled:
            self._queue.put(("s2_cancelled", None))
        except Exception as exc:  # noqa: BLE001 — любую ошибку показываем в журнале
            self._queue.put(("s2_failed", (exc, traceback.format_exc())))

    # ====================================================================== запуск и самопроверка


def _live_vk_probe(settings: Settings) -> dict:
    """Живой запрос к VK API из приложения: проверяет HTTPS/requests (важно для собранного .exe)."""
    from ..runner import make_client

    identifiers: list[str] = []
    try:
        tasks = parse_sources_text(settings.groups_file.read_text(encoding="utf-8-sig"))
        identifiers = [source.value for task in tasks for source in task.sources if source.kind == "vk"]
    except (OSError, ValueError):
        pass
    identifier = identifiers[0] if identifiers else "shef_lavash"
    try:
        client = make_client(settings)
        group = client.resolve_group(identifier)
        owner_id = -abs(int(group["id"]))
        page = next(client.iter_market_pages(owner_id), None)
        return {
            "ok": True,
            "identifier": identifier,
            "group": group.get("name"),
            "items_total": page.total if page else 0,
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "identifier": identifier, "error": repr(exc)}


def run_self_test(
    settings: Settings,
    report_path: Path,
    screenshot_path: str | None = None,
    live_check: bool = False,
    root: tk.Misc | None = None,
) -> int:
    """Проверка сборки: открыть окно, загрузить меню, выбрать блюдо и записать отчёт."""
    _enable_dpi_awareness()
    own_root = root is None
    if own_root:
        root = tk.Tk()
        root.geometry("1300x860+40+40")
    app = CafeParserApp(root, settings)
    root.update_idletasks()
    root.update()

    dish_iids = [iid for iid, (kind, _) in app._tree_items.items() if kind == "dish"]
    selected_title = None
    if dish_iids:
        app.notebook.select(app.tab_menu)
        app.tree.item(dish_iids[0].split("d")[0], open=True)
        app.tree.selection_set(dish_iids[0])
        app.tree.see(dish_iids[0])
        app._on_tree_select()
        root.update_idletasks()
        root.update()
        selected_title = (app._current_dish or {}).get("title")

    screenshot_error = None
    if screenshot_path:
        try:
            from PIL import ImageGrab

            root.lift()
            try:
                root.attributes("-topmost", True)
            except tk.TclError:
                pass
            time.sleep(0.5)
            root.update()
            x, y = root.winfo_rootx(), root.winfo_rooty()
            w, h = root.winfo_width(), root.winfo_height()
            ImageGrab.grab(bbox=(x, y, x + w, y + h)).save(screenshot_path)
            try:
                root.attributes("-topmost", False)
            except tk.TclError:
                pass
        except Exception as exc:  # noqa: BLE001
            screenshot_error = repr(exc)

    report = {
        "ok": True,
        "app_title": APP_TITLE,
        "project_root": str(settings.project_root),
        "menus_dir": str(settings.menus_dir),
        "tk_version": str(tk.TkVersion),
        "venues": len(app._venues),
        "categories": sum(len(v.categories) for v in app._venues),
        "dish_rows": len(dish_iids),
        "selected_dish": selected_title,
        "photo_loaded": app._photo_image is not None,
        "photo_counter": app.photo_counter_var.get(),
        "stage2_loaded": app._stage2_report is not None,
        "stage2_venues": len((app._stage2_report or {}).get("venues") or []),
        "price_rows": len(app.price_tree.get_children("")),
        "price_venues": len(app._price_venue_cols),
        "screenshot": screenshot_path,
        "screenshot_error": screenshot_error,
    }
    if own_root:
        root.destroy()
    if live_check:
        report["live_vk"] = _live_vk_probe(settings)
    report_path = Path(report_path)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="CafeMenuParser", description=APP_TITLE)
    parser.add_argument("--self-test", action="store_true", help="проверка сборки: открыть окно, загрузить меню и выйти")
    parser.add_argument("--report", metavar="FILE", help="куда записать отчёт самопроверки (по умолчанию self_test_report.json рядом с .exe)")
    parser.add_argument("--screenshot", metavar="FILE", help="сохранить снимок окна при самопроверке")
    parser.add_argument("--live-check", action="store_true", help="в самопроверке сделать живой запрос к VK API")
    args = parser.parse_args(sys.argv[1:] if argv is None else list(argv))

    settings = load_settings()
    if args.self_test:
        report_path = Path(args.report) if args.report else settings.project_root / "self_test_report.json"
        return run_self_test(settings, report_path, args.screenshot, live_check=args.live_check)

    _enable_dpi_awareness()
    root = tk.Tk()
    try:
        CafeParserApp(root, settings)
    except Exception as exc:  # noqa: BLE001
        try:
            messagebox.showerror(APP_TITLE, f"Не удалось запустить приложение:\n{exc}")
        except Exception:  # noqa: BLE001
            pass
        raise
    root.mainloop()
    return 0

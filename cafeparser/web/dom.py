"""Минимальный DOM поверх стандартного html.parser (без внешних зависимостей)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Callable, Iterator

VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
    "param", "source", "track", "wbr",
}
SKIP_TEXT_TAGS = {"script", "style", "noscript", "template", "svg"}


@dataclass(eq=False)
class Node:
    """Элемент HTML-документа. eq=False — сравнение и хеширование по идентичности."""

    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list["Node | str"] = field(default_factory=list)
    parent: "Node | None" = field(default=None, repr=False)

    @property
    def classes(self) -> list[str]:
        return [c.lower() for c in (self.attrs.get("class") or "").split() if c]

    def get(self, name: str, default: str | None = None) -> str | None:
        return self.attrs.get(name.lower(), default)

    def has_class(self, name: str) -> bool:
        return name.lower() in self.classes

    def elements(self) -> Iterator["Node"]:
        """Все элементы-потомки в порядке документа (без самого узла)."""
        for child in self.children:
            if isinstance(child, Node):
                yield child
                yield from child.elements()

    def find_all(
        self,
        tag: str | tuple[str, ...] | set[str] | None = None,
        *,
        attrs: dict[str, str] | None = None,
        pred: Callable[["Node"], bool] | None = None,
    ) -> list["Node"]:
        tags = (tag,) if isinstance(tag, str) else tuple(tag) if tag is not None else None
        result: list[Node] = []
        for node in self.elements():
            if tags is not None and node.tag not in tags:
                continue
            if attrs:
                matches = True
                for key, expected in attrs.items():
                    actual = node.get(key)
                    if expected is None:
                        if actual is None:
                            matches = False
                            break
                    elif (actual or "").strip().lower() != str(expected).strip().lower():
                        matches = False
                        break
                if not matches:
                    continue
            if pred is not None and not pred(node):
                continue
            result.append(node)
        return result

    def find(self, tag: str | tuple[str, ...] | None = None, *, attrs: dict[str, str] | None = None) -> "Node | None":
        found = self.find_all(tag, attrs=attrs)
        return found[0] if found else None

    def ancestors(self) -> Iterator["Node"]:
        current = self.parent
        while current is not None:
            yield current
            current = current.parent

    def text(self, *, skip: tuple[str, ...] = tuple(SKIP_TEXT_TAGS)) -> str:
        """Видимый текст узла (скрипты/стили пропускаются), пробелы схлопнуты."""
        parts: list[str] = []

        def walk(node: Node) -> None:
            for child in node.children:
                if isinstance(child, str):
                    parts.append(child)
                elif child.tag in skip:
                    continue
                elif child.tag == "br":
                    parts.append(" ")
                else:
                    parts.append(" ")
                    walk(child)
                    parts.append(" ")

        walk(self)
        return re.sub(r"\s+", " ", "".join(parts)).strip()

    def raw_text(self) -> str:
        """Весь текст внутри узла без схлопывания (для содержимого script/style)."""
        parts: list[str] = []

        def walk(node: Node) -> None:
            for child in node.children:
                if isinstance(child, str):
                    parts.append(child)
                else:
                    walk(child)

        walk(self)
        return "".join(parts)


class _DomBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#document", {}, [])
        self.stack: list[Node] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        node = Node(tag, {k.lower(): (v or "") for k, v in attrs}, [])
        node.parent = self.stack[-1]
        self.stack[-1].children.append(node)
        if tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        node = Node(tag, {k.lower(): (v or "") for k, v in attrs}, [])
        node.parent = self.stack[-1]
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data: str) -> None:
        if data:
            self.stack[-1].children.append(data)


def parse_html(html: str) -> Node:
    """Разбирает HTML-строку в дерево Node."""
    builder = _DomBuilder()
    try:
        builder.feed(html or "")
        builder.close()
    except Exception:  # noqa: BLE001 — битая разметка не должна ронять парсинг
        pass
    return builder.root

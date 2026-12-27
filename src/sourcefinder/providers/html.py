"""A small HTML tree: enough to find things on shop and search pages, without a dependency."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

from .text import squeeze

_VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())
_HIDDEN = re.compile(r"\bclipped\b|\bsr-only\b|visually-?hidden|a-offscreen", re.IGNORECASE)


@dataclass(slots=True, eq=False)
class Node:
    tag: str
    attrs: dict[str, str]
    parent: Node | None
    children: list[Node | str] = field(default_factory=list)

    def get(self, name: str) -> str:
        return self.attrs.get(name, "")

    @property
    def names(self) -> str:
        """Class and id, for searching with one pattern."""
        return f"{self.get('class')} {self.get('id')}"

    def has_class(self, part: str) -> bool:
        return part in self.get("class").lower()

    def walk(self) -> Iterator[Node]:
        """This element and everything below it, in document order."""
        stack = [self]
        while stack:
            node = stack.pop()
            yield node
            stack.extend(c for c in reversed(node.children) if isinstance(c, Node))

    def ancestors(self) -> Iterator[Node]:
        node = self.parent
        while node is not None:
            yield node
            node = node.parent

    def find(self, wanted: Callable[[Node], bool]) -> Node | None:
        return next((node for node in self.walk() if wanted(node)), None)

    def text(self) -> str:
        """Visible text, without what only screen readers get."""
        parts: list[str] = []
        stack: list[Node | str] = [self]
        while stack:
            node = stack.pop()
            if isinstance(node, str):
                parts.append(node)
            elif node is self or not _HIDDEN.search(node.names):
                stack.extend(reversed(node.children))
        return squeeze(" ".join(parts))


class _Builder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("root", {}, None)
        self._open = self.root
        self._script: str | None = None
        self.linked_data: list[Any] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {k: v or "" for k, v in attrs}
        if tag in ("script", "style"):
            self._script = values.get("type", "") if tag == "script" else ""
            return
        if tag == "li":
            self._close_open_li()
        node = Node(tag, values, self._open)
        self._open.children.append(node)
        if tag not in _VOID:
            self._open = node

    def _close_open_li(self) -> None:
        """HTML lets ``</li>`` be left out."""
        node: Node | None = self._open
        while node is not None and node.tag not in ("ul", "ol"):
            if node.tag == "li" and node.parent is not None:
                self._open = node.parent
                return
            node = node.parent

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._script = None
            return
        node: Node | None = self._open
        while node is not None and node.tag != tag:
            node = node.parent
        if node is not None and node.parent is not None:
            self._open = node.parent

    def handle_data(self, data: str) -> None:
        if self._script is None:
            if not data.isspace():
                self._open.children.append(data)
        elif self._script == "application/ld+json":
            try:
                self.linked_data.append(json.loads(data))
            except ValueError:
                pass


@dataclass(slots=True)
class Document:
    root: Node
    #: Contents of the page's JSON-LD blocks (product data that shops embed for search engines).
    linked_data: list[Any]


def parse(html: str) -> Document:
    builder = _Builder()
    builder.feed(html)
    builder.close()
    return Document(builder.root, builder.linked_data)


def linked_objects(document: Document, kind: str) -> Iterator[dict[str, Any]]:
    """Every JSON-LD object of one type, wherever it is nested."""
    stack: list[Any] = list(document.linked_data)
    while stack:
        value = stack.pop()
        if isinstance(value, list):
            stack.extend(value)
        elif isinstance(value, dict):
            types = value.get("@type")
            if kind == types or (isinstance(types, list) and kind in types):
                yield value
            stack.extend(v for v in value.values() if isinstance(v, dict | list))

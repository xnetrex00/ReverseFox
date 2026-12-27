"""Finding a product by hand: free searches in the user's browser, and taking the link back."""

from __future__ import annotations

import re
from collections.abc import Callable
from urllib.parse import urlsplit

from PySide6.QtCore import QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QVBoxLayout, QWidget

from sourcefinder.identifiers import normalize_asin
from sourcefinder.models import Listing
from sourcefinder.ui.services import Services
from sourcefinder.ui.widgets import button, label, set_tone

_SHORT_HOSTS = {"amzn.eu", "amzn.to", "amzn.asia", "a.co"}
_AMAZON_HOST = re.compile(r"(?:^|\.)amazon\.[a-z.]+$")


def _host(text: str) -> str:
    text = text.strip()
    try:
        return (urlsplit(text if "://" in text else f"https://{text}").hostname or "").lower()
    except ValueError:
        return ""


def link_problem(text: str) -> str:
    """Why the text is not a usable product link, in words the user can act on."""
    host = _host(text)
    if host in _SHORT_HOSTS:
        return "Short links hide the product number. Copy the address of the product page."
    if host == "amazon.de" or host.endswith(".amazon.de"):
        return "This Amazon page is not a product page. Open the product first."
    if _AMAZON_HOST.search(host):
        return f"This link is from {host.removeprefix('www.')}. Open the product on Amazon.de."
    return "This is not an Amazon.de product link."


def is_amazon_text(text: str) -> bool:
    """Whether copied text deserves a reaction. Everything else on the clipboard is ignored."""
    if len(text) > 4000 or "\n" in text.strip() or "://" not in text:
        return False
    host = _host(text)
    return host in _SHORT_HOSTS or bool(_AMAZON_HOST.search(host))


class LinkFinder(QWidget):
    """Search buttons for one listing and a field that takes the Amazon link."""

    found = Signal(str, str)  # listing id, ASIN

    def __init__(self, services: Services) -> None:
        super().__init__()
        self._services = services
        self._listing: Listing | None = None
        self._best = ""
        self.search = button("", self.open_best, "primary")
        self._others = QHBoxLayout()
        self._others.setSpacing(18)
        self.field = QLineEdit()
        self.field.setPlaceholderText("Paste the Amazon link here")
        self.field.setAccessibleName("Amazon link")
        self.field.textChanged.connect(self._text_changed)
        self.field.returnPressed.connect(lambda: self.take(self.field.text()))
        self.message = label("", "muted", 12, wrap=True)
        self.message.setVisible(False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        layout.addWidget(self.search)
        layout.addLayout(self._others)
        layout.addWidget(self.field)
        layout.addWidget(self.message)

    def set_listing(self, listing: Listing) -> None:
        self._listing = listing
        while (entry := self._others.takeAt(0)) is not None:
            if widget := entry.widget():
                widget.hide()
                widget.deleteLater()
        links = self._services.search_links(listing)
        self.search.setVisible(bool(links))
        self._best = ""
        if links:
            name, self._best = links[0]
            self.search.setText(f"Search {name}")
        for name, url in links[1:]:
            self._others.addWidget(button(f"Search {name}", self._opener(url), "link"))
        self._others.addStretch(1)
        self.field.clear()
        self.say("")

    @staticmethod
    def _opener(url: str) -> Callable[[], None]:
        def open_url() -> None:
            if url.startswith("https://"):
                QDesktopServices.openUrl(QUrl(url))

        return open_url

    def open_best(self) -> None:
        self._opener(self._best)()

    def say(self, text: str, tone: str = "muted") -> None:
        self.message.setText(text)
        self.message.setVisible(bool(text))
        set_tone(self.message, tone)

    def _text_changed(self, text: str) -> None:
        if not text.strip():
            self.say("")
        elif self._services.copied_asin(text):  # a complete link needs no extra Enter
            self.take(text)

    def take(self, text: str) -> bool:
        asin = self._services.copied_asin(text) or normalize_asin(text)
        if asin and self._listing:
            self.say("")
            self.found.emit(self._listing.listing_id, asin)
            return True
        self.say(link_problem(text), "bad")
        return False

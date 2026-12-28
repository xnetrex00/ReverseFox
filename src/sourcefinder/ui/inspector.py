"""Review panel: the eBay listing next to the Amazon product, with the reasons for the score."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from sourcefinder.models import (
    Candidate,
    Decision,
    Evidence,
    Listing,
    MatchStatus,
    ReviewItem,
    Verdict,
)
from sourcefinder.ui import theme
from sourcefinder.ui.images import ImageLoader
from sourcefinder.ui.link_finder import LinkFinder
from sourcefinder.ui.picture import Picture
from sourcefinder.ui.results_view import row_color
from sourcefinder.ui.services import Services
from sourcefinder.ui.text import status_label
from sourcefinder.ui.widgets import button, hairline, icon_button, label

#: Largest and smallest edge of a picture, and what the panel needs above and below it.
PICTURE = 232
SMALLEST_PICTURE = 96
AROUND_PICTURE = 330
VERDICT_COLORS = {
    Verdict.SUPPORT: theme.GOOD,
    Verdict.NEUTRAL: theme.NONE,
    Verdict.CONFLICT: theme.BAD,
}
NOT_STATED = "Not stated"


def comparison(listing: Listing, candidate: Candidate) -> list[tuple[str, str, str]]:
    """Attributes that at least one side states, in order of how much they decide."""

    def pack(quantity: int | None) -> str:
        return "" if quantity is None else str(quantity)

    rows = [
        ("GTIN", ", ".join(listing.gtins[:2]), ", ".join(candidate.gtins[:2])),
        ("Brand", listing.brand, candidate.brand),
        ("Model", listing.model, candidate.model),
        ("Part number", listing.mpn, candidate.mpn),
        ("Pack quantity", pack(listing.quantity), pack(candidate.quantity)),
        ("Size", listing.size, candidate.size),
        ("Dimensions", listing.dimensions, candidate.dimensions),
        ("Color", listing.color, candidate.color),
    ]
    return [(name, left or "", right or "") for name, left, right in rows if left or right]


#: In which order the reasons are shown.
_URGENCY = (Verdict.CONFLICT, Verdict.NEUTRAL, Verdict.SUPPORT)


def agrees_fully(evidence: Evidence) -> bool:
    return evidence.verdict is Verdict.SUPPORT and (evidence.score or 0) >= 1


def _clear_layout(layout: QLayout) -> None:
    while (entry := layout.takeAt(0)) is not None:
        if widget := entry.widget():
            widget.hide()
            widget.deleteLater()


class Inspector(QFrame):
    approved = Signal(str, str)
    rejected = Signal(str, str)
    cleared = Signal(str)
    assigned = Signal(str, str)
    closed = Signal()

    def __init__(self, loader: ImageLoader, services: Services) -> None:
        super().__init__()
        self.setProperty("role", "inspector")
        self._loader = loader
        self._item: ReviewItem | None = None
        self._candidates: tuple[Candidate, ...] = ()
        self._shown = 0
        self._decided = False  # until the next product is shown

        self._mark = QLabel()
        self._mark.setFixedSize(8, 8)
        self._status = label(size=14, bold=True)
        self._confidence = label("", "muted")
        close = icon_button("close", "Close")
        close.clicked.connect(lambda _checked=False: self.closed.emit())
        head = QHBoxLayout()
        head.setContentsMargins(20, 10, 10, 8)
        head.setSpacing(9)
        head.addWidget(self._mark)
        head.addWidget(self._status)
        head.addWidget(self._confidence)
        head.addStretch(1)
        head.addWidget(close)

        self._ebay_picture, self._amazon_picture = Picture(PICTURE), Picture(PICTURE)
        self._ebay_title, self._amazon_title = label(wrap=True), label(wrap=True)
        for title in (self._ebay_title, self._amazon_title):
            title.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.MinimumExpanding)
        self._open_ebay = button("Open on eBay", self._visit_ebay, "link")
        self._open_amazon = button("Open on Amazon", self._visit_amazon, "link")
        self._previous = self._arrow("Previous candidate (Left)", -1, Qt.ArrowType.LeftArrow)
        self._next = self._arrow("Next candidate (Right)", 1, Qt.ArrowType.RightArrow)
        self._position = label("", "muted", 12)
        amazon_head = QHBoxLayout()
        amazon_head.setSpacing(2)
        self._amazon_head = label("Amazon.de", "muted", 12)
        amazon_head.addWidget(self._amazon_head)
        amazon_head.addStretch(1)
        for widget in (self._previous, self._position, self._next):
            amazon_head.addWidget(widget)

        pair = QGridLayout()
        pair.setHorizontalSpacing(16)
        pair.setVerticalSpacing(8)
        pair.setColumnStretch(0, 1)
        pair.setColumnStretch(1, 1)
        pair.addWidget(label("eBay", "muted", 12), 0, 0)
        pair.addLayout(amazon_head, 0, 1)
        pair.setRowMinimumHeight(0, 24)
        pair.addWidget(self._ebay_picture, 1, 0)
        pair.addWidget(self._amazon_picture, 1, 1)
        self._empty = label("", "muted", wrap=True)
        pair.addWidget(self._empty, 1, 1, Qt.AlignmentFlag.AlignTop)
        pair.addWidget(self._ebay_title, 2, 0)
        pair.addWidget(self._amazon_title, 2, 1)
        pair.addWidget(self._open_ebay, 3, 0)
        pair.addWidget(self._open_amazon, 3, 1)
        self._pair = pair

        self._reasons = QWidget()
        self._reasons_layout = QVBoxLayout(self._reasons)
        self._reasons_layout.setContentsMargins(0, 0, 0, 0)
        self._reasons_layout.setSpacing(6)

        self._facts = QWidget()
        self._facts_layout = QVBoxLayout(self._facts)
        self._facts_layout.setContentsMargins(0, 0, 0, 0)
        self._facts_layout.setSpacing(0)

        self.finder = LinkFinder(services)
        self.finder.found.connect(self.assigned)

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(20, 4, 8, 20)  # the scroll bar stands beside it
        body_layout.setSpacing(12)
        body_layout.addLayout(pair)
        body_layout.addWidget(self._reasons)
        body_layout.addWidget(self._facts)
        body_layout.addWidget(self.finder)
        body_layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        scroll.setWidget(body)

        self._approve = button("Approve Match (A)", self.approve, "primary")
        self._approve.setToolTip("Export this Amazon product. Ctrl+Z takes it back.")
        self._reject = button("Reject (R)", self.reject)
        self._reject.setToolTip("Leave this product out of the export. Ctrl+Z takes it back.")
        self._undo = button("Undo Decision", self._clear)
        self._actions = QWidget()
        actions = QHBoxLayout(self._actions)
        actions.setContentsMargins(20, 12, 20, 12)
        actions.setSpacing(8)
        for action in (self._approve, self._reject, self._undo):
            actions.addWidget(action, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(head)
        layout.addWidget(scroll, 1)
        layout.addWidget(hairline())
        layout.addWidget(self._actions)

    def resizeEvent(self, _event: Any) -> None:
        self._fit()

    def _fit(self) -> None:
        """Both pictures and what speaks against the match are visible without scrolling."""
        beside = (self.width() - 40 - 16) // 2
        edge = min(beside, self.height() - AROUND_PICTURE, PICTURE)
        for picture in (self._ebay_picture, self._amazon_picture):
            picture.set_edge(max(edge, SMALLEST_PICTURE))
        for column in (0, 1):
            self._pair.setColumnMinimumWidth(column, beside)

    def _arrow(self, name: str, step: int, arrow: Qt.ArrowType) -> QToolButton:
        result = QToolButton()
        result.setText("‹" if arrow is Qt.ArrowType.LeftArrow else "›")
        result.setAccessibleName(name.partition(" (")[0])
        result.setToolTip(name)
        result.setStyleSheet(
            "QToolButton { padding: 0; min-width: 22px; max-width: 22px; min-height: 22px;"
            " max-height: 22px; background: transparent; font-size: 16px; }"
            f"QToolButton:hover {{ background: {theme.RAISED}; }}"
        )
        result.clicked.connect(lambda _checked=False: self._show_candidate(self._shown + step))
        return result

    def step(self, step: int) -> None:
        """To the next or previous candidate, if there is one."""
        if self.isVisible() and 0 <= self._shown + step < len(self._candidates):
            self._show_candidate(self._shown + step)

    # content

    @property
    def listing_id(self) -> str | None:
        return self._item.row.listing_id if self._item else None

    @property
    def candidate(self) -> Candidate | None:
        return self._candidates[self._shown] if self._candidates else None

    def prepare(self, item: ReviewItem) -> None:
        """Load the pictures of a product that is likely to be opened next."""
        found = item.result.candidate
        for urls in (item.listing.image_urls, found.image_urls if found else ()):
            if urls:
                self._loader.request(urls[0], lambda _image: None)

    def forget(self) -> None:
        """Nothing is open any more, so no key may decide anything."""
        self._item, self._candidates = None, ()

    def release(self) -> None:
        """The decision did not go through. The product can be decided again."""
        self._decided = False

    def show_item(self, item: ReviewItem) -> None:
        self._item, self._decided = item, False
        row, result = item.row, item.result
        found = [result.candidate] if result.candidate else []
        found += [c for c in result.alternatives if c.asin not in {f.asin for f in found}]
        self._candidates = tuple(found)
        self._mark.setStyleSheet(f"background: {row_color(row)}; border-radius: 4px;")
        self._status.setText(status_label(row))
        self._confidence.setText(f"{row.confidence:.0f}% confidence" if result.candidate else "")
        self._ebay_title.setText(item.listing.title)
        self._ebay_picture.load(self._loader, item.listing.image_urls, "eBay picture")
        self._open_ebay.setEnabled(row.ebay_url.startswith("https://"))
        self.finder.set_listing(item.listing)
        self.finder.setVisible(
            row.decision is Decision.NONE and row.status is not MatchStatus.EXACT
        )
        chosen = next((i for i, c in enumerate(found) if c.asin == row.asin), 0)
        self._show_candidate(chosen)

    def _show_candidate(self, position: int) -> None:
        item = self._item
        if item is None:
            return
        many = len(self._candidates)
        self._shown = max(0, min(position, many - 1))
        candidate = self.candidate
        for part in (self._previous, self._position, self._next):
            part.setVisible(many > 1)
        self._position.setText(f"{self._shown + 1} of {many}")
        self._previous.setEnabled(self._shown > 0)
        self._next.setEnabled(self._shown < many - 1)
        for widget in (
            self._amazon_head,
            self._amazon_picture,
            self._amazon_title,
            self._open_amazon,
            self._reasons,
            self._facts,
        ):
            widget.setVisible(candidate is not None)
        self._empty.setVisible(candidate is None)
        if candidate is not None:
            self._amazon_title.setText(candidate.title or candidate.asin)
            self._amazon_picture.load(self._loader, candidate.image_urls, "Amazon picture")
        elif item.row.status is MatchStatus.ERROR:
            self._empty.setText(
                item.result.error or item.row.error or "This product could not be checked."
            )
        elif not item.row.searched:
            self._empty.setText("This product was not searched yet.")
        else:
            self._empty.setText("No matching product was found on Amazon.de.")
        self._fill_reasons(item, candidate)
        self._fill_facts(item, candidate)
        self._update_actions(item, candidate)
        self._fit()

    def _fill_facts(self, item: ReviewItem, candidate: Candidate | None) -> None:
        _clear_layout(self._facts_layout)
        rows = [] if candidate is None else comparison(item.listing, candidate)
        if not rows:
            return
        facts = QWidget()
        grid = QGridLayout(facts)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(7)
        grid.setColumnMinimumWidth(0, 92)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 1)
        grid.addWidget(label("eBay", "faint", 12), 0, 1)
        grid.addWidget(label("Amazon.de", "faint", 12), 0, 2)
        for line, (name, left, right) in enumerate(rows, start=1):
            grid.addWidget(label(name, "muted"), line, 0, Qt.AlignmentFlag.AlignTop)
            for column, value in ((1, left), (2, right)):
                cell = label(value or NOT_STATED, "" if value else "faint", wrap=True)
                cell.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                grid.addWidget(cell, line, column, Qt.AlignmentFlag.AlignTop)
        self._facts_layout.addWidget(hairline())
        self._facts_layout.addSpacing(12)
        self._facts_layout.addWidget(facts)

    def _fill_reasons(self, item: ReviewItem, candidate: Candidate | None) -> None:
        """What speaks against the match first. What simply agrees needs only one line."""
        _clear_layout(self._reasons_layout)
        if candidate is None:
            return
        self._reasons_layout.addWidget(hairline())
        self._reasons_layout.addSpacing(6)
        best = item.result.candidate
        if best is None or candidate.asin != best.asin:
            self._reasons_layout.addWidget(
                label(
                    "This is another candidate. The confidence applies to the first one.",
                    "muted",
                    wrap=True,
                )
            )
            return
        agree = [e for e in item.result.evidence if agrees_fully(e)]
        others = [e for e in item.result.evidence if not agrees_fully(e)]
        for evidence in sorted(others, key=lambda e: _URGENCY.index(e.verdict)):
            self._reasons_layout.addWidget(self._reason(evidence))
        if agree:
            names = ", ".join(e.name if e is agree[0] else e.name.lower() for e in agree)
            line = self._reason(Evidence("Same", None, Verdict.SUPPORT, names))
            line.setToolTip("\n".join(f"{e.name}: {e.detail}" for e in agree))
            self._reasons_layout.addWidget(line)

    @staticmethod
    def _reason(evidence: Evidence) -> QWidget:
        line = QWidget()
        layout = QHBoxLayout(line)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        mark = QLabel()
        mark.setFixedSize(8, 8)
        mark.setStyleSheet(f"background: {VERDICT_COLORS[evidence.verdict]}; border-radius: 4px;")
        mark.setAccessibleName(evidence.verdict.value)
        side = QVBoxLayout()
        side.setContentsMargins(0, 5, 0, 0)
        side.addWidget(mark)
        side.addStretch(1)
        layout.addLayout(side)
        name = label(evidence.name, "muted")
        name.setFixedWidth(94)
        name.setWordWrap(True)
        layout.addWidget(name, 0, Qt.AlignmentFlag.AlignTop)
        text = evidence.detail or (f"{evidence.score:.0%}" if evidence.score is not None else "")
        layout.addWidget(label(text, wrap=True), 1, Qt.AlignmentFlag.AlignTop)
        return line

    # decisions

    def _update_actions(self, item: ReviewItem, candidate: Candidate | None) -> None:
        decided = item.row.decision is not Decision.NONE
        proposed = candidate is not None and candidate.asin == item.row.asin
        exported = item.row.status is MatchStatus.EXACT and not decided
        self._actions.setVisible(candidate is not None or decided)
        self._approve.setVisible(candidate is not None and not (proposed and (decided or exported)))
        self._reject.setVisible(proposed and not decided)
        self._undo.setVisible(decided)

    def _act(self, target: Callable[[str, str], None], allowed: bool) -> None:
        if self._item and self.candidate and allowed and not self._decided and self.isVisible():
            self._decided = True  # a second key press must not hit this product again
            target(self._item.row.listing_id, self.candidate.asin)

    def approve(self) -> None:
        self._act(self.approved.emit, self._approve.isVisibleTo(self))

    def reject(self) -> None:
        self._act(self.rejected.emit, self._reject.isVisibleTo(self))

    def _clear(self) -> None:
        if self._item:
            self.cleared.emit(self._item.row.listing_id)

    def _visit_ebay(self) -> None:
        if self._item:
            QDesktopServices.openUrl(QUrl(self._item.row.ebay_url))

    def _visit_amazon(self) -> None:
        if self.candidate:
            QDesktopServices.openUrl(QUrl(f"https://www.amazon.de/dp/{self.candidate.asin}"))

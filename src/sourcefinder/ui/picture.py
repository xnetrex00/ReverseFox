"""A product picture that loads in the background."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QLabel

from sourcefinder.ui import theme
from sourcefinder.ui.images import ImageLoader


class Picture(QLabel):
    def __init__(self, edge: int) -> None:
        super().__init__()
        self._edge = edge
        self.setFixedSize(edge, edge)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._ticket = 0
        self._image: QImage | None = None

    def set_edge(self, edge: int) -> None:
        if edge != self._edge:
            self._edge = edge
            self.setFixedSize(edge, edge)
            if self._image is not None:
                self._draw(self._image)

    def load(self, loader: ImageLoader, urls: tuple[str, ...], name: str) -> None:
        self._ticket += 1
        ticket = self._ticket
        self.setAccessibleName(name)
        self._message("Loading" if urls else "No picture")

        def show(image: QImage | None) -> None:
            if ticket != self._ticket:
                return  # another product was opened meanwhile
            if image is None:
                self._message("Picture unavailable")
                return
            self._draw(image)

        if urls:
            loader.request(urls[0], show)

    def _draw(self, image: QImage) -> None:
        self._image = image
        ratio = self.devicePixelRatioF()
        edge = int((self._edge - 12) * ratio)
        scaled = QPixmap.fromImage(image).scaled(
            QSize(edge, edge),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        scaled.setDevicePixelRatio(ratio)
        self.setStyleSheet("background: #FFFFFF; border-radius: 6px;")
        self.setPixmap(scaled)

    def _message(self, text: str) -> None:
        self._image = None
        self.setPixmap(QPixmap())
        self.setText(text)
        self.setStyleSheet(f"background: {theme.RAISED}; color: {theme.FAINT}; border-radius: 6px;")

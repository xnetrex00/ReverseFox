"""Settings: how strictly and how fast SourceFinder works. Nothing here is required."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from sourcefinder.config import AppConfig, default_csv_folder
from sourcefinder.providers.browser import PROGRAMS, installed
from sourcefinder.ui.widgets import (
    CheckBox,
    ComboBox,
    button,
    hairline,
    label,
    resize_on_screen,
)


class NumberField(QSpinBox):
    def __init__(
        self, value: int, low: int, high: int, name: str, *, zero: str = "", suffix: str = ""
    ) -> None:
        super().__init__()
        self.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.setRange(low, high)
        self.setGroupSeparatorShown(True)
        if zero:
            self.setSpecialValueText(zero)
        if suffix:
            self.setSuffix(suffix)
        self.setValue(value)
        self.setFixedWidth(170)
        self.setAccessibleName(name)

    def wheelEvent(self, event: Any) -> None:
        event.ignore()


class FolderField(QWidget):
    """Shows a folder and lets the user pick another one."""

    def __init__(self, folder: Path, name: str) -> None:
        super().__init__()
        self.field = QLineEdit(str(folder))
        self.field.setReadOnly(True)
        self.field.setCursorPosition(0)
        self.field.setAccessibleName(name)
        self.setFocusProxy(self.field)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self.field, 1)
        layout.addWidget(button("Change…", self._choose))

    def path(self) -> Path:
        return Path(self.field.text())

    def _choose(self) -> None:
        if chosen := QFileDialog.getExistingDirectory(
            self, "Folder for CSV Files", str(self.path())
        ):
            self.field.setText(str(Path(chosen)))
            self.field.setCursorPosition(0)


def _page(*sections: QWidget) -> QScrollArea:
    content = QWidget()
    layout = QVBoxLayout(content)
    layout.setContentsMargins(2, 20, 14, 12)
    layout.setSpacing(20)
    for position, section in enumerate(sections):
        if position:
            layout.addWidget(hairline())
        layout.addWidget(section)
    layout.addStretch(1)
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    area.setWidget(content)
    return area


def _section(title: str, note: str, *rows: tuple[str, QWidget] | QWidget) -> QWidget:
    section = QWidget()
    form = QFormLayout(section)
    form.setContentsMargins(0, 0, 0, 0)
    form.setHorizontalSpacing(18)
    form.setVerticalSpacing(10)
    form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
    form.addRow(label(title, size=14, bold=True))
    if note:
        form.addRow(label(note, "muted", wrap=True))
    for row in rows:
        if isinstance(row, QWidget):
            form.addRow(row)
        else:
            name = label(row[0])
            name.setMinimumWidth(178)
            name.setMinimumHeight(34)
            name.setBuddy(row[1])
            form.addRow(name, row[1])
    return section


class SettingsDialog(QDialog):
    config_saved = Signal(object)

    def __init__(self, config: AppConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setModal(True)
        resize_on_screen(self, 600, 640)
        self._config = config
        page = _page(*self._sections())

        self._save = button("Save", self.save, "primary")
        self._cancel = button("Cancel", self.reject)
        foot = QHBoxLayout()
        foot.setContentsMargins(0, 12, 0, 0)
        foot.addStretch(1)
        foot.addWidget(self._cancel)
        foot.addWidget(self._save)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 12, 24, 20)
        layout.setSpacing(0)
        layout.addWidget(page, 1)
        layout.addWidget(hairline())
        layout.addLayout(foot)

    # pages

    def _sections(self) -> tuple[QWidget, ...]:
        config = self._config
        self.threshold = NumberField(
            round(config.matching.exact_threshold),
            80,
            100,
            "Confidence for an automatic match",
            suffix="%",
        )
        self.images = CheckBox("Compare product pictures")
        self.images.setChecked(config.matching.image_matching_enabled)
        self.ocr = CheckBox("Read text in pictures (slower)")
        self.ocr.setChecked(config.matching.ocr_enabled)
        self.device = ComboBox()
        for title, value in (("Automatic", "auto"), ("NVIDIA GPU", "cuda"), ("CPU only", "cpu")):
            self.device.addItem(title, value)
        self.device.setCurrentIndex(max(self.device.findData(config.matching.device), 0))
        self.device.setAccessibleName("Picture analysis runs on")
        self.device.setFixedWidth(170)
        self.batch = NumberField(config.matching.image_batch_size, 1, 512, "Pictures per batch")
        self.item_pages = CheckBox("Open the eBay product page if title and picture are not enough")
        self.item_pages.setChecked(config.search.read_item_pages)
        self.lens = CheckBox("Search by picture when number and title find nothing")
        self.lens.setChecked(config.search.use_lens)
        self.search_limit = NumberField(
            config.search.searches_per_scan_limit,
            0,
            1_000_000,
            "Searches per store",
            zero="No limit",
        )
        self.browser = ComboBox()
        self.browser.addItem("Automatic", "auto")
        found, chosen = installed(), config.browser.program
        for name, program in PROGRAMS.items():
            if name in found:
                self.browser.addItem(program.title, name)
            elif name == chosen:
                self.browser.addItem(f"{program.title} (not found)", name)
        self.browser.setCurrentIndex(max(self.browser.findData(chosen), 0))
        self.browser.setAccessibleName("Browser")
        self.browser.setFixedWidth(230)
        self.pauses = {
            site: NumberField(round(seconds), floor, 300, f"Pause on {site}", suffix=" s")
            for site, seconds, floor in (
                ("eBay", config.browser.ebay_pause, 1),
                ("Amazon", config.browser.amazon_pause, 1),
                ("Google", config.browser.google_pause, 5),
            )
        }
        self.retry_days = NumberField(
            config.engine.reuse_no_match_days,
            1,
            365,
            "Search again for products without a match after",
            suffix=" days",
        )
        self.new_only = CheckBox("Export only links that were not exported before")
        self.new_only.setChecked(config.export_new_only)
        self.save_csv = CheckBox("Save the links as a CSV file")
        self.save_csv.setChecked(config.queue.save_csv)
        self.csv_folder = FolderField(
            Path(config.queue.folder) if config.queue.folder else default_csv_folder(),
            "Folder for automatically saved CSV files",
        )
        self.csv_folder.setEnabled(config.queue.save_csv)
        self.save_csv.toggled.connect(self.csv_folder.setEnabled)
        self.keep_awake = CheckBox("Keep the computer awake during a scan")
        self.keep_awake.setChecked(config.queue.keep_awake)
        for widget in (self.ocr, self.device, self.batch):
            widget.setEnabled(self.images.isChecked())
            self.images.toggled.connect(widget.setEnabled)
        return (
            _section(
                "Accuracy",
                "Matches below this confidence go to Review Required and are not exported. A higher"
                " value means fewer wrong links and more reviews.",
                ("Automatic match from", self.threshold),
            ),
            _section(
                "Product pictures",
                "",
                self.images,
                self.ocr,
                ("Runs on", self.device),
                ("Pictures per batch", self.batch),
            ),
            _section(
                "Search",
                "Product pages contain the EAN and the part number. Without them a scan finds fewer"
                " exact matches.",
                self.item_pages,
                self.lens,
                ("Searches per store", self.search_limit),
            ),
            _section(
                "Browser",
                "Opens the pages of a scan, from the next scan on. It uses a profile of its own."
                " Automatic takes Microsoft Edge, or Google Chrome if Edge is missing.",
                ("Scan with", self.browser),
            ),
            _section(
                "Shortest pause between two pages",
                "A scan starts slower, gets faster while a website answers, and slows down after a"
                " block. Raise these if a website keeps stopping the scan.",
                *((site, field) for site, field in self.pauses.items()),
            ),
            _section(
                "Scanning a store again",
                "Only new and changed products are searched. The results of the others are taken"
                " over from the last scan.",
                ("Retry not found after", self.retry_days),
                self.new_only,
            ),
            _section(
                "Unattended scans",
                "All stores of a queue go into one file, which is kept up to date while they run."
                " A laptop has to be plugged in with its lid open to stay awake.",
                self.save_csv,
                ("Folder", self.csv_folder),
                self.keep_awake,
            ),
        )

    def collect(self) -> AppConfig:
        config, folder = self._config, self.csv_folder.path()
        return replace(
            config,
            matching=replace(
                config.matching,
                exact_threshold=float(self.threshold.value()),
                image_matching_enabled=self.images.isChecked(),
                ocr_enabled=self.ocr.isChecked(),
                device=self.device.currentData(),
                image_batch_size=self.batch.value(),
            ),
            search=replace(
                config.search,
                read_item_pages=self.item_pages.isChecked(),
                use_lens=self.lens.isChecked(),
                searches_per_scan_limit=self.search_limit.value(),
            ),
            browser=replace(
                config.browser,
                ebay_pause=float(self.pauses["eBay"].value()),
                amazon_pause=float(self.pauses["Amazon"].value()),
                google_pause=float(self.pauses["Google"].value()),
                program=self.browser.currentData(),
            ),
            engine=replace(config.engine, reuse_no_match_days=self.retry_days.value()),
            export_new_only=self.new_only.isChecked(),
            queue=replace(
                config.queue,
                save_csv=self.save_csv.isChecked(),
                folder="" if folder == default_csv_folder() else str(folder),
                keep_awake=self.keep_awake.isChecked(),
            ),
        )

    def save(self) -> None:
        self.config_saved.emit(self.collect())
        self.accept()

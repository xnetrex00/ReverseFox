"""Settings: how strictly and how fast SourceFinder works. Nothing here is required.

What most people leave alone is behind "Show Advanced Settings".
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QDialog,
    QDoubleSpinBox,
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


def csv_folder(config: AppConfig) -> Path:
    return Path(config.queue.folder) if config.queue.folder else default_csv_folder()


class NumberField(QSpinBox):
    def __init__(self, low: int, high: int, name: str, *, zero: str = "", suffix: str = "") -> None:
        super().__init__()
        self.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.setRange(low, high)
        self.setGroupSeparatorShown(True)
        if zero:
            self.setSpecialValueText(zero)
        if suffix:
            self.setSuffix(suffix)
        self.setFixedWidth(170)
        self.setAccessibleName(name)

    def wheelEvent(self, event: Any) -> None:
        event.ignore()


class PauseField(QDoubleSpinBox):
    """Seconds, in steps of a half."""

    def __init__(self, low: float, site: str) -> None:
        super().__init__()
        self.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.setDecimals(1)
        self.setSingleStep(0.5)
        self.setRange(low, 300)
        self.setSuffix(" s")
        self.setFixedWidth(170)
        self.setAccessibleName(f"Pause on {site}")

    def wheelEvent(self, event: Any) -> None:
        event.ignore()


class FolderField(QWidget):
    """Shows a folder and lets the user pick another one."""

    def __init__(self, name: str) -> None:
        super().__init__()
        self.field = QLineEdit()
        self.field.setReadOnly(True)
        self.field.setAccessibleName(name)
        self.setFocusProxy(self.field)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self.field, 1)
        layout.addWidget(button("Change…", self._choose))

    def path(self) -> Path:
        return Path(self.field.text())

    def set_path(self, folder: Path) -> None:
        self.field.setText(str(folder))
        self.field.setCursorPosition(0)

    def _choose(self) -> None:
        if chosen := QFileDialog.getExistingDirectory(
            self, "Folder for CSV Files", str(self.path())
        ):
            self.set_path(Path(chosen))


def _stack(sections: Sequence[QWidget]) -> QWidget:
    """Sections below each other, with a line in between."""
    content = QWidget()
    layout = QVBoxLayout(content)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(20)
    for position, section in enumerate(sections):
        if position:
            layout.addWidget(hairline())
        layout.addWidget(section)
    return content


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
        resize_on_screen(self, 600, 700)
        self._config = config
        self._create_fields()
        self._fill(config)

        self.advanced = _stack(self._advanced_sections())
        self.advanced.setVisible(False)
        self.toggle = button("", self._toggle_advanced, "link")
        self._name_toggle()
        content = QWidget()
        page = QVBoxLayout(content)
        page.setContentsMargins(2, 20, 14, 12)
        page.setSpacing(20)
        page.addWidget(_stack(self._sections()))
        page.addWidget(hairline())
        page.addWidget(self.toggle, 0, Qt.AlignmentFlag.AlignLeft)
        page.addWidget(self.advanced)
        page.addStretch(1)
        self._area = QScrollArea()
        self._area.setWidgetResizable(True)
        self._area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._area.setWidget(content)

        self._defaults = button("Restore Defaults", self.restore_defaults, "quiet")
        self._save = button("Save", self.save, "primary")
        self._cancel = button("Cancel", self.reject)
        foot = QHBoxLayout()
        foot.setContentsMargins(0, 12, 0, 0)
        foot.setSpacing(8)
        foot.addWidget(self._defaults)
        foot.addStretch(1)
        foot.addWidget(self._cancel)
        foot.addWidget(self._save)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 12, 24, 20)
        layout.setSpacing(0)
        layout.addWidget(self._area, 1)
        layout.addWidget(hairline())
        layout.addLayout(foot)
        self.browser.setFocus()

    def _toggle_advanced(self) -> None:
        self.advanced.setVisible(self.advanced.isHidden())
        self._name_toggle()
        if not self.advanced.isHidden():
            bar = self._area.verticalScrollBar()
            QTimer.singleShot(0, bar, lambda: bar.setValue(self.toggle.y() - 12))

    def _name_toggle(self) -> None:
        what = "Show" if self.advanced.isHidden() else "Hide"
        self.toggle.setText(f"{what} Advanced Settings")

    # fields

    def _create_fields(self) -> None:
        self.threshold = NumberField(80, 100, "Confidence for an automatic match", suffix="%")
        self.images = CheckBox("Compare product pictures")
        self.ocr = CheckBox("Read text in pictures (slower)")
        self.device = ComboBox()
        for title, value in (("Automatic", "auto"), ("NVIDIA GPU", "cuda"), ("CPU only", "cpu")):
            self.device.addItem(title, value)
        self.device.setAccessibleName("Picture analysis runs on")
        self.device.setFixedWidth(170)
        self.batch = NumberField(1, 512, "Pictures per batch")
        self.item_pages = CheckBox("Open the eBay product page if title and picture are not enough")
        self.lens = CheckBox("Search by picture when number and title find nothing")
        self.search_limit = NumberField(0, 1_000_000, "Searches per store", zero="No limit")
        self.browser = ComboBox()
        self.browser.addItem("Automatic", "auto")
        found, chosen = installed(), self._config.browser.program
        for name, program in PROGRAMS.items():
            if name in found:
                self.browser.addItem(program.title, name)
            elif name == chosen:
                self.browser.addItem(f"{program.title} (not found)", name)
        self.browser.setAccessibleName("Browser")
        self.browser.setFixedWidth(230)
        self.pauses = {
            site: PauseField(floor, site)
            for site, floor in (("eBay", 1), ("Amazon", 1), ("Google", 5))
        }
        self.retry_days = NumberField(
            1, 365, "Search again for products without a match after", suffix=" days"
        )
        self.new_only = CheckBox("Export only links that were not exported before")
        self.save_csv = CheckBox("Save the links of every scan automatically")
        self.csv_folder = FolderField("Folder for automatically saved CSV files")
        self.save_csv.toggled.connect(self.csv_folder.setEnabled)
        self.keep_awake = CheckBox("Keep the computer awake during a scan")
        for widget in (self.ocr, self.device, self.batch):
            self.images.toggled.connect(widget.setEnabled)

    def _fill(self, config: AppConfig) -> None:
        self.threshold.setValue(round(config.matching.exact_threshold))
        self.images.setChecked(config.matching.image_matching_enabled)
        self.ocr.setChecked(config.matching.ocr_enabled)
        self.device.setCurrentIndex(max(self.device.findData(config.matching.device), 0))
        self.batch.setValue(config.matching.image_batch_size)
        self.item_pages.setChecked(config.search.read_item_pages)
        self.lens.setChecked(config.search.use_lens)
        self.search_limit.setValue(config.search.searches_per_scan_limit)
        self.browser.setCurrentIndex(max(self.browser.findData(config.browser.program), 0))
        self.pauses["eBay"].setValue(config.browser.ebay_pause)
        self.pauses["Amazon"].setValue(config.browser.amazon_pause)
        self.pauses["Google"].setValue(config.browser.google_pause)
        self.retry_days.setValue(config.engine.reuse_no_match_days)
        self.new_only.setChecked(config.export_new_only)
        self.save_csv.setChecked(config.queue.save_csv)
        self.csv_folder.set_path(csv_folder(config))
        self.keep_awake.setChecked(config.queue.keep_awake)
        for widget in (self.ocr, self.device, self.batch):
            widget.setEnabled(self.images.isChecked())
        self.csv_folder.setEnabled(self.save_csv.isChecked())

    def restore_defaults(self) -> None:
        """Put the recommended values into the fields. Nothing changes before Save."""
        self._fill(AppConfig())

    def _sections(self) -> tuple[QWidget, ...]:
        return (
            _section(
                "Scanning",
                "Scans use a browser profile of their own. Automatic takes Microsoft Edge, or"
                " Google Chrome if Edge is missing. A laptop has to be plugged in with its lid"
                " open to stay awake.",
                ("Scan with", self.browser),
                self.keep_awake,
            ),
            _section(
                "Accuracy",
                "Matches below this confidence go to Review Required and are not exported. A higher"
                " value means fewer wrong links and more reviews.",
                ("Automatic match from", self.threshold),
            ),
            _section(
                "CSV files",
                "Stores that are scanned one after another share one file. It is kept up to date"
                " during the scan.",
                self.save_csv,
                ("Folder", self.csv_folder),
                self.new_only,
            ),
        )

    def _advanced_sections(self) -> tuple[QWidget, ...]:
        return (
            _section(
                "Shortest pause between two pages",
                "A scan starts slower, gets faster while a website answers, and slows down after a"
                " block. Raise these if a website keeps stopping the scan.",
                *((site, field) for site, field in self.pauses.items()),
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
                "Product pictures",
                "",
                self.images,
                self.ocr,
                ("Runs on", self.device),
                ("Pictures per batch", self.batch),
            ),
            _section(
                "Scanning a store again",
                "Only new and changed products are searched. The results of the others are taken"
                " over from the last scan.",
                ("Retry not found after", self.retry_days),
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
                ebay_pause=self.pauses["eBay"].value(),
                amazon_pause=self.pauses["Amazon"].value(),
                google_pause=self.pauses["Google"].value(),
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

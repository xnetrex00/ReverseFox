"""Main window: one store input, one progress line, one table, one export."""

from __future__ import annotations

import logging
import math
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from PySide6.QtCore import (
    QMessageLogContext,
    QRect,
    QSettings,
    QSize,
    Qt,
    QTimer,
    QtMsgType,
    QUrl,
    qInstallMessageHandler,
)
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QDesktopServices,
    QGuiApplication,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFileDialog,
    QHBoxLayout,
    QMainWindow,
    QMenu,
    QMessageBox,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from sourcefinder.config import AppConfig, data_dir, save_config
from sourcefinder.interfaces import ScanController
from sourcefinder.models import (
    Decision,
    ExportFormat,
    ExportReport,
    Issue,
    Partition,
    QueueReport,
    ResultQuery,
    ResultRow,
    ResultView,
    ReviewItem,
    ScanProgress,
    ScanState,
    ScanSummary,
    SearchMode,
    Source,
)
from sourcefinder.ui import theme
from sourcefinder.ui.bridge import Bridge
from sourcefinder.ui.coverage_dialog import CoverageDialog
from sourcefinder.ui.export_bar import ExportBar
from sourcefinder.ui.filter_row import FilterRow
from sourcefinder.ui.garbage import GarbageCollector
from sourcefinder.ui.images import ImageLoader
from sourcefinder.ui.inspector import Inspector
from sourcefinder.ui.notices import (
    Action,
    NoticeArea,
    issue_notice,
    queue_notice,
    scan_notices,
)
from sourcefinder.ui.notify import Notifier
from sourcefinder.ui.results_model import ResultsModel
from sourcefinder.ui.results_view import ResultsView
from sourcefinder.ui.saved_csv import SavedCsv
from sourcefinder.ui.scope import Scope, available_scopes, pick_scope
from sourcefinder.ui.self_test_dialog import SelfTestDialog
from sourcefinder.ui.services import Services
from sourcefinder.ui.settings_dialog import SettingsDialog, csv_folder
from sourcefinder.ui.state_line import Activity, StateLine, activity
from sourcefinder.ui.stores_page import StoresPage, can_resume, percent, unfinished_scan
from sourcefinder.ui.text import (
    STATE_LABELS,
    eta,
    export_name,
    in_second_look,
    moment,
    number,
    parse_inputs,
    plural,
    scan_name,
    stamp,
    trouble,
)
from sourcefinder.ui.widgets import (
    Choice,
    ComboBox,
    Figure,
    FigureRow,
    FilterTab,
    OutcomeBar,
    StoreInput,
    WithPanel,
    button,
    fitted,
    hairline,
    icon_button,
    label,
)

log = logging.getLogger(__name__)

#: Trouble that comes back after this many seconds is news again.
_TROUBLE_OVER = 120.0

REFRESH_MS = 350
#: For how many of the next products the pictures are loaded while one is being looked at.
AHEAD = 4
DEMO_STORE = "demo:240"

TABS: tuple[tuple[ResultView, str, str | None], ...] = (
    (ResultView.ALL, "All", None),
    (ResultView.LINKS, "Matches", theme.GOOD),
    (ResultView.REVIEW, "Review", theme.WARN),
    (ResultView.NOT_FOUND, "Not Found", theme.NONE),
    (ResultView.ERROR, "Errors", theme.BAD),
)
FIRST_USE = (
    "SourceFinder reads the store, looks for every product on Amazon.de and collects the links."
    " You only export them at the end."
)
MODES = (
    (
        SearchMode.CASCADE,
        "Text First",
        "Searches by product number and title, then by picture if that finds nothing",
    ),
    (
        SearchMode.IMAGE,
        "Image Search",
        "Searches for every product with its eBay picture in Google Lens. Slower.",
    ),
)
EMPTY_VIEWS = {
    ResultView.ALL: "Products appear here as soon as they are scanned.",
    ResultView.LINKS: "No verified Amazon matches yet.",
    ResultView.REVIEW: "Nothing to review.",
    ResultView.NOT_FOUND: "Every scanned product has at least one candidate.",
    ResultView.ERROR: "No errors.",
}


@dataclass(frozen=True)
class Snapshot:
    scans: list[ScanSummary]
    scope: Scope | None
    progress: ScanProgress | None
    counts: dict[ResultView, int]
    queue: QueueReport | None
    table: tuple[ResultQuery, int, dict[int, list[ResultRow]]]


class MainWindow(QMainWindow):
    MINIMUM = QSize(900, 540)

    def __init__(
        self,
        controller: ScanController,
        config: AppConfig,
        services: Services,
        *,
        settings: QSettings | None = None,
        store_config: Callable[[AppConfig], None] = save_config,
    ) -> None:
        super().__init__()
        self._controller, self._config = controller, config
        self._services, self._settings, self._store_config = services, settings, store_config
        self.bridge = Bridge(controller, self)
        self.images = ImageLoader(services.fetcher, self)
        self._scans: list[ScanSummary] = []
        self._scopes: list[Scope] = []
        self._scope: Scope | None = None
        self._wanted: tuple[str, tuple[int, ...]] | None = None
        self._batch: tuple[int, ...] = ()
        self._progress: ScanProgress | None = None
        self._view = ResultView.ALL
        self._last_bulk: float | None = None  # the last Approve All or Reject All
        self._reading = self._dirty = False
        self._decisions = 0
        self._quiet_pulses = 0
        self._self_test: SelfTestDialog | None = None
        self._queue: QueueReport | None = None
        self._starting = True  # until the first snapshot is there
        self.notifier = Notifier(self)
        self.saved_csv = SavedCsv(
            self.bridge,
            controller,
            lambda: self._config,
            self._setting("saved_csv", ""),
            lambda text: self._set_setting("saved_csv", text),
            self._csv_updated,
            self._csv_not_updated,
            self,
        )
        self._told: set[tuple[Any, ...]] = set()  # what the user has been notified of
        self._trouble_seen: dict[str, float] = {}  # when each trouble was last there
        self._live: ScanProgress | None = None  # last event of the engine
        self._follow_row: int | None = None
        self._place = 0  # where in the list the open product is, or was
        self._open_first = False  # Review starts with its first product
        self._undoable: str | None = None
        self._closing = False

        self.setWindowTitle("SourceFinder")
        self.setMinimumSize(self.MINIMUM)
        free = self.screen().availableGeometry()
        start = QRect(0, 0, 1280, 820)
        start.moveCenter(free.center())
        self.setGeometry(fitted(start, free))
        self._build()
        self._restore_window()
        self.bridge.changed.connect(self._on_engine_event)
        self.bridge.failed.connect(self._show_failure)
        self._pulse = QTimer(self, interval=REFRESH_MS)
        self._pulse.timeout.connect(self._refresh_if_dirty)
        self._pulse.start()
        self.refresh()

    # layout

    def _build(self) -> None:
        self.input = StoreInput()
        self.start_button = button("Start Scan", self.start_scan, "primary")
        self.start_button.setMinimumWidth(116)
        self.start_button.setStyleSheet("min-height: 40px;")
        self.settings_button = icon_button("settings", "Settings")
        self.settings_button.clicked.connect(lambda _checked=False: self.open_settings())
        self.more_button = icon_button("more", "More")
        self.more_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.more_button.setMenu(self._more_menu())
        self.input.submitted.connect(self.start_scan)
        self.input.textChanged.connect(lambda: self._input_error(None))
        entry = QHBoxLayout()
        entry.setSpacing(8)
        top = Qt.AlignmentFlag.AlignTop
        self.mode = Choice("Search mode", MODES, self._config.search.mode)
        self.mode.changed.connect(self._remember_mode)
        entry.addWidget(self.input, 1, top)
        entry.addWidget(self.mode, 0, top)
        entry.addWidget(self.start_button, 0, top)
        entry.addSpacing(4)
        for tool in (self.settings_button, self.more_button):
            holder = QVBoxLayout()
            holder.setContentsMargins(0, 4, 0, 0)
            holder.addWidget(tool)
            holder.addStretch(1)
            entry.addLayout(holder)
        self.input_hint = label("", "bad", 12)
        self.input_hint.setContentsMargins(0, 6, 0, 0)
        self.input_hint.setVisible(False)

        self.notices = NoticeArea(self._act_on_notice)

        self.scope_box = ComboBox(heading=True)
        self.scope_box.setAccessibleName("Store")
        self.scope_box.activated.connect(self._scope_chosen)
        self.state_line = StateLine()
        self.state_label = self.state_line.label
        self.stores_button = button("Stores", self.show_stores)
        self.stores_button.setToolTip("Show all stores with their progress")
        self.stores_button.setVisible(False)
        self.pause_button = button("Pause Scan", self._pause_or_resume)
        self.stop_button = button("Stop Scan", self.stop_scan)
        self.stop_button.setToolTip(
            "Everything scanned so far is saved. Resume Scan goes on from there, also tomorrow."
        )
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(self.scope_box)
        head.addSpacing(4)
        head.addWidget(self.state_line, 1)
        head.addWidget(self.stores_button)
        head.addWidget(self.pause_button)
        head.addWidget(self.stop_button)

        self.bar = OutcomeBar()
        self.figures = {
            name: Figure(name)
            for name in (
                "Products Discovered",
                "Products Scanned",
                "Amazon Matches",
                "Unique Amazon Links",
                "Estimated Time Remaining",
            )
        }

        self.tabs: dict[ResultView, FilterTab] = {}
        group = QButtonGroup(self)
        for view, name, color in TABS:
            tab = FilterTab(name, color)
            tab.clicked.connect(lambda _checked=False, view=view: self.show_view(view))
            group.addButton(tab)
            self.tabs[view] = tab
        self.tabs[ResultView.ALL].setChecked(True)
        self.retry_button = button("Retry Failed Products", self._retry_failed)
        self.undo_all_button = button("Undo", self._undo_all)
        self.approve_all_button = button("Approve All", lambda: self._decide_all(Decision.APPROVED))
        self.reject_all_button = button("Reject All", lambda: self._decide_all(Decision.REJECTED))
        actions = (
            self.retry_button,
            self.undo_all_button,
            self.reject_all_button,
            self.approve_all_button,
        )
        for bulk in actions:
            bulk.setVisible(False)
        self.filter_row = FilterRow(tuple(self.tabs.values()), actions)

        self.model = ResultsModel(self.bridge, self)
        self.table = ResultsView(self.model)
        self.table.selectionModel().currentRowChanged.connect(self._row_changed)
        self.table.inspect_requested.connect(self._inspect_current)
        self.empty_title = label("", size=16, bold=True)
        self.empty_text = label("", "muted", wrap=True)
        self.empty_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_text.setFixedWidth(460)
        self.empty_demo = button("Run Demo Scan", self.start_demo)
        empty = QWidget()
        empty_layout = QVBoxLayout(empty)
        empty_layout.setSpacing(10)
        empty_layout.addStretch(2)
        empty_layout.addWidget(self.empty_title, 0, Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(self.empty_text, 0, Qt.AlignmentFlag.AlignCenter)
        empty_actions = QHBoxLayout()
        empty_actions.setSpacing(8)
        empty_actions.addStretch(1)
        empty_actions.addWidget(self.empty_demo)
        empty_actions.addStretch(1)
        empty_layout.addSpacing(6)
        empty_layout.addLayout(empty_actions)
        empty_layout.addStretch(3)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.table)
        self.stack.addWidget(empty)

        self.inspector = Inspector(self.images, self._services)
        self.inspector.setVisible(False)
        self.inspector.closed.connect(self.close_inspector)
        self.table.other_candidate.connect(self.inspector.step)
        self.inspector.approved.connect(self.approve)
        self.inspector.rejected.connect(self.reject)
        self.inspector.cleared.connect(self.clear_decision)
        self.inspector.assigned.connect(self.assign)
        self.margin = QWidget()  # keeps the table in line with the rest while no panel is open
        self.margin.setFixedWidth(12)

        self.export_bar = ExportBar(self._config.export_header)
        self.export_bar.copy_requested.connect(self.copy_links)
        self.export_bar.export_requested.connect(self.export)
        self.export_bar.header_toggled.connect(self._toggle_header)
        self.export_bar.message_ended.connect(self._forget_undo)

        self.stores_page = StoresPage()
        self.stores_page.opened.connect(self.open_store)
        self.stores_page.resumed.connect(self.resume_store)
        self.stores_page.all_resumed.connect(self.resume_all)
        self.stores_page.rescanned.connect(self.rescan_store)
        self.stores_page.paused.connect(lambda: self._command(self._controller.pause))
        self.stores_page.removed.connect(self._drop)
        self.stores_page.closed.connect(self.show_results)
        self.stores_page.folder_requested.connect(self._show_queue_folder)

        always = QVBoxLayout()
        always.setContentsMargins(24, 20, 24, 0)
        always.setSpacing(0)
        always.addLayout(entry)
        always.addWidget(self.input_hint)
        always.addSpacing(16)
        always.addWidget(self.notices)
        self.store_head = QWidget()
        upper = QVBoxLayout(self.store_head)
        upper.setContentsMargins(24, 14, 24, 0)
        upper.setSpacing(0)
        upper.addLayout(head)
        upper.addSpacing(10)
        upper.addWidget(self.bar)
        upper.addWidget(FigureRow(tuple(self.figures.values())))
        upper.addSpacing(20)
        upper.addWidget(self.filter_row)
        upper.addSpacing(6)
        store = QWidget()
        store_layout = QVBoxLayout(store)
        store_layout.setContentsMargins(0, 0, 0, 0)
        store_layout.setSpacing(0)
        store_layout.addWidget(self.store_head)
        middle = QHBoxLayout()
        middle.setContentsMargins(24, 0, 0, 0)
        middle.setSpacing(0)
        middle.addWidget(self.stack, 1)
        middle.addWidget(self.margin)
        store_layout.addLayout(middle, 1)
        # The panel gets the full height, so that both pictures fit on a small screen too.
        self.results_area = WithPanel(store, self.inspector)
        self.results_page = QWidget()
        page = QVBoxLayout(self.results_page)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(0)
        page.addWidget(self.results_area, 1)
        self.export_line = hairline()
        page.addWidget(self.export_line)
        page.addWidget(self.export_bar)
        self.pages = QStackedWidget()
        self.pages.addWidget(self.results_page)
        self.pages.addWidget(self.stores_page)
        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(always)
        layout.addWidget(self.pages, 1)
        self.setCentralWidget(central)
        self.input.setFocus()

        within = Qt.ShortcutContext.WidgetWithChildrenShortcut
        for key, action in (
            ("A", self.inspector.approve),
            ("R", self.inspector.reject),
            ("Esc", self.close_inspector),
        ):
            QShortcut(QKeySequence(key), self.results_area, action, context=within)
        QShortcut(
            QKeySequence(QKeySequence.StandardKey.Undo),
            self.results_area,
            self._undo,
            context=within,
        )
        QShortcut(QKeySequence("Esc"), self.stores_page, self.show_results, context=within)
        QShortcut(
            QKeySequence(QKeySequence.StandardKey.Save),
            self.results_page,
            lambda: self.export(ExportFormat.CSV),
        )

    def _more_menu(self) -> QMenu:
        menu = QMenu(self)
        self.rescan_action = QAction("Check This Store for New Products", menu)
        self.rescan_action.triggered.connect(self.rescan)
        self.full_action = QAction("Search All Products of This Store Again…", menu)
        self.full_action.triggered.connect(self.search_all_again)
        csv = QAction("Scan Products from a CSV File…", menu)
        csv.triggered.connect(self.open_csv)
        demo = QAction("Run Demo Scan", menu)
        demo.triggered.connect(self.start_demo)
        self.delete_action = QAction("Delete Results of This Store…", menu)
        self.delete_action.triggered.connect(self.delete_scope)
        self.self_test_action = QAction("Self-Test…", menu)
        self.self_test_action.triggered.connect(self.open_self_test)
        menu.addActions([self.rescan_action, self.full_action])
        menu.addSeparator()
        self.log_action = QAction("Save Log File", menu)
        self.log_action.triggered.connect(self.save_log)
        menu.addActions([csv, demo, self.self_test_action, self.log_action])
        menu.addSeparator()
        menu.addAction(self.delete_action)
        return menu

    # reading from the controller

    def _on_engine_event(self, progress: ScanProgress) -> None:
        self._live = progress
        self._dirty = True

    def _with_live(
        self, progress: ScanProgress, scan_ids: tuple[int, ...], stored: ScanState
    ) -> ScanProgress:
        """Add what only the running engine knows: time left, and why and how long it waits.

        ``stored`` is the saved state of the scan the event is about. It wins as soon as it says
        anything else than running, because the last event can be older.
        """
        live, going = self._live, (ScanState.RUNNING, ScanState.WAITING)
        if live is None or live.scan_id not in scan_ids:
            return progress
        if stored not in going or live.state not in going:
            return progress
        return replace(
            progress,
            scan_id=live.scan_id,
            seller=live.seller,
            state=live.state,
            discovery_done=live.discovery_done,
            eta_seconds=live.eta_seconds,
            message=live.message,
            issue=live.issue,
            resumes_at=live.resumes_at,
        )

    def _refresh_if_dirty(self) -> None:
        # While a scan runs, look again now and then even if no event arrives: the last one can
        # come in just before the final state is stored.
        self._quiet_pulses += 1
        busy = any(scan.progress.state.is_active for scan in self._scans)
        if self._dirty or (busy and self._quiet_pulses * REFRESH_MS >= 2000):
            self.refresh()

    def _question(self) -> tuple[Any, ...]:
        """What an answer from the controller must still fit when it arrives."""
        return self._wanted, self._batch, self._view, self._decisions

    def refresh(self) -> None:
        """Read one consistent picture of the scans in the background, then show it."""
        if self._closing:
            return
        if self._reading:
            self._dirty = True
            return
        self._reading, self._dirty, self._quiet_pulses = True, False, 0
        controller, model = self._controller, self.model
        wanted, batch, view, _ = asked = self._question()

        def work() -> Snapshot:
            scans = controller.scans()
            scope = pick_scope(available_scopes(scans, batch), wanted)
            ids = scope.scan_ids if scope else ()
            counts = {
                v: controller.result_count(ResultQuery(ids, v)) if ids else 0 for v, _, _ in TABS
            }
            query = ResultQuery(ids, view)
            return Snapshot(
                scans,
                scope,
                controller.progress(ids) if ids else None,
                counts,
                controller.queue_report(),
                model.reader(query)() if ids else (query, 0, {}),
            )

        def done(snapshot: Snapshot) -> None:
            self._reading = False
            if asked == self._question():
                self._show(snapshot)
            else:
                self.refresh()

        def failed(error: Exception) -> None:
            self._reading = False
            self._show_failure(error)

        self.bridge.query(work, done, failed)

    def _show(self, snapshot: Snapshot) -> None:
        self._scope = snapshot.scope
        scope_ids = self._scope.scan_ids if self._scope else ()
        progress, live_id = snapshot.progress, self._live.scan_id if self._live else None
        for scan in snapshot.scans:
            if progress is not None and scan.scan_id == live_id:
                progress = self._with_live(progress, scope_ids, scan.progress.state)
        self._progress = progress
        self._scans = [
            replace(s, progress=self._with_live(s.progress, (s.scan_id,), s.progress.state))
            for s in snapshot.scans
        ]
        queued = sum(
            s.scan_id in scope_ids and s.progress.state is ScanState.QUEUED for s in self._scans
        )
        self._show_scopes()
        counts = snapshot.counts
        for view, tab in self.tabs.items():
            tab.set_count(counts[view])
        rejected = counts[ResultView.ALL] - sum(
            counts[v]
            for v in (ResultView.LINKS, ResultView.REVIEW, ResultView.NOT_FOUND, ResultView.ERROR)
        )
        discovered = progress.discovered if progress else 0
        unsearched = progress.unsearched if progress else 0
        self.bar.set_counts(
            discovered,
            counts[ResultView.LINKS],
            counts[ResultView.REVIEW],
            max(counts[ResultView.NOT_FOUND] + rejected - unsearched, 0),
            counts[ResultView.ERROR],
        )
        self.figures["Products Discovered"].set(number(discovered))
        self.figures["Products Scanned"].set(number(progress.scanned if progress else 0))
        self.figures["Amazon Matches"].set(number(progress.matches if progress else 0))
        self.figures["Unique Amazon Links"].set(number(progress.unique_links if progress else 0))
        self.figures["Estimated Time Remaining"].set(eta(progress, more_queued=queued > 0))
        self.state_line.show_state(activity(progress), self._state_text(progress, queued))
        self._show_title()
        if self._starting:
            self._starting = False
            if any(can_resume(s) and not s.outdated and not s.demo for s in self._scans):
                self.show_stores()
        self._show_controls()
        self._show_queue_state(snapshot.queue)
        self._show_notices()
        self.model.apply(snapshot.table)
        self.table.set_view(self._view)
        self._show_empty_state()
        self._sync_inspector()
        links = progress.unique_links if progress else 0
        new = progress.new_links if progress and self._config.export_new_only else links
        self.export_bar.set_amounts(links, new, counts[ResultView.REVIEW])
        self.retry_button.setVisible(
            self._view is ResultView.ERROR and counts[ResultView.ERROR] > 0
        )
        reviewing = self._view is ResultView.REVIEW
        self.undo_all_button.setVisible(reviewing and self._last_bulk is not None)
        for bulk in (self.approve_all_button, self.reject_all_button):
            bulk.setVisible(reviewing and counts[ResultView.REVIEW] > 0)

    def _show_notices(self) -> None:
        done = queue_notice(self._queue, self._scans, self._config)
        if self._on_stores_page():
            # Every store says there how it stands. What is left is what holds up the scan now.
            active = next((s for s in self._scans if self._needs_user(s.progress)), None)
            about = [issue_notice(active.progress, resumable=True)] if active else []
        else:
            scope_ids = self._scope.scan_ids if self._scope else ()
            about = scan_notices(
                self._scans, scope_ids, self._progress, resumable=self._offers_resume()
            )
            for scan in self._scans:  # another store than the one shown can wait for the user
                if scan.scan_id not in scope_ids and self._needs_user(scan.progress):
                    about.insert(0, issue_notice(scan.progress, scan_name(scan), resumable=True))
        self.notices.show_notices([*([done] if done else []), *about])

    @staticmethod
    def _needs_user(progress: ScanProgress) -> bool:
        stuck = progress.state is ScanState.PAUSED and progress.issue is not None
        blocked = progress.issue is Issue.BLOCKED and progress.state in (
            ScanState.RUNNING,
            ScanState.WAITING,
        )
        return stuck or blocked

    def _show_queue_state(self, report: QueueReport | None) -> None:
        if report is not None and self._queue is not None and report.path == self._queue.path:
            if report.finished_at is not None and report.finished_at == self._queue.finished_at:
                report = replace(report, links=self._queue.links)  # with decisions made since
        self._queue = report
        self.saved_csv.follow(report)
        self.stores_button.setVisible(bool(self._scans))
        if self._on_stores_page():
            if self._scans:
                self.stores_page.show_stores(self._scans, report)
            else:
                self.show_results()
        if report is None:
            return
        if (done := queue_notice(report, self._scans, self._config)) is not None:
            self._tell(("done", report.finished_at), "SourceFinder is done", done.text)
        for scan in self._scans:
            p = scan.progress
            if scan.scan_id in report.scan_ids and self._needs_user(p):
                self._tell_trouble(p.message)

    def _tell_trouble(self, message: str) -> None:
        """Once per block. A site that stays blocked all night is not news at every new try."""
        now = time.monotonic()
        if now - self._trouble_seen.get(message, -math.inf) > _TROUBLE_OVER:
            self.notifier.tell("SourceFinder needs you", message)
        self._trouble_seen[message] = now

    def _tell(self, event: tuple[Any, ...], title: str, text: str) -> None:
        if event not in self._told:
            self._told.add(event)
            self.notifier.tell(title, text)

    def _show_scopes(self) -> None:
        scopes = available_scopes(self._scans, self._batch)
        if self.scope_box.view().isVisible():
            return  # never rebuild a list the user is choosing from
        if scopes != self._scopes or self.scope_box.count() == 0:
            self._scopes = scopes
            self.scope_box.clear()
            self.scope_box.addItems([scope.title for scope in scopes] or ["No store scanned yet"])
        if self._scope in scopes:
            self.scope_box.setCurrentIndex(scopes.index(self._scope))
        self.scope_box.setEnabled(len(scopes) > 1)
        self.scope_box.updateGeometry()

    def _state_text(self, progress: ScanProgress | None, queued: int) -> str:
        if progress is None or self._scope is None:
            return ""
        parts = [STATE_LABELS[progress.state]]
        if progress.state is ScanState.RUNNING:
            if len(self._scope.scan_ids) > 1:
                parts[0] = f"Scanning {progress.seller}"
            if queued:
                parts.append(f"{plural(queued, 'store')} to go after this")
            elif in_second_look(progress):
                products = plural(progress.second_look, "uncertain product")
                parts.append(f"second look at {products}")
            elif progress.discovery_done and progress.discovered:
                parts.append(f"{100 * progress.scanned // progress.discovered}%")
            else:
                parts.append("still discovering products")
            if away := trouble(progress):
                parts.append(f"but {away}")
        elif progress.state is ScanState.WAITING:
            if progress.issue is Issue.BLOCKED:
                parts[0] = "Waiting for you"
            if away := trouble(progress):
                parts.append(away)
            if progress.issue is not Issue.BLOCKED and progress.resumes_at is not None:
                parts.append(f"next try {moment(progress.resumes_at)}")
        elif progress.state is ScanState.QUEUED and progress.discovered:
            parts[0] = "Continues later"
        elif progress.message and progress.issue is None and not progress.second_look:
            parts.append(progress.message.rstrip("."))
        if progress.reused:
            parts.append(f"{number(progress.reused)} unchanged")
        if progress.unsearched and progress.state is ScanState.RUNNING:
            parts.append(f"{plural(progress.unsearched, 'product')} left for later")
        if not progress.state.is_active:
            # eBay's terms require the age of listing data to be visible
            read = min(s.updated_at for s in self._scans if s.scan_id in self._scope.scan_ids)
            parts.append(f"data from {stamp(read)}")
        elsewhere = next(
            (
                s
                for s in self._scans
                if s.progress.state in (ScanState.RUNNING, ScanState.WAITING)
                and s.scan_id not in self._scope.scan_ids
            ),
            None,
        )
        if elsewhere is not None:
            waits = elsewhere.progress.state is ScanState.WAITING
            parts.append(f"{'waiting with' if waits else 'now scanning'} {scan_name(elsewhere)}")
        return ", ".join(parts)

    def _show_title(self) -> None:
        """How the scan stands is on the taskbar too, while the user does something else."""
        at_work = (ScanState.RUNNING, ScanState.WAITING, ScanState.PAUSED)
        scan = next((s for s in self._scans if s.progress.state in at_work), None)
        words = []
        if scan is not None:
            doing, share = activity(scan.progress), percent(scan.progress)
            if doing is Activity.NEEDS_USER or self._needs_user(scan.progress):
                words.append("Needs you:")
            elif doing is not Activity.BUSY:
                words.append(f"{STATE_LABELS[scan.progress.state]}:")
            if share is not None:
                words.append(f"{share}%")
            words += [scan_name(scan), "- "]
        self.setWindowTitle(" ".join(words) + "SourceFinder")

    # scan controls

    def _states(self) -> set[ScanState]:
        return {scan.progress.state for scan in self._scans}

    def _resumable(self) -> list[int]:
        ids = self._scope.scan_ids if self._scope else ()
        return [s.scan_id for s in self._scans if s.scan_id in ids and can_resume(s)]

    def _offers_resume(self) -> bool:
        """Whether the main button goes on with a scan instead of pausing one."""
        states = self._states()
        active = any(state.is_active for state in states)
        return ScanState.PAUSED in states or (not active and bool(self._resumable()))

    def _show_controls(self) -> None:
        active = any(state.is_active for state in self._states())
        resume = self._offers_resume()
        self.pause_button.setText("Resume Scan" if resume else "Pause Scan")
        self.pause_button.setEnabled(active or resume)
        self.stop_button.setEnabled(active)
        self.pause_button.setVisible(active or resume)
        self.stop_button.setVisible(active)
        self.self_test_action.setEnabled(not active)  # both need the one browser window
        idle = self._idle_scan() is not None and not self._on_stores_page()
        for action in (self.rescan_action, self.full_action, self.delete_action):
            action.setEnabled(idle)

    def _idle_scan(self) -> ScanSummary | None:
        """The scan that is shown, if it is a single one and at rest."""
        only = self._scope.scan_ids if self._scope and self._scope.kind == "scan" else ()
        return next(
            (s for s in self._scans if s.scan_id in only and not s.progress.state.is_active), None
        )

    def _pause_or_resume(self) -> None:
        if ScanState.PAUSED in self._states():
            self._command(self._controller.resume)
        elif any(state.is_active for state in self._states()):
            self._command(self._controller.pause)
        else:
            ids = self._resumable()
            self._command(lambda: self._controller.resume(ids))

    def stop_scan(self) -> None:
        self._command(self._controller.stop)

    def _command(
        self,
        work: Callable[[], Any],
        done: Callable[[Any], None] | None = None,
        failed: Callable[[Exception], None] | None = None,
    ) -> None:
        def finished(value: Any) -> None:
            if done is not None:
                done(value)
            self.refresh()

        self.bridge.command(work, finished, failed)

    def _input_error(self, message: str | None) -> None:
        self.input_hint.setText(message or "")
        self.input_hint.setVisible(bool(message))
        self.input.set_invalid(bool(message))

    def start_scan(self) -> None:
        inputs, error = parse_inputs(self.input.toPlainText())
        if error:
            self._input_error(error)
            return
        new, ids = [], []
        for text in inputs:
            scan = unfinished_scan(text, self._scans)
            # With another search mode it is a new question, which takes over what is known.
            if scan is None or scan.mode is not self.mode.value():
                new.append(text)
            else:
                ids.append(scan.scan_id)
        self._start(new, demo=False, unfinished=tuple(dict.fromkeys(ids)))

    def start_demo(self) -> None:
        self._start([DEMO_STORE], demo=True)

    def open_csv(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Scan Products from a CSV File", "", "CSV files (*.csv)"
        )
        if path:
            self._start([path], demo=False)

    def rescan(self) -> None:
        if (scan := self._idle_scan()) is not None:
            self._start([scan.input_text], demo=scan.demo, mode=scan.mode)

    def rescan_store(self, scan_id: int) -> None:
        """From the list of stores, which stays open."""
        scan = next((s for s in self._scans if s.scan_id == scan_id), None)
        if scan is not None:
            self._start([scan.input_text], demo=scan.demo, mode=scan.mode, stay=True)

    def search_all_again(self) -> None:
        if (scan := self._idle_scan()) is None:
            return
        box = QMessageBox(self)
        box.setWindowTitle("Search All Products Again")
        box.setText(f"Search all products of {scan_name(scan)} again?")
        box.setInformativeText(
            "Normally only new and changed products are searched. This takes as long as the first"
            " scan of the store. Your approvals and rejections are kept."
        )
        again = box.addButton("Search All Again", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole))
        box.exec()
        if box.clickedButton() is again:
            self._start([scan.input_text], demo=scan.demo, mode=scan.mode, full=True)

    def _start(
        self,
        inputs: list[str],
        *,
        demo: bool,
        mode: SearchMode | None = None,
        full: bool = False,
        unfinished: tuple[int, ...] = (),
        stay: bool = False,
    ) -> None:
        """``mode`` is given for a store from the list. Otherwise the user has just entered it.

        ``unfinished`` are scans that go on where they stopped. ``stay`` leaves the page as it is.
        """
        running = tuple(i for i in self._batch if self._is_active(i) and i not in unfinished)
        waiting = [i for i in unfinished if not self._is_going(i)]
        how = self.mode.value() if mode is None else mode

        def work() -> list[int]:
            if waiting:
                self._controller.resume(waiting)
            return self._controller.start(inputs, demo=demo, mode=how, full=full) if inputs else []

        def started(scan_ids: list[int]) -> None:
            self._batch = (*running, *unfinished, *scan_ids)
            kind = "batch" if len(self._batch) > 1 else "scan"
            self._wanted = (kind, self._batch)
            self._save_batch()
            if not demo and mode is None:
                self.input.clear()
            if stay:
                return
            self.show_results()
            self.show_view(ResultView.ALL)
            if unfinished:
                self.export_bar.say(self._continued(unfinished))

        self._command(work, started)

    def _continued(self, scan_ids: tuple[int, ...]) -> str:
        if len(scan_ids) > 1:
            return f"{plural(len(scan_ids), 'store')} go on where they stopped"
        scan = next(s for s in self._scans if s.scan_id == scan_ids[0])
        share = percent(scan.progress)
        where = "" if share is None else f", at {share}%"
        return f"{scan_name(scan)} goes on where it stopped{where}"

    def save_log(self) -> None:
        """Save the log as one file and open its folder, so that it can be sent to someone."""

        def saved(path: Path) -> None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))
            box = QMessageBox(self)
            box.setWindowTitle("SourceFinder")
            box.setText("The log file is saved.")
            box.setInformativeText(
                f"“{path.name}” is in the folder {path.parent}. It says when which website had "
                "trouble and how far the scans got, and lists your scanned products with what was "
                "found for them. SourceFinder sends it nowhere."
            )
            box.open()

        config = self._config
        self.bridge.slow(
            lambda: self._services.save_log(config),
            saved,
            lambda error: self.export_bar.say(f"Log not saved. {error}", tone="bad"),
        )

    def open_self_test(self) -> None:
        shop = next((scan.input_text for scan in self._scans if scan.source is Source.EBAY), "")
        config = self._config
        self._self_test = SelfTestDialog(
            self.bridge,
            lambda store, progress, cancel: self._services.self_test(
                store, config, progress, cancel
            ),
            self.input.toPlainText().strip() or shop,
            self,
        )
        self._self_test.open()

    def _is_going(self, scan_id: int) -> bool:
        going = (ScanState.QUEUED, ScanState.RUNNING, ScanState.WAITING)
        return any(s.scan_id == scan_id and s.progress.state in going for s in self._scans)

    def _is_active(self, scan_id: int) -> bool:
        return any(s.scan_id == scan_id and s.progress.state.is_active for s in self._scans)

    def _retry_failed(self) -> None:
        self._retry(self._scope.scan_ids if self._scope else ())

    def _decide_all(self, decision: Decision) -> None:
        """Settle the uncertain results of the stores shown, after asking once."""
        scan_ids = self._scope.scan_ids if self._scope else ()
        if not scan_ids:
            return
        before = time.time()

        def ask(count: int) -> None:
            if count and self._confirm_all(decision, count):
                self._command(
                    lambda: self._controller.decide_all(scan_ids, decision, before), decided
                )

        def decided(result: tuple[int, float]) -> None:
            count, self._last_bulk = result
            done = "Approved" if decision is Decision.APPROVED else "Rejected"
            self.close_inspector()  # its product has been decided too
            self.saved_csv.decided(scan_ids)
            self.export_bar.say(f"{done} {plural(count, 'product')}")

        self.bridge.query(
            lambda: self._controller.result_count(ResultQuery(scan_ids, ResultView.REVIEW)), ask
        )

    def _confirm_all(self, decision: Decision, count: int) -> bool:
        approve = decision is Decision.APPROVED
        box = QMessageBox(self)
        box.setWindowTitle("SourceFinder")
        box.setText(f"{'Approve' if approve else 'Reject'} {plural(count, 'uncertain product')}?")
        box.setInformativeText(
            (
                "Their links go into the CSV although nobody has checked them."
                if approve
                else "Their links do not go into the CSV."
            )
            + " Undo in the Review list takes this back until you close SourceFinder."
        )
        yes = box.addButton(
            "Approve All" if approve else "Reject All", QMessageBox.ButtonRole.AcceptRole
        )
        box.setDefaultButton(box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole))
        box.exec()
        return box.clickedButton() is yes

    def _undo_all(self) -> None:
        key, self._last_bulk = self._last_bulk, None
        scan_ids = self._scope.scan_ids if self._scope else ()

        def undone(count: int) -> None:
            self.export_bar.say(f"{plural(count, 'product')} back in Review")
            self.saved_csv.decided(scan_ids)

        if key is not None:
            self._command(lambda: self._controller.undo_all(key), undone)

    def _retry(self, scan_ids: tuple[int, ...]) -> None:
        def work() -> int:
            return sum(self._controller.retry_failed(scan_id) for scan_id in scan_ids)

        self._command(
            work, lambda count: self.export_bar.say(f"Trying {plural(count, 'product')} again")
        )

    def delete_scope(self) -> None:
        if self._scope is None or (scan := self._idle_scan()) is None:
            return
        scan_id, title = scan.scan_id, self._scope.title
        box = QMessageBox(self)
        box.setWindowTitle("Delete Results")
        box.setText(f"Delete all results of {title}?")
        box.setInformativeText(
            "The next scan of this store has to search its products again. Your approvals and"
            " rejections are kept. It cannot be undone."
            if not scan.outdated
            else "The newer scan of this store stays, with your approvals and rejections. It cannot"
            " be undone."
        )
        delete = box.addButton("Delete Results", QMessageBox.ButtonRole.DestructiveRole)
        keep = box.addButton("Keep", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(keep)
        box.exec()
        if box.clickedButton() is delete:
            self._wanted = None
            self.close_inspector()
            self._command(
                lambda: self._controller.remove(scan_id),
                lambda _none: self.export_bar.say(f"Deleted {title}"),
            )

    # stores and filters

    def _scope_chosen(self, index: int) -> None:
        if 0 <= index < len(self._scopes):
            scope = self._scopes[index]
            self._wanted = (scope.kind, scope.scan_ids)
            self.close_inspector()
            self._open_first = self._view is ResultView.REVIEW
            self.refresh()

    def show_view(self, view: ResultView) -> None:
        self._view = view
        self.tabs[view].setChecked(True)
        self.close_inspector()
        self._open_first = view is ResultView.REVIEW
        self.refresh()

    # list of stores

    def _on_stores_page(self) -> bool:
        return self.pages.currentWidget() is self.stores_page

    def show_stores(self) -> None:
        if not self._scans:
            return
        self.close_inspector()
        self.pages.setCurrentWidget(self.stores_page)
        self.stores_page.show_stores(self._scans, self._queue, sort=True)
        self.stores_page.focus_first()
        self._show_controls()
        self._show_notices()

    def show_results(self) -> None:
        if not self._on_stores_page():
            return
        self.pages.setCurrentWidget(self.results_page)
        self.stores_button.setFocus()
        self._show_controls()
        self._show_notices()

    def open_store(self, scan_id: int) -> None:
        self._wanted = ("scan", (scan_id,))
        self.show_results()
        self.show_view(ResultView.ALL)

    def resume_store(self, scan_id: int) -> None:
        self._wanted = ("scan", (scan_id,))
        self._command(lambda: self._controller.resume([scan_id]))

    def resume_all(self) -> None:
        """Go on with every unfinished store, one after another."""
        ids = [s.scan_id for s in self._scans if can_resume(s) and not s.outdated and not s.demo]
        self._command(lambda: self._controller.resume(ids))

    def _drop(self, scan_id: int) -> None:
        self._command(lambda: self._controller.drop(scan_id))

    def _show_queue_folder(self) -> None:
        if self._queue is not None and self._queue.path:
            self._show_file(self._queue.path)

    def _show_file(self, path: str) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).parent)))

    # notices

    def _act_on_notice(self, action: Action, scan_ids: tuple[int, ...]) -> None:
        if action is Action.STORES:
            self.show_stores()
        elif action is Action.FOLDER:
            self._show_queue_folder()
        elif action is Action.BROWSER:
            self._services.show_browser()
        elif action in (Action.RESUME, Action.TRY_NOW):
            self._command(lambda: self._controller.resume(scan_ids))
        elif action is Action.SEARCH_AGAIN:
            self._retry(scan_ids)
        else:
            self.show_coverage([scan for scan in self._scans if scan.scan_id in scan_ids])

    def show_coverage(self, scans: Sequence[ScanSummary]) -> None:
        def work() -> list[tuple[str, Partition]]:
            return [
                (scan_name(scan), part)
                for scan in scans
                for part in self._controller.partitions(scan.scan_id)
            ]

        def show(parts: list[tuple[str, Partition]]) -> None:
            CoverageDialog(parts, self).exec()

        self.bridge.query(work, show)

    def _show_failure(self, error: Exception) -> None:
        text = (
            str(error)
            if isinstance(error, ValueError)
            else "That did not work. The log file has the details."
        )
        self.export_bar.say(text or "That did not work.", tone="bad")

    # table and review

    def _show_empty_state(self) -> None:
        first_use = not self._scans
        self.store_head.setVisible(not first_use)  # a row of zeros tells nobody anything
        self.export_line.setVisible(not first_use)
        self.export_bar.setVisible(not first_use)
        if self.model.rowCount():
            self.stack.setCurrentIndex(0)
            return
        self.empty_title.setText("Paste an eBay store link to start")
        self.empty_title.setVisible(first_use)
        self.empty_text.setText(FIRST_USE if first_use else EMPTY_VIEWS[self._view])
        self.empty_text.setFixedHeight(self.empty_text.heightForWidth(self.empty_text.width()))
        self.empty_demo.setVisible(first_use)
        self.stack.setCurrentIndex(1)

    def _row_changed(self, current: Any, _previous: Any) -> None:
        if not current.isValid():
            return
        self._place = current.row()
        row = self.table.current_row()
        if self.inspector.isVisible() and row and row.listing_id == self.inspector.listing_id:
            return  # the open product has moved to another place
        self._inspect_current()

    def _inspect_current(self) -> None:
        row = self.table.current_row()
        if row is None:
            return
        scan_id, listing_id = row.scan_id, row.listing_id
        self._look_ahead()

        def show(item: ReviewItem | None) -> None:
            current = self.table.current_row()
            if item is None or current is None or current.listing_id != listing_id:
                return
            self.inspector.show_item(item)
            if not self.inspector.isVisible():
                self.inspector.setVisible(True)
                self.margin.setVisible(False)
                self.table.scrollTo(self.table.currentIndex())

        self.bridge.query(lambda: self._controller.detail(scan_id, listing_id), show)

    def _look_ahead(self) -> None:
        """Have the pictures of the next products ready when their turn comes."""
        place, controller = self.table.currentIndex().row() + 1, self._controller
        rows = [r for r in map(self.model.row_at, range(place, place + AHEAD)) if r is not None]

        def prepare(items: list[ReviewItem | None]) -> None:
            for item in items:
                if item is not None:
                    self.inspector.prepare(item)

        self.bridge.query(
            lambda: [controller.detail(r.scan_id, r.listing_id) for r in rows], prepare
        )

    def close_inspector(self) -> None:
        self.inspector.setVisible(False)
        self.inspector.forget()
        self._open_first = False
        self.margin.setVisible(True)
        self._follow_row = None
        self.table.selectionModel().clear()

    def _sync_inspector(self) -> None:
        """After new data: go on to the next product after a decision, else keep the open one."""
        if self._open_first:
            self._open_first = False
            if self.model.rowCount():
                self.table.setFocus()  # for the keys that decide and move on
                self._open_row(0)
            return
        if self._follow_row is not None:
            target, self._follow_row = min(self._follow_row, self.model.rowCount() - 1), None
            if target < 0:
                self.close_inspector()
                return
            self._open_row(target)
            return
        shown = self.inspector.listing_id
        if not self.inspector.isVisible() or shown is None:
            return
        current = self.table.current_row()
        if current is not None and current.listing_id != shown:
            # Rows moved. Swapping the open product here could put an approval on the wrong one.
            if (place := self.model.place_of(shown)) is not None:
                self.table.selectRow(place)
            else:
                self.table.selectionModel().clear()

    def _open_row(self, place: int) -> None:
        if self.table.currentIndex().row() == place:
            self._inspect_current()  # another product has moved up to this place
        else:
            self.table.selectRow(place)

    def _decide(
        self, work: Callable[[], None], said: str, listing_id: str, *, undo: bool = True
    ) -> None:
        def done(_none: Any) -> None:
            self._decisions += 1  # an answer read before this decision must not be shown
            self.saved_csv.decided(self._scope.scan_ids if self._scope else ())
            self._follow_row = self._place if self.inspector.isVisible() else None
            self._undoable = listing_id if undo else None
            self.export_bar.say(said, ("Undo", self._undo) if undo else None)

        def failed(error: Exception) -> None:
            self.inspector.release()
            self._show_failure(error)

        self._command(work, done, failed)

    def approve(self, listing_id: str, asin: str) -> None:
        self._decide(
            lambda: self._controller.approve(listing_id, asin), f"Approved {asin}", listing_id
        )

    def assign(self, listing_id: str, asin: str) -> None:
        self._decide(lambda: self._controller.assign(listing_id, asin), f"Added {asin}", listing_id)

    def reject(self, listing_id: str, asin: str) -> None:
        self._decide(
            lambda: self._controller.reject(listing_id, asin), f"Rejected {asin}", listing_id
        )

    def clear_decision(self, listing_id: str) -> None:
        self._decide(
            lambda: self._controller.clear_decision(listing_id),
            "Decision undone",
            listing_id,
            undo=False,
        )

    def _forget_undo(self) -> None:
        self._undoable = None

    def _undo(self) -> None:
        if self._undoable:
            self.clear_decision(self._undoable)

    # export

    def copy_links(self) -> None:
        if self._scope is None:
            return
        ids = self._scope.scan_ids

        def copied(links: list[str]) -> None:
            QGuiApplication.clipboard().setText("\n".join(links))
            self.export_bar.say(f"{plural(len(links), 'link')} copied")

        self.bridge.slow(lambda: self._controller.links(ids), copied)

    def export(self, fmt: ExportFormat, everything: bool = False) -> None:
        bar = self.export_bar
        if self._scope is None or not (bar.links if everything else bar.new_links):
            return
        only_new = self._config.export_new_only and not everything
        ids = self._scope.scan_ids
        scans = [scan for scan in self._scans if scan.scan_id in ids]
        name = export_name(
            [scan_name(s) for s in scans],
            fmt,
            demo=any(s.demo for s in scans),
            new=only_new and bar.new_links < bar.links,
        )
        kind = "CSV files (*.csv)" if fmt is ExportFormat.CSV else "Text files (*.txt)"
        folder = self._export_folder()
        path, _ = QFileDialog.getSaveFileName(self, "Export", str(folder / name), kind)
        if not path:
            return
        header = self._config.export_header and fmt is ExportFormat.CSV
        self._set_setting("export_folder", str(Path(path).parent))

        def exported(report: ExportReport) -> None:
            what = "ASIN" if fmt is ExportFormat.ASIN else "link"
            if report.exported_before:
                what = f"new {what}"
            folder = QUrl.fromLocalFile(str(Path(report.path).parent))

            def show_folder() -> None:
                QDesktopServices.openUrl(folder)

            self.export_bar.say(
                f"{plural(report.count, what)} saved to {Path(report.path).name}",
                ("Show in Folder", show_folder),
            )

        def failed(error: Exception) -> None:
            reason = (
                "The file is open in another program."
                if isinstance(error, PermissionError)
                else str(error)
            )
            self.export_bar.say(f"Export not saved. {reason}", tone="bad")

        self.bridge.slow(
            lambda: self._controller.export(path, fmt, header, ids, only_new=only_new),
            exported,
            failed,
        )

    def _export_folder(self) -> Path:
        """Where the last export went, else where the app saves its own CSV files."""
        last = self._setting("export_folder", "")
        if last and Path(last).is_dir():
            return Path(last)
        folder = csv_folder(self._config)
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            return Path.home()
        return folder

    def _csv_updated(self, report: ExportReport) -> None:
        """The file that the app has saved by itself now holds the latest decisions."""
        if self._queue is not None and self._queue.path == report.path:
            self._queue = replace(self._queue, links=report.count)
            self._show_notices()

    def _csv_not_updated(self, path: Path, error: Exception) -> None:
        reason = (
            "it is open in another program"
            if isinstance(error, PermissionError)
            else str(error) or "it cannot be written"
        )
        self.export_bar.say(
            f"{path.name} lacks your latest decisions, because {reason}. Use Export CSV.",
            tone="bad",
        )

    def _toggle_header(self, on: bool) -> None:
        self._apply_config(replace(self._config, export_header=on))

    # settings

    def open_settings(self) -> None:
        dialog = SettingsDialog(self._config, self)
        dialog.config_saved.connect(self._apply_config)
        dialog.exec()
        self._input_error(None)
        self.refresh()

    def _apply_config(self, config: AppConfig) -> None:
        try:
            self._store_config(config)
        except OSError as error:
            self.export_bar.say(f"Settings not saved. {error.strerror or error}", tone="bad")
            return
        self._config = config
        self.export_bar.set_header(config.export_header)
        self._command(lambda: self._controller.apply_config(config))

    def _setting(self, name: str, default: str) -> str:
        return str(self._settings.value(name, default)) if self._settings else default

    def _set_setting(self, name: str, value: Any) -> None:
        if self._settings:
            self._settings.setValue(name, value)

    def _remember_mode(self, mode: SearchMode) -> None:
        self._apply_config(replace(self._config, search=replace(self._config.search, mode=mode)))

    def _save_batch(self) -> None:
        self._set_setting("batch", ",".join(map(str, self._batch)))

    def _restore_window(self) -> None:
        saved = self._setting("batch", "")
        self._batch = tuple(int(part) for part in saved.split(",") if part.isdigit())
        if self._settings and (geometry := self._settings.value("geometry")):
            self.restoreGeometry(geometry)
            if not self.isMaximized() and not self.isFullScreen():
                # the window may have been larger, or on a screen that is gone
                at = QGuiApplication.screenAt(self.geometry().center()) or self.screen()
                self.setGeometry(fitted(self.geometry(), at.availableGeometry()))

    # window

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._closing:
            event.accept()
            return
        busy = {ScanState.RUNNING, ScanState.QUEUED, ScanState.WAITING} & self._states()
        if busy and not self._confirm_close():
            event.ignore()
            return
        self._closing = True
        self._set_setting("geometry", self.saveGeometry())
        self._pulse.stop()
        if self._self_test is not None:
            self._self_test.cancel()  # the program ends only after the test has closed its browser
        self.hide()
        self.bridge.close()
        self.images.close()
        try:
            self.saved_csv.finish()
        except Exception:  # the results are safe in the database
            log.exception("The saved CSV could not be updated")
        self._controller.shutdown()
        event.accept()

    def _confirm_close(self) -> bool:
        box = QMessageBox(self)
        box.setWindowTitle("SourceFinder")
        box.setText("A scan is still running.")
        box.setInformativeText(
            "Everything scanned so far is saved. Next time, SourceFinder shows your stores with"
            " their progress, and Resume Scan goes on from there."
        )
        close = box.addButton("Close", QMessageBox.ButtonRole.AcceptRole)
        stay = box.addButton("Keep Scanning", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(stay)
        box.exec()
        return box.clickedButton() is close


def _log_qt_message(kind: QtMsgType, _: QMessageLogContext, text: str) -> None:
    """What Qt has to say goes to the log. An app without a console would lose it."""
    level = {QtMsgType.QtDebugMsg: logging.DEBUG, QtMsgType.QtInfoMsg: logging.INFO}
    log.log(level.get(kind, logging.WARNING), "Qt: %s", text)


def run(controller: ScanController, config: AppConfig) -> int:
    """Open the window and return the exit code once it is closed."""
    from sourcefinder.ui.real_services import create_services

    qInstallMessageHandler(_log_qt_message)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    assert isinstance(app, QApplication)
    app.setApplicationName("SourceFinder")
    app.setApplicationDisplayName("SourceFinder")
    theme.apply_theme(app)
    app.setWindowIcon(theme.app_icon())
    GarbageCollector(app)
    settings = QSettings(str(data_dir() / "window.ini"), QSettings.Format.IniFormat)
    window = MainWindow(controller, config, create_services(), settings=settings)
    window.show()
    return app.exec()

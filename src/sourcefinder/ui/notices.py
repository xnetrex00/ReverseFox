"""Messages above the results that need attention, and the rules for when they appear."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from sourcefinder.config import AppConfig
from sourcefinder.models import Issue, QueueReport, ScanProgress, ScanState, ScanSummary
from sourcefinder.ui import theme
from sourcefinder.ui.text import moment, number, plural, scan_name, still_going
from sourcefinder.ui.widgets import button, icon_button, label

ISSUE_TEXT = {
    Issue.QUOTA: "A usage limit is reached.",
    Issue.RATE_LIMITED: "A website allows only a limited number of searches at a time.",
    Issue.BLOCKED: "A website stopped the search. Look at the open browser window.",
    Issue.OFFLINE: "No connection. The scan continues by itself once it is back.",
    Issue.INVALID_STORE: "This eBay store or seller was not found. Check the link.",
    Issue.UNKNOWN: "The scan ran into a problem.",
}


class Action(Enum):
    BROWSER = "Open Browser Window"
    RESUME = "Resume Scan"
    TRY_NOW = "Try Again Now"
    SEARCH_AGAIN = "Search Again"
    COVERAGE = "Show Details"
    FOLDER = "Show in Folder"
    STORES = "Show Stores"


@dataclass(frozen=True)
class Notice:
    key: str
    text: str
    tone: str = "warn"
    actions: tuple[Action, ...] = ()
    #: The scans that the actions apply to. Also tells one event from the next, so that a
    #: dismissed notice stays gone but a new event shows up again.
    scan_ids: tuple[int, ...] = ()
    dismissable: bool = True


def issue_notice(progress: ScanProgress, name: str = "", *, resumable: bool = False) -> Notice:
    """Why a scan is held up, and what the user can do about it.

    ``name`` is given if the notice is about another store than the one shown. ``resumable`` says
    that a "Resume Scan" button for this scan is on the screen already.
    """
    assert progress.issue is not None
    stopped = progress.state.is_resumable
    actions = []
    # One blocked website does not stop the others, so a scan can be blocked and running.
    away = progress.issue in (Issue.BLOCKED, Issue.RATE_LIMITED)
    if progress.issue is Issue.BLOCKED and progress.resumes_at is not None and not stopped:
        actions.append(Action.BROWSER)
    if stopped:
        if progress.issue is not Issue.INVALID_STORE and not resumable:
            actions.append(Action.RESUME)
    elif progress.state is ScanState.WAITING or away:
        actions.append(Action.TRY_NOW)
    text = progress.message or ISSUE_TEXT.get(progress.issue, ISSUE_TEXT[Issue.UNKNOWN])
    if progress.resumes_at is not None and not stopped:
        text = f"{text.rstrip('. ')}. The next try is {moment(progress.resumes_at)}."
        if away:
            text += f" {still_going(progress)}"
    if name:
        text = f"{name}: {text}"
    tone = "bad" if stopped else "warn"
    return Notice("issue", text, tone, tuple(actions), (progress.scan_id,), dismissable=False)


def scan_notices(
    scans: Sequence[ScanSummary],
    scope: Sequence[int],
    progress: ScanProgress | None,
    *,
    resumable: bool = False,
) -> list[Notice]:
    """What the user should know about the scans, most urgent first."""
    result = []
    shown = [scan for scan in scans if scan.scan_id in scope]
    if progress is not None and progress.issue is not None:
        result.append(issue_notice(progress, resumable=resumable))
    lost = [
        scan for scan in shown if scan.progress.state is ScanState.INTERRUPTED and not scan.outdated
    ]
    if lost:
        text = f"The scans of {plural(len(lost), 'store')} were interrupted."
        if len(lost) == 1:
            done = lost[0].progress
            text = (
                f"The scan of {scan_name(lost[0])} was interrupted after {number(done.scanned)} of"
                f" {number(done.discovered)} products."
            )
        result.append(
            Notice(
                "interrupted",
                f"{text} Everything scanned so far is saved.",
                actions=() if resumable else (Action.RESUME,),
                scan_ids=tuple(scan.scan_id for scan in lost),
            )
        )
    # A scan that has stopped early searches them when it goes on.
    left = [s for s in shown if s.progress.unsearched and s.progress.state is ScanState.COMPLETED]
    if left:
        count = plural(sum(scan.progress.unsearched for scan in left), "product")
        result.append(
            Notice(
                "unsearched",
                f"{count} could not be searched because a website was out of reach.",
                actions=(Action.SEARCH_AGAIN,),
                scan_ids=tuple(scan.scan_id for scan in left),
            )
        )
    again = [s for s in shown if s.progress.second_look and s.progress.state is ScanState.COMPLETED]
    if again and not left:
        count = plural(sum(scan.progress.second_look for scan in again), "uncertain product")
        text = f"{count} got no second look, because a website did not let the app in."
        if len(again) == 1 and again[0].progress.message:
            text = again[0].progress.message
        result.append(
            Notice(
                "second look",
                f"{text} Everything else is done. You can try again later.",
                actions=(Action.SEARCH_AGAIN,),
                scan_ids=tuple(scan.scan_id for scan in again),
            )
        )
    # Before the reading has ended, other messages say what is going on.
    partial = [
        scan
        for scan in shown
        if scan.progress.coverage_complete is False
        and (scan.progress.discovery_done or scan.progress.state is ScanState.COMPLETED)
    ]
    if partial:
        names = ", ".join(scan_name(scan) for scan in partial[:3])
        more = " and others" if len(partial) > 3 else ""
        result.append(
            Notice(
                "coverage",
                f"Not every product of {names}{more} was read, so some links are missing.",
                actions=(Action.COVERAGE,),
                scan_ids=tuple(scan.scan_id for scan in partial),
            )
        )
    if any(scan.demo for scan in shown):
        result.append(
            Notice(
                "demo",
                "Demo mode. These products and links are invented and do not exist.",
                dismissable=False,
            )
        )
    return result


def queue_notice(
    report: QueueReport | None, scans: Sequence[ScanSummary], config: AppConfig
) -> Notice | None:
    """How the queue ended, for someone who comes back in the morning. None while it runs."""
    if report is None or report.finished_at is None:
        return None
    stores = [scan for scan in scans if scan.scan_id in report.scan_ids and not scan.demo]
    if not stores:
        return None
    failed = [scan for scan in stores if scan.progress.state is ScanState.FAILED]
    if len(stores) == 1:
        text = f"{scan_name(stores[0])} {'could not be scanned' if failed else 'is done'}."
    elif failed:
        names = ", ".join(scan_name(scan) for scan in failed[:3])
        more = " and others" if len(failed) > 3 else ""
        done = len(stores) - len(failed)
        text = (
            f"{done} of {len(stores)} stores {'is' if done == 1 else 'are'} done."
            f" {names}{more} could not be scanned."
        )
    else:
        text = f"All {len(stores)} stores are done."
    actions = []
    link = "new link" if config.export_new_only else "link"
    if report.error:
        text += f" The CSV could not be saved, so please export it. {report.error}"
    elif report.path is not None:
        text += f" {plural(report.links, link)} saved in {Path(report.path).name}."
        actions.append(Action.FOLDER)
    elif config.queue.save_csv and len(failed) < len(stores):
        text += f" There were no {link}s, so no file was saved."
    if len(stores) > 1:
        actions.append(Action.STORES)
    return Notice(
        f"queue {report.finished_at.isoformat()}",
        text,
        "warn" if failed or report.error else "info",
        tuple(actions),
        report.scan_ids,
    )


class NoticeArea(QWidget):
    def __init__(self, act: Callable[[Action, tuple[int, ...]], None]) -> None:
        super().__init__()
        self._act = act
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 10)
        self._layout.setSpacing(8)
        self._shown: list[tuple[Notice, QFrame]] = []
        self._dismissed: set[tuple[str, tuple[int, ...]]] = set()
        self.setVisible(False)

    @property
    def notices(self) -> dict[str, Notice]:
        return {notice.key: notice for notice, _ in self._shown}

    def show_notices(self, notices: Sequence[Notice]) -> None:
        wanted = [n for n in notices if (n.key, n.scan_ids) not in self._dismissed]
        if wanted == [notice for notice, _ in self._shown]:
            return
        for _, frame in self._shown:
            self._layout.removeWidget(frame)
            frame.hide()
            frame.deleteLater()
        self._shown = [(notice, self._frame(notice)) for notice in wanted]
        for _, frame in self._shown:
            self._layout.addWidget(frame)
        self.setVisible(bool(wanted))

    def dismiss(self, notice: Notice) -> None:
        self._dismissed.add((notice.key, notice.scan_ids))
        self.show_notices([shown for shown, _ in self._shown])

    def _frame(self, notice: Notice) -> QFrame:
        frame = QFrame()
        frame.setProperty("role", "notice")
        row = QHBoxLayout(frame)
        row.setContentsMargins(14, 6, 6, 6)
        row.setSpacing(8)
        mark = QLabel()
        mark.setFixedSize(8, 8)
        color = {"bad": theme.BAD, "info": theme.MUTED}.get(notice.tone, theme.WARN)
        mark.setStyleSheet(f"background: {color}; border-radius: 4px;")
        row.addWidget(mark)
        row.addSpacing(4)
        row.addWidget(label(notice.text, wrap=True), 1)
        for action in notice.actions:
            kind = "primary" if action is Action.BROWSER else ""  # the scan waits for the user
            row.addWidget(button(action.value, self._runner(action, notice.scan_ids), kind))
        if notice.dismissable:
            close = icon_button("close", "Dismiss")
            close.clicked.connect(lambda _checked=False: self.dismiss(notice))
            row.addWidget(close)
        else:
            frame.setMinimumHeight(48)
            row.addSpacing(8)
        return frame

    def _runner(self, action: Action, scan_ids: tuple[int, ...]) -> Callable[[], None]:
        def run() -> None:
            self._act(action, scan_ids)

        return run

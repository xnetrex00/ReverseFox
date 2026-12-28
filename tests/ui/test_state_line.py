"""Seeing at a glance whether the scan runs, waits or needs the user."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from fake_controller import FakeController
from ui_harness import Harness, wait_until

from sourcefinder.models import Issue, ScanProgress, ScanState
from sourcefinder.ui.notices import issue_notice
from sourcefinder.ui.state_line import Activity, activity
from sourcefinder.ui.text import trouble


@pytest.mark.parametrize(
    ("state", "issue", "expected"),
    [
        (ScanState.RUNNING, None, Activity.BUSY),
        (ScanState.RUNNING, Issue.BLOCKED, Activity.BUSY),  # the other websites go on
        (ScanState.WAITING, Issue.RATE_LIMITED, Activity.WAITS),
        (ScanState.WAITING, Issue.OFFLINE, Activity.WAITS),
        (ScanState.WAITING, Issue.BLOCKED, Activity.NEEDS_USER),
        (ScanState.PAUSED, None, Activity.PAUSED),
        (ScanState.PAUSED, Issue.UNKNOWN, Activity.NEEDS_USER),
        (ScanState.COMPLETED, None, Activity.DONE),
        (ScanState.FAILED, Issue.UNKNOWN, Activity.FAILED),
        (ScanState.QUEUED, None, Activity.NONE),
        (ScanState.STOPPED, None, Activity.NONE),
    ],
)
def test_every_state_has_its_sign(
    state: ScanState, issue: Issue | None, expected: Activity
) -> None:
    assert activity(ScanProgress(1, state, issue=issue)) is expected


def test_window_and_taskbar_say_how_the_scan_stands(harness: Harness) -> None:
    controller = FakeController(rate=0)
    scan = controller.add("shop", 1000, 350, state=ScanState.RUNNING)
    window = harness.open(controller)
    sign = window.state_line.sign
    assert window.windowTitle() == "35% shop - SourceFinder"
    assert sign.isVisible() and sign._timer.isActive()
    later = datetime.now().astimezone() + timedelta(minutes=5)
    controller.set(scan, state=ScanState.WAITING, issue=Issue.BLOCKED, resumes_at=later)
    wait_until(lambda: window.state_label.text() == "Waiting for you")
    assert window.windowTitle() == "Needs you: 35% shop - SourceFinder"
    assert not sign._timer.isActive() and window.state_label.property("tone") == "warn"
    controller.set(scan, issue=Issue.RATE_LIMITED)
    wait_until(lambda: window.state_label.text().startswith("Waiting, next try at "))
    controller.set(scan, message="eBay refuses access at the moment (HTTP 403).")
    wait_until(lambda: window.state_label.text().startswith("Waiting, eBay refuses access, next"))
    controller.set(scan, state=ScanState.COMPLETED, issue=None, resumes_at=None)
    wait_until(lambda: window.windowTitle() == "SourceFinder")
    assert sign.isVisible() and sign.activity is Activity.DONE


def test_another_store_that_needs_the_user_is_not_hidden(harness: Harness) -> None:
    controller = FakeController(rate=0)
    old = controller.add("finished", 100)
    controller.add("blocked", 100, 20, state=ScanState.WAITING, issue=Issue.BLOCKED, message="Hey.")
    window = harness.open(controller)
    window.open_store(old)
    harness.settle(window)
    notice = window.notices.notices["issue"]
    assert notice.text == "blocked: Hey." and notice.scan_ids == (2,)
    assert "waiting with blocked" in window.state_label.text()


def test_a_long_state_never_widens_the_window(harness: Harness) -> None:
    controller = FakeController(rate=0)
    controller.add("shop", 1000, 350, state=ScanState.RUNNING)
    window = harness.open(controller)
    window.resize(window.MINIMUM)
    window.state_line.show_state(Activity.BUSY, "Scanning " + 60 * "a long store name ")
    window._progress = replace(window._progress) if window._progress else None
    harness.settle(window)
    assert window.width() == window.MINIMUM.width()


def test_a_scan_that_only_improves_results_says_so(harness: Harness) -> None:
    controller = FakeController(rate=0)
    scan = controller.add("shop", 1000, 1000, state=ScanState.RUNNING, second_look=80)
    window = harness.open(controller)
    assert window.state_label.text().endswith("second look at 80 uncertain products")
    controller.set(
        scan,
        state=ScanState.WAITING,
        issue=Issue.BLOCKED,
        message="Google asks a question.",
        resumes_at=datetime.now().astimezone() + timedelta(minutes=5),
    )
    wait_until(lambda: window.state_label.text().startswith("Waiting for you"))
    text = window.notices.notices["issue"].text
    assert "Every product has been searched. Only 80 uncertain products may still get" in text


@pytest.mark.parametrize(
    ("message", "read", "goes_on"),
    [
        ("eBay refuses access (HTTP 403).", False, "Products that are already read"),
        ("Amazon refuses access (HTTP 503).", False, "The rest of the store is still read"),
        ("Amazon refuses access (HTTP 503).", True, "Uncertain products are looked up on eBay"),
        ("Google refuses access (HTTP 429).", True, "Only uncertain products need Google"),
        ("eBay refuses access (HTTP 403).", True, "The search on Amazon goes on"),
    ],
)
def test_a_refusing_website_is_named_with_what_goes_on(
    harness: Harness, message: str, read: bool, goes_on: str
) -> None:
    """In the log of a real scan eBay refused its pages for hours, and the window looked idle."""
    away = ScanProgress(
        1,
        ScanState.RUNNING,
        discovery_done=read,
        issue=Issue.RATE_LIMITED,
        message=message,
        resumes_at=datetime.now().astimezone(),
    )
    site = message.split()[0]
    assert trouble(away) == f"{site} refuses access"
    assert trouble(replace(away, issue=Issue.BLOCKED)) == f"{site} asks a question"
    text = issue_notice(away).text
    assert text.startswith(message) and goes_on in text and "The next try is at " in text
    waits = issue_notice(replace(away, state=ScanState.WAITING)).text
    assert waits.endswith("Nothing else is left to do until then.")

    controller = FakeController(rate=0)
    controller.add("shop", 1000, 90, state=ScanState.RUNNING, issue=away.issue, message=message)
    window = harness.open(controller)
    assert f"but {site} refuses access" in window.state_label.text()
    window.show_stores()
    assert window.stores_page.rows[1].state.text() == f"Scanning, but {site} refuses access"


def test_no_website_is_blamed_for_other_trouble() -> None:
    offline = ScanProgress(1, ScanState.WAITING, issue=Issue.OFFLINE, message="eBay is offline")
    assert trouble(offline) == "" and trouble(ScanProgress(1, ScanState.RUNNING)) == ""

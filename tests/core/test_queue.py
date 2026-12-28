"""Several stores in one go, as they run overnight: order, trouble, the saved CSV, sleep."""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from pathlib import Path

import pytest
from fakes import FakeAmazon, FakeStore, Rig, asin, make_listing

from sourcefinder.config import AppConfig, QueueConfig
from sourcefinder.db import Store
from sourcefinder.engine import awake
from sourcefinder.engine import scan as scan_module
from sourcefinder.engine.queue_file import QueueFile
from sourcefinder.interfaces import (
    CAP_IMAGE,
    Blocked,
    InvalidResponse,
    NotConfigured,
    SellerNotFound,
)
from sourcefinder.models import Issue, Listing, Partition, QueueReport, ScanState

type MakeRig = Callable[..., Rig]

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="shows what Windows does")


class Mall(FakeStore):
    """Several stores of ten products each: ``a`` has products 0 to 9, ``b`` 10 to 19, ..."""

    def __init__(self, picture_only: str = "", **options: object) -> None:
        super().__init__([], **options)
        self.picture_only = picture_only
        self.order: list[str] = []

    def products(self, seller: str) -> list[Listing]:
        first = (ord(seller) - ord("a")) * 10
        return [make_listing(n, image_urls=(str(n),)) for n in range(first, first + 10)]

    async def resolve_seller(self, text: str) -> str:
        self.order.append(text)
        await self.step(f"resolve:{text}")
        return text

    async def discover(
        self, seller: str, resume: Sequence[Partition] = ()
    ) -> AsyncIterator[tuple[list[Listing], Partition]]:
        self.listings = self.products(seller)
        async for page in super().discover(seller, resume):
            yield page


def google(**options: object) -> FakeAmazon:
    lens = FakeAmazon(capabilities=(CAP_IMAGE,), **options)  # type: ignore[arg-type]
    lens.name, lens.concurrency = "google", 1
    return lens


@pytest.fixture
def make_rig(store: Store) -> Iterator[MakeRig]:
    rigs: list[Rig] = []

    def make(amazon: FakeAmazon | None = None, **options) -> Rig:
        rigs.append(
            Rig(store, options.pop("shop", None) or Mall(), amazon or FakeAmazon(), **options)
        )
        return rigs[-1]

    yield make
    for rig in rigs:
        rig.controller.shutdown()


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sourcefinder.engine.gate._MAX_BACKOFF", 0.02)
    monkeypatch.setattr("sourcefinder.engine.gate._START_PAUSES", (0.01, 0.01, 0.01))
    monkeypatch.setattr("sourcefinder.engine.scan._POLL", 0.02)
    monkeypatch.setattr("sourcefinder.engine.scan._PATIENCE", 0.0)


def states(rig: Rig) -> dict[str, ScanState]:
    return {s.input_text: s.progress.state for s in rig.controller.scans()}


def finished(rig: Rig, after: QueueReport | None = None, timeout: float = 10) -> QueueReport:
    """Wait for the end of the queue, or of the one that follows ``after``."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        report = rig.controller.queue_report()
        if report is not None and report.finished_at is not None and report != after:
            return report
        time.sleep(0.01)
    raise AssertionError(f"The queue did not end: {states(rig)}, {rig.seen[-1:]}")


def links(numbers: Sequence[int]) -> list[str]:
    return [f"https://www.amazon.de/dp/{asin(n)}" for n in numbers]


def saved(report: QueueReport) -> list[str]:
    assert report.path is not None
    return sorted(Path(report.path).read_text("utf-8").splitlines())


# --------------------------------------------------------------------------- order


def test_stores_run_in_the_order_they_were_entered(make_rig: MakeRig) -> None:
    rig = make_rig()
    ids = rig.controller.start(["b", "a"])
    ids += rig.controller.start(["c"])  # joins while the others run
    report = finished(rig)
    assert rig.shop.order == ["b", "a", "c"]
    assert report.scan_ids == tuple(ids)
    assert report.queue_id == ids[0]
    assert (report.path, report.links, report.error) == (None, 0, "")  # nobody named a folder


def test_the_running_store_leads_the_progress(make_rig: MakeRig) -> None:
    rig = make_rig(FakeAmazon(delay=0.3))
    ids = rig.controller.start(["a", "b", "c"])
    rig.wait(lambda p: p.scan_id == ids[0] and p.scanned > 0)
    progress = rig.controller.progress(ids)
    assert progress is not None
    assert (progress.scan_id, progress.state) == (ids[0], ScanState.RUNNING)


def test_a_queued_store_can_be_taken_out(make_rig: MakeRig) -> None:
    rig = make_rig(FakeAmazon(delay=0.3))
    ids = rig.controller.start(["a", "b", "c"])
    rig.wait(lambda p: p.scan_id == ids[0] and p.scanned > 0)
    rig.controller.drop(ids[1])
    rig.controller.drop(ids[0])  # running: nothing to take out
    report = finished(rig)
    assert report.scan_ids == (ids[0], ids[2])
    assert rig.shop.order == ["a", "c"]
    assert set(states(rig)) == {"a", "c"}


def test_stop_ends_the_queue_without_a_report(make_rig: MakeRig, tmp_path: Path) -> None:
    rig = make_rig(FakeAmazon(delay=0.3), csv_folder=tmp_path / "csv")
    ids = rig.controller.start(["a", "b"])
    rig.wait(lambda p: p.scan_id == ids[0] and p.scanned > 0)
    rig.controller.stop()
    rig.finish(ScanState.STOPPED)
    time.sleep(0.2)
    assert states(rig) == {"a": ScanState.STOPPED, "b": ScanState.STOPPED}
    report = rig.controller.queue_report()
    assert report is not None and report.finished_at is None
    assert not (tmp_path / "csv").exists()

    rig.controller.resume([ids[1], ids[0]])  # the window lists the newest first
    report = finished(rig)
    assert rig.shop.order == ["a", "b"]
    assert saved(report) == links(range(20))


@pytest.mark.parametrize("command", ["stop", "drop"])
def test_a_store_taken_out_while_the_file_is_saved_stays_out(
    make_rig: MakeRig, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    saving, go_on, save = threading.Event(), threading.Event(), QueueFile.save

    def slow_save(self: QueueFile, config: AppConfig, *, final: bool = False) -> None:
        saving.set()
        go_on.wait(10)
        save(self, config, final=final)

    monkeypatch.setattr(QueueFile, "save", slow_save)
    lens = google(hook=lambda what: Blocked("Google", retry_after=3600))
    amazon = FakeAmazon()
    amazon._find = lambda n: [] if n < 10 else FakeAmazon._find(amazon, n)  # type: ignore[method-assign]
    rig = make_rig(amazon, more=[lens])
    first, _ = rig.controller.start(["a", "b"])
    assert saving.wait(10)  # "a" waits for Google and has gone to the end of the queue
    if command == "stop":
        rig.controller.stop()
    else:
        rig.controller.drop(first)
    rig.wait(lambda p: p.scan_id == first and p.state is ScanState.STOPPED)
    go_on.set()
    if command == "stop":
        time.sleep(0.2)
    else:
        finished(rig)
    assert not any(state.is_active for state in states(rig).values())


# --------------------------------------------------------------------------- trouble


def test_an_unknown_store_does_not_stop_the_others(make_rig: MakeRig) -> None:
    def hook(what: str) -> Exception | None:
        return SellerNotFound("Unknown") if what == "resolve:a" else None

    rig = make_rig(shop=Mall(hook=hook))
    rig.controller.start(["a", "b"])
    finished(rig)
    assert states(rig) == {"a": ScanState.FAILED, "b": ScanState.COMPLETED}
    assert rig.shop.order == ["a", "b"]  # another try would not find it either


@pytest.mark.parametrize(
    ("failures", "end"), [(2, ScanState.COMPLETED), (99, ScanState.FAILED)], ids=["once", "always"]
)
def test_a_failed_store_gets_one_more_try_at_the_end(
    make_rig: MakeRig, failures: int, end: ScanState
) -> None:
    left = [InvalidResponse("Garbage")] * failures  # every try asks twice

    def hook(what: str) -> Exception | None:
        return left.pop() if what == "resolve:a" and left else None

    rig = make_rig(shop=Mall(hook=hook))
    first, _ = rig.controller.start(["a", "b"])
    again = rig.wait(lambda p: p.scan_id == first and p.state is ScanState.QUEUED and p.message)
    assert again.message == "Garbage. It is tried again after the other stores."
    finished(rig)
    assert states(rig) == {"a": end, "b": ScanState.COMPLETED}
    assert rig.shop.order[-1] == "a" and rig.shop.order.index("b") == 2


def test_a_browser_that_starts_late_does_not_hold_the_queue(make_rig: MakeRig) -> None:
    left = [NotConfigured("No browser")] * 3
    rig = make_rig(shop=Mall(hook=lambda what: left.pop() if left else None))
    rig.controller.start(["a", "b"])
    finished(rig)
    assert set(states(rig).values()) == {ScanState.COMPLETED}


def test_without_a_browser_the_queue_waits_for_the_user(make_rig: MakeRig, tmp_path: Path) -> None:
    shop = Mall(hook=lambda what: NotConfigured("No browser") if what == "resolve:b" else None)
    rig = make_rig(shop=shop, csv_folder=tmp_path)
    _, second, _ = rig.controller.start(["a", "b", "c"])
    paused = rig.finish(ScanState.PAUSED)
    assert (paused.scan_id, paused.issue) == (second, Issue.NOT_CONFIGURED)
    assert shop.order == ["a"] + ["b"] * 4
    report = rig.controller.queue_report()
    assert report is not None and report.finished_at is None
    assert saved(report) == links(range(10))  # what store a brought is not held back
    shop.hook = None
    rig.controller.resume()
    assert saved(finished(rig)) == links(range(30))


def test_a_chosen_store_runs_before_a_paused_one(make_rig: MakeRig, tmp_path: Path) -> None:
    rig = make_rig(csv_folder=tmp_path)
    rig.shop.hold_after = 0
    (left,) = rig.controller.start(["b"])
    rig.wait(lambda p: p.state is ScanState.RUNNING)
    rig.controller.stop()
    rig.finish(ScanState.STOPPED)
    paused, _ = rig.controller.start(["a", "c"])
    while "a" not in rig.shop.order:
        time.sleep(0.01)
    rig.controller.pause()
    assert rig.finish(ScanState.PAUSED).scan_id == paused

    rig.controller.resume([left])
    rig.wait(lambda p: p.scan_id == left and p.state is ScanState.RUNNING)
    assert states(rig) == {
        "a": ScanState.QUEUED,
        "b": ScanState.RUNNING,
        "c": ScanState.QUEUED,
    }
    rig.shop.release()
    assert saved(finished(rig)) == links(range(30))
    assert set(states(rig).values()) == {ScanState.COMPLETED}


def test_a_new_store_does_not_wait_for_one_that_needs_the_user(make_rig: MakeRig) -> None:
    shop = Mall(hook=lambda what: NotConfigured("No browser") if what == "resolve:a" else None)
    rig = make_rig(shop=shop)
    rig.controller.start(["a"])
    rig.finish(ScanState.PAUSED)
    _, end = rig.scan("b")
    assert end.state is ScanState.COMPLETED
    assert rig.finish(ScanState.PAUSED).issue is Issue.NOT_CONFIGURED  # "a" has its next try


# --------------------------------------------------------------------------- blocked sites


def test_a_blocked_site_is_left_alone_by_the_next_store_too(make_rig: MakeRig) -> None:
    asked: list[float] = []

    def hook(what: str) -> Exception | None:
        asked.append(time.monotonic())
        return Blocked("Amazon", retry_after=1.0) if len(asked) == 1 else None

    amazon = FakeAmazon(hook=hook)
    amazon.concurrency = 1
    rig = make_rig(amazon)
    ids = rig.controller.start(["a", "b"])
    rig.wait(lambda p: p.state is ScanState.WAITING and p.issue is Issue.BLOCKED)
    rig.wait(lambda p: p.scan_id == ids[1] and p.discovery_done)  # b reads its store meanwhile
    assert len(asked) == 1
    finished(rig)
    assert asked[1] - asked[0] >= 1.0
    assert rig.controller.progress(ids).matches == 20  # type: ignore[union-attr]


def test_other_stores_run_while_one_waits_for_a_blocked_site(make_rig: MakeRig) -> None:
    """Amazon knows b and c, but a needs the picture search, which is blocked."""
    lens = google(hook=lambda what: Blocked("Google", retry_after=3600))
    amazon = FakeAmazon()
    amazon._find = lambda n: [] if n < 10 else FakeAmazon._find(amazon, n)  # type: ignore[method-assign]
    rig = make_rig(amazon, more=[lens])
    ids = rig.controller.start(["a", "b", "c"])
    rig.wait(lambda p: p.scan_id == ids[2] and p.state is ScanState.COMPLETED)
    assert states(rig)["b"] is ScanState.COMPLETED
    waiting = rig.wait(lambda p: p.scan_id == ids[0] and p.state is ScanState.WAITING)
    assert waiting.resumes_at is not None
    assert len(lens.calls) == 1  # nobody asked Google again
    assert len(amazon.calls) == 30  # and what Amazon has said is not asked twice

    lens.hook = None
    rig.controller.resume()
    finished(rig)
    total = rig.controller.progress(ids)
    assert total is not None
    assert (total.matches, total.unsearched) == (30, 0)


def test_the_user_gets_time_to_answer_before_the_next_store_runs(
    make_rig: MakeRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sourcefinder.engine.scan._PATIENCE", 0.5)
    asked: list[float] = []

    def hook(what: str) -> Exception | None:
        asked.append(time.monotonic())
        return Blocked("Amazon", retry_after=3600)

    rig = make_rig(FakeAmazon(hook=hook))
    ids = rig.controller.start(["a", "b"])
    rig.wait(lambda p: p.scan_id == ids[1])
    assert time.monotonic() - asked[0] >= 0.5


def test_two_stores_waiting_for_the_same_site_do_not_chase_each_other(make_rig: MakeRig) -> None:
    lens = google(hook=lambda what: Blocked("Google", retry_after=1.5))
    rig = make_rig(FakeAmazon(known=0), more=[lens])
    ids = rig.controller.start(["a", "b"])
    rig.wait(lambda p: p.scan_id == ids[1] and p.state is ScanState.WAITING)
    before = len(rig.shop.calls)
    time.sleep(0.3)
    assert (len(lens.calls), len(rig.shop.calls)) == (1, before)
    lens.hook = None
    finished(rig)
    assert set(states(rig).values()) == {ScanState.COMPLETED}
    assert rig.controller.progress(ids).matches == 20  # type: ignore[union-attr]


def test_a_site_that_never_comes_back_does_not_keep_the_queue_forever(
    make_rig: MakeRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sourcefinder.engine.gate._LONGEST_BLOCK", 0.05)
    amazon = FakeAmazon(hook=lambda what: Blocked("Amazon", retry_after=0.05))
    amazon.concurrency = 1
    rig = make_rig(amazon)
    rig.controller.start(["a", "b"])
    finished(rig)
    assert len(amazon.calls) <= scan_module._MAX_FRUITLESS + 3
    ends = [s.progress for s in rig.controller.scans()]
    assert [(p.state, p.unsearched, p.issue) for p in ends] == [
        (ScanState.COMPLETED, 10, Issue.BLOCKED)
    ] * 2


def test_a_paused_store_does_not_step_aside(
    make_rig: MakeRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sourcefinder.engine.scan._PATIENCE", 0.5)
    rig = make_rig(FakeAmazon(hook=lambda what: Blocked("Amazon", retry_after=3600)))
    rig.controller.start(["a", "b"])
    rig.finish(ScanState.WAITING)
    rig.controller.pause()
    rig.finish(ScanState.PAUSED)
    time.sleep(0.8)
    assert states(rig) == {"a": ScanState.PAUSED, "b": ScanState.QUEUED}


def test_a_second_look_is_given_up_and_can_be_taken_later(
    make_rig: MakeRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every product has a result by then, so the queue ends without Google."""
    monkeypatch.setattr("sourcefinder.engine.gate._LONGEST_BLOCK", 0.05)
    lens = google(hook=lambda what: Blocked("Google", retry_after=0.05))
    rig = make_rig(FakeAmazon(known=0), more=[lens])
    first, _ = rig.controller.start(["a", "b"])
    report = finished(rig)
    assert len(lens.calls) <= 2 * (scan_module._MOST_REFUSALS + 1)
    ends = [s.progress for s in rig.controller.scans()]
    assert [(p.state, p.scanned, p.second_look) for p in ends] == [
        (ScanState.COMPLETED, 10, 10)
    ] * 2
    note = "10 uncertain products got no second look, because Google did not let the app in."
    assert {(p.message, p.issue) for p in ends} == {(note, None)}
    lens.hook = None
    assert rig.controller.retry_failed(first) == 10
    finished(rig, after=report)
    end = rig.controller.progress([first])
    assert end is not None and (end.matches, end.second_look) == (10, 0)


def test_the_first_search_of_all_stores_comes_before_second_looks(make_rig: MakeRig) -> None:
    amazon = FakeAmazon(known=0)
    order: list[str] = []
    amazon.hook = lambda what: order.append("amazon")
    rig = make_rig(amazon, more=[google(delay=0.05, hook=lambda what: order.append("google"))])
    rig.controller.start(["a", "b", "c"])
    finished(rig)
    assert order.count("amazon") == order.count("google") == 30  # nothing is asked twice
    # Google works beside the search. What it has not got to waits for the end of all of them.
    last = len(order) - order[::-1].index("amazon")
    assert set(order[last:]) == {"google"} and len(order[last:]) > 10


# --------------------------------------------------------------------------- the CSV file


def test_the_links_of_all_stores_end_up_in_one_file(make_rig: MakeRig, tmp_path: Path) -> None:
    rig = make_rig(csv_folder=tmp_path / "new" / "folder")
    rig.controller.start(["a", "b"])
    report = finished(rig)
    assert saved(report) == links(range(20))
    assert (report.links, report.error) == (20, "")
    assert [p.name for p in (tmp_path / "new" / "folder").iterdir()] == [
        Path(report.path or "").name
    ]
    assert Path(report.path or "").name.startswith("amazon-links-20")

    time.sleep(1.0)  # names go by the second
    rig.controller.start(["c"])
    second = finished(rig, after=report)
    assert second.path != report.path
    assert saved(second) == links(range(20, 30))


def test_the_file_grows_while_the_queue_runs(
    make_rig: MakeRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sourcefinder.engine.controller._SAVE_EVERY", 0.05)
    lens = google(hook=lambda what: Blocked("Google", retry_after=3600))
    rig = make_rig(FakeAmazon(known=7), more=[lens], csv_folder=tmp_path)
    rig.controller.start(["a"])
    rig.wait(lambda p: p.state is ScanState.WAITING)
    time.sleep(0.5)
    report = rig.controller.queue_report()
    assert report is not None and report.finished_at is None
    assert saved(report) == links(range(7))
    assert exported(rig) == 0  # links count as exported with the final file only
    lens.hook = None
    rig.controller.resume()
    assert saved(finished(rig)) == links(range(10))
    assert exported(rig) == 10


def exported(rig: Rig) -> int:
    count: int = rig.store._read.execute("SELECT COUNT(*) FROM exported_asins").fetchone()[0]
    return count


def test_after_a_restart_the_same_file_goes_on(tmp_path: Path) -> None:
    folder = tmp_path / "csv"
    rig = Rig(Store(tmp_path / "q.db"), Mall(), FakeAmazon(delay=0.3), csv_folder=folder)
    ids = rig.controller.start(["a", "b"])
    rig.wait(lambda p: p.scan_id == ids[1] and p.scanned > 0)
    rig.controller.shutdown()

    rig = Rig(Store(tmp_path / "q.db"), Mall(), FakeAmazon(), csv_folder=folder)
    try:
        assert rig.controller.queue_report() is None
        rig.controller.resume([ids[1]])
        report = finished(rig)
    finally:
        rig.controller.shutdown()
    assert report.scan_ids == tuple(ids)
    assert saved(report) == links(range(20))
    assert len(list(folder.iterdir())) == 1


def test_a_file_that_is_open_elsewhere_gets_a_neighbour(
    make_rig: MakeRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sourcefinder.engine import queue_file

    write = queue_file.write_links

    def locked(path: Path, *args: object, **options: object) -> list[str]:
        if not path.stem.endswith("-2"):
            raise PermissionError(13, "Permission denied")
        return write(path, *args, **options)  # type: ignore[arg-type]

    monkeypatch.setattr(queue_file, "write_links", locked)
    rig = make_rig(csv_folder=tmp_path)
    rig.controller.start(["a"])
    report = finished(rig)
    assert report.path is not None and report.path.endswith("-2.csv")
    assert report.error == "" and saved(report) == links(range(10))


@windows_only
def test_windows_locks_a_file_that_is_open(make_rig: MakeRig, tmp_path: Path) -> None:
    rig = make_rig(csv_folder=tmp_path)
    ids = rig.controller.start(["a"])
    first = finished(rig)
    assert first.path is not None
    with open(first.path, encoding="utf-8"):
        rig.controller.resume(ids)
        second = finished(rig, after=first)
    assert second.path is not None and second.path.endswith("-2.csv")
    assert saved(second) == saved(first) == links(range(10))


def test_a_folder_that_cannot_be_used_is_reported(make_rig: MakeRig, tmp_path: Path) -> None:
    (tmp_path / "file").write_text("in the way")
    rig = make_rig(csv_folder=tmp_path / "file" / "csv")
    rig.controller.start(["a"])
    report = finished(rig)
    assert report.path is None and "cannot be written to" in report.error
    assert states(rig) == {"a": ScanState.COMPLETED}


@pytest.mark.parametrize("off", ["setting", "no links", "demo"])
def test_when_no_file_is_written(make_rig: MakeRig, tmp_path: Path, off: str) -> None:
    config = AppConfig(queue=QueueConfig(save_csv=off != "setting"))
    amazon = FakeAmazon(known=0 if off == "no links" else 99)
    rig = make_rig(amazon, config=config, csv_folder=tmp_path / "csv")
    rig.controller.start(["a"], demo=off == "demo")
    report = finished(rig)
    assert (report.path, report.error) == (None, "")
    assert not (tmp_path / "csv").exists()


def test_settings_name_folder_and_header(make_rig: MakeRig, tmp_path: Path) -> None:
    config = AppConfig(queue=QueueConfig(folder=str(tmp_path / "mine")), export_header=True)
    rig = make_rig(config=config, csv_folder=tmp_path / "default")
    rig.controller.start(["a"])
    report = finished(rig)
    assert report.path is not None and Path(report.path).parent == tmp_path / "mine"
    assert Path(report.path).read_text("utf-8").splitlines()[0] == "amazon_url"


# --------------------------------------------------------------------------- sleep


def test_the_computer_stays_awake_only_while_something_runs(
    make_rig: MakeRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[bool] = []
    monkeypatch.setattr(awake, "_request", lambda flags: asked.append(bool(flags & 1)))
    rig = make_rig(FakeAmazon(delay=0.3))
    rig.controller.start(["a", "b"])
    rig.wait(lambda p: p.scanned > 0)
    assert asked == [True]
    rig.controller.pause()
    rig.finish(ScanState.PAUSED)
    assert asked == [True, False]
    rig.controller.resume()
    finished(rig)
    time.sleep(0.1)
    assert asked == [True, False, True, False]  # no gap between the two stores

    rig.controller.apply_config(AppConfig(queue=QueueConfig(keep_awake=False)))
    rig.controller.start(["c"])
    time.sleep(0.5)
    assert len(asked) == 4


@windows_only
def test_windows_takes_the_request_to_stay_awake() -> None:
    import ctypes

    def state_before(flags: int) -> int:
        """Set the thread's state and return the one it had."""
        previous: int = ctypes.WinDLL("kernel32").SetThreadExecutionState(ctypes.c_uint(flags))  # type: ignore[attr-defined]
        return previous & 0xFFFFFFFF

    keeper = awake.Awake()
    keeper.keep(True)
    assert state_before(0x80000001) == 0x80000001
    keeper.keep(False)
    assert state_before(0x80000000) == 0x80000000

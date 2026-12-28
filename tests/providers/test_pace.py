"""How fast a site is asked."""

import json
import time

from sourcefinder.providers.pace import SLOWEST, Pace, PaceFile


def test_faster_while_the_site_answers():
    pace = Pace(1.0, 2.5)
    assert pace.seconds == 2.5
    for _ in range(100):
        pace.went_well()
    assert pace.seconds == 1.0


def test_a_block_slows_down_and_that_lasts():
    pace = Pace(1.0, 1.0)
    pace.refused()
    assert (pace.limit, pace.seconds) == (1.5, 3.0)
    for _ in range(100):
        pace.went_well()
    assert pace.seconds == 3.0  # not faster right after an objection
    for _ in range(100):
        pace.went_well()
    assert 1.2 < pace.seconds < 1.5
    for _ in range(20):
        pace.refused()
    assert pace.seconds < 5.0  # still the same block: nothing has come through in between
    for _ in range(20):
        pace.went_well()
        pace.refused()
    assert pace.seconds == SLOWEST


def test_a_pause_that_the_user_has_raised_is_kept():
    pace = Pace(20.0, 2.5)
    pace.went_well()
    assert pace.seconds == 20.0
    slow = Pace(100.0, 2.5)
    slow.refused()
    assert slow.seconds == slow.limit == 100.0


def test_the_next_start_remembers_a_block(tmp_path):
    path = tmp_path / "pace.json"
    blocked, fine = Pace(1.0, 1.0), Pace(1.0, 1.0)
    PaceFile(path).save({"eBay": fine})
    assert not path.exists()
    blocked.refused()
    PaceFile(path).save({"Amazon": blocked, "eBay": fine})
    after = Pace(1.0, 1.0)
    PaceFile(path).restore("Amazon", after)
    assert (after.limit, after.seconds) == (1.5, 1.5)
    path.write_text(json.dumps({"eBay": [60.0, time.time()]}))  # from version 0.5
    PaceFile(path).restore("eBay", after := Pace(3.0, 5.0))
    assert after.seconds == SLOWEST

    path.write_text(json.dumps({"Amazon": [30, time.time() - 30 * 86400], "eBay": "x"}))
    for site in ("Amazon", "eBay", "Google"):
        PaceFile(path).restore(site, new := Pace(1.0, 1.0))
        assert new.seconds == 1.0


def test_a_first_sign_of_trouble_slows_down_for_a_while():
    pace = Pace(3.0, 3.0)
    pace.strained()
    assert pace.seconds == 4.5
    for _ in range(20):
        pace.went_well()
    assert pace.seconds == 4.5
    for _ in range(100):
        pace.went_well()
    assert pace.seconds < 3.2
    for _ in range(3):
        pace.strained()
    assert 9.0 < pace.seconds < 12.0  # far from a standstill

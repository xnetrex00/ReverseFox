"""Pytest plugin: run the browser tests with the browser named in SOURCEFINDER_TEST_BROWSER.

    SOURCEFINDER_TEST_BROWSER=brave PYTHONPATH=packaging pytest -p test_with_browser tests/providers

Only for Windows, where the tests use the browser that the app would choose.
"""

import os

from sourcefinder.providers import browser

name = os.environ["SOURCEFINDER_TEST_BROWSER"]
if name not in browser.installed():
    raise RuntimeError(f"{name} is not installed, only {list(browser.installed())}")
browser.AUTOMATIC = (name,)


def pytest_report_header() -> str:
    return f"browser: {browser.installed()[name]}"

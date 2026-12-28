"""Starts each browser that Settings offers the way a scan does, with a visible window.

Reads a page from this computer. The real sites are not contacted.
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from sourcefinder.config import AppConfig, BrowserConfig
from sourcefinder.providers import browser


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(f"<h1>Grüße von {self.path}</h1>".encode())

    def log_message(self, *_: object) -> None: ...


async def check(program: str, base: str) -> str:
    pages = browser.acquire(AppConfig(browser=BrowserConfig(program=program)))
    try:
        version = await pages.version()
        loaded = await asyncio.gather(
            *(pages.load("Amazon", f"{base}/{program}/{n}", "h1") for n in range(3))
        )
        for n, page in enumerate(loaded):
            if page.status != 200 or f"Grüße von /{program}/{n}" not in page.html:
                raise RuntimeError(f"{program} read something else: {page}")
        return version
    finally:
        await browser.release(pages)


def main() -> int:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    print("Found:", ", ".join(browser.installed()))
    failed = False
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        os.environ["SOURCEFINDER_DATA_DIR"] = folder
        for program in browser.PROGRAMS:
            try:
                version = asyncio.run(asyncio.wait_for(check(program, base), 120))
            except Exception as exc:
                failed = True
                print(f"{program}: FAILED, {type(exc).__name__}: {exc}")
            else:
                profile = Path(folder) / browser.PROGRAMS[program].profile
                print(f"{program}: {version}, profile {'there' if profile.exists() else 'MISSING'}")
                failed |= not profile.exists()
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())

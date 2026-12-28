# Test report

State: 28 December 2026, version 0.6.1. The automated tests were run on this code. The demo store table and the load
figures come from the code of 0.6.0, which searches and decides the same, the figures under "Whole app" partly from
earlier versions. Where a figure is missing, it was not measured.

**All tests use invented products and invented pages. They show that the app works as designed. They say nothing about
how many products of a real store it finds, how many of its links are right, or how fast a real scan is.**

## Automated tests

Linux, Python 3.12.13, 4 CPU cores (Xeon, 2.1 GHz), no graphics card.

| Suite | Covers | Result |
|---|---|---|
| `tests/core` | ASIN, address and EAN rules, settings, export files, database, scan engine, queue of stores, repeated scans, start of the app | 242 passed, 2 skipped (run on Windows only) |
| `tests/integration` | Whole scans: demo store to CSV, and a real Chromium on local pages imitating eBay, Google Lens and Amazon | 15 passed |
| `tests/providers` | Page readers, browser control, CSV import, demo store, self-test | 119 passed |
| `tests/matching` | Text, attributes, codes, pictures, decision rules | 764 passed, 1 skipped (needs the picture model file) |
| `tests/ui` | Window, results table, review, settings, queue, notices | 165 passed |

`ruff check` reports nothing. `mypy --strict` reports nothing for the database, engine and export, and 12 messages in the
picture, text recognition and window code, mostly about missing or changed type stubs of libraries.

`tests/providers` leaves one warning from Playwright on Linux ("Event loop is closed") after the browser has been
closed. It has no effect on the results and its cause was not investigated.

### Failure cases that are covered

- Lost connection, rate limits, requests that hang, answers that cannot be read, a crashing matcher.
- A CAPTCHA or block: no further page of that site is loaded, products that need another site go on, the skipped ones are
  searched later in the same scan.
- Pause, resume and stop at any point, closing the app during a scan, a user limit on searches.
- A damaged database, one from a newer version, a second instance of the app, a full disk during export.

## Update from an older version

Databases written by 0.1.0 and 0.4.0, each with a finished and a stopped demo scan, were opened with 0.5.0 on Linux. All
results were still there, and the stopped scan went on to its end without a wrong link.

On Windows, 0.5.1 was stopped by force after 44 of 240 products of a demo scan and 0.6.0 installed over it. The scan went
on and ended with 240 results, none missing and none twice, and with every link from before. A settings file of 0.5.1
kept what had been changed in it (confidence, browser, pause on eBay), everything else took the new defaults.

## Demo store: does a wrong link get out?

The invented store contains traps: other colors, sizes, capacities, pack counts, successors and accessories.

| Scan | Exact | Review | Wrong links exported |
|---|---|---|---|
| Text First, 1,000 products | 704 | 46 | 0 |
| Image Search, 200 products | 119 | 31 | 0 |

Each scan was run once on an empty database.

The rules were written with cases like these in mind, so this is a check against mistakes in the code. **It is not a
measurement of precision.** The target of more than 98 % precision is neither confirmed nor refuted.

## Load

`pytest -m load -s tests/load`: invented listings, no web pages, and a matcher that knows the answers. This measures
the queue, the database and the result queries.

| | 1,000 products | 10,000 products | 100,000 products |
|---|---|---|---|
| Time | 7.8 s | 65.8 s | 449.6 s |
| Products per second | 128 | 152 | 222 |
| The same store again, nothing changed | 0.2 s | 1.6 s | 18.3 s |
| Unique links | 700 | 7,000 | 70,000 |
| Database after the first scan | 7 MB | 31 MB | 242 MB |
| Database after the second scan | 4 MB | 35 MB | 360 MB |
| Peak memory | 55 MB | 88 MB | 141 MB |
| Longest gap between two progress updates | 0.51 s | 0.48 s | 1.74 s |

The small database shrinks because SQLite's write-ahead log is part of the figure and is emptied in between.

Queries with 100,000 products in the database:

| Query | Time |
|---|---|
| One page of results while the scan runs, slowest | 238 ms |
| Page from the middle of the table | 33 ms |
| Last page of the links | 59 ms |
| Text search | 86 ms |
| Sorting by confidence | 66 ms |
| Counters | 32 ms |
| CSV export of 70,000 links | 321 ms |

The figures are from Linux and the code for version 0.6.0. The run with 100,000 products took longer than with 0.5.0,
which did 401 per second. The new order of the search adds a second round for products without an exact match; how
much of the difference that explains was not measured. Next to the pauses between two pages it does not count.

Several stores in one database (six stores with 11,000 products, each scanned three times, and one with 100,000; 298,000
results in all): counting everything for the six stores takes 49 ms, a start of the app until its list of stores is
there about 0.1 s without the window. If all stored search results have expired, deleting them takes about 2 s at one
start. Finding a product among 300,000 stored ones takes 2 ms (median, invented titles).

**A real scan is far slower**, because the app waits between two pages on purpose. The shortest pause on Amazon allows
at most 2,400 products an hour if each one needs one page and 800 if each needs three. Image Search allows 360. These
figures are calculated from the default settings, not measured.

With the shorter pauses of version 0.3 (1 s, 1 s, 5 s), which have been raised since: old and new order of the search, on
invented sites that answer after 0.8 to 2 s, first 170 s of a store with 1,000 products: version 0.1 searched 19 products, this version 78, 13 of them in the last 20 s. Half of the invented products
were found by title, a quarter by EAN and a quarter by picture. Real sites answer differently and may block.

## Whole app

- Window with the real engine, drawn off screen on Linux: a demo scan of 600 products ran to the end with 387 links, the
  window was blocked for at most 147 ms at a time, and the app closed with exit code 0.
- Killed in the middle of a scan (SIGKILL at 370 of 600 products): the next start showed the scan as interrupted. After
  resuming, all 600 products were there, each once, with no wrong link.
- 20 kinds of trouble with invented sites and a real browser on Linux, 60 to 400 products each: error pages, broken
  connections, pages that hang or stay empty, CAPTCHAs, a closed door that opens on reload, after some rests or never, no
  internet, a browser, tab or helper process that is killed or frozen. Every scan ended by itself, no link was wrong,
  and all matches were found, with two expected exceptions: a product whose page never answers counts as failed, and
  if eBay and Google never open again, products that need them stay "Not Found" (141 of 180 matches).
- Half an hour of scanning one store after another on invented sites with a real browser, with error pages, CAPTCHAs and
  a closed window in between: 111 stores, 4,411 pages, none stuck, no wrong link. Memory of the app grew from 90 to
  231 MB. One cause, a database connection left open per thread and store, is fixed since; another half hour was not run.
- A scan that version 0.5.1 had begun and that was blocked by eBay: the new version resumed it and finished it with all
  matches (400 invented products).
- Windows (GitHub runner, no graphics card): the build workflow runs the tests, builds the app and the installer,
  installs it without administrator rights, starts it, opens the window and runs a demo scan in both search modes. The
  window opened after 3.4 s, the demo scans had no wrong link, and the installed app could start Microsoft Edge.

- Windows, installed 0.6.1: a scan of 12,603 invented products that 0.3.0 had been stopped in went on for 10 minutes. The
  window answered at every look, private memory grew from 0.9 to 1.1 GB, no product was there twice. The whole window
  with a real browser on invented stores ran for 10 minutes each with Edge and with Brave. No crash. Version 0.6.0 did
  not crash in these checks either, so they do not explain the one on the PC with a graphics card.
- Windows with larger text (125 % and 150 % on a screen of 1920 x 1080): in the review list both pictures and both
  buttons can be seen without scrolling.

## Not tested

1. **Real pages of eBay, Google and Amazon.** The page readers were written without access to them and may need
   corrections. The self-test in the app checks this on a normal PC and saves the pages it could not read.
2. **Hit rate, precision and speed on a real store**, and which search mode is better.
3. **How soon a site shows a CAPTCHA or blocks access** at the default pace. In one real scan with an earlier version,
   eBay refused access after 25 to 60 pages and Google asked its question after about 70, while Amazon answered more than
   8,000 searches.
4. **Graphics cards** (CUDA, DirectML). The app uses one only if it is chosen in Settings. On one PC, version 0.6.0, which
   used the card by itself, ended without an error shortly after a scan had been resumed. The cause is not proven.
5. **Import into EZFOX.** The CSV has one link per line and no header. If the import expects something else, the links
   can be pasted.
6. **Scans that run for days** on a real connection.
7. **The unattended queue on Windows**: keeping the computer awake, and saving while the CSV is open in another program.
   The rest of the queue is covered by tests on Linux.

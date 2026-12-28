# Test report

State: 28 December 2026, version 0.5.1. The automated tests were run on this code. The demo store table and the load
figures come from the code of 0.5.0, which finds and stores the same, the figures under "Whole app" from earlier versions.
Where a figure is missing, it was not measured.

**All tests use invented products and invented pages. They show that the app works as designed. They say nothing about
how many products of a real store it finds, how many of its links are right, or how fast a real scan is.**

## Automated tests

Linux, Python 3.12.13, 4 CPU cores (Xeon, 2.1 GHz), no graphics card.

| Suite | Covers | Result |
|---|---|---|
| `tests/core` | ASIN, address and EAN rules, settings, export files, database, scan engine, queue of stores, repeated scans, start of the app | 221 passed, 2 skipped (run on Windows only) |
| `tests/integration` | Whole scans: demo store to CSV, and a real Chromium on local pages imitating eBay, Google Lens and Amazon | 12 passed |
| `tests/providers` | Page readers, browser control, CSV import, demo store, self-test | 104 passed |
| `tests/matching` | Text, attributes, codes, pictures, decision rules | 441 passed, 1 skipped (needs the picture model file) |
| `tests/ui` | Window, results table, review, settings, queue, notices | 112 passed |

`ruff check` reports nothing. `mypy --strict` reports nothing for the database, engine and export, and 13 messages in the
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

## Demo store: does a wrong link get out?

The invented store contains traps: other colors, sizes, capacities, pack counts, successors and accessories.

| Scan | Exact | Review | Wrong links exported |
|---|---|---|---|
| Text First, 1,000 products | 727 | 24 | 0 |
| Image Search, 200 products | 120 | 30 | 0 |

Each scan was run twice on an empty database, with the same counts.

The rules were written with cases like these in mind, so this is a check against mistakes in the code. **It is not a
measurement of precision.** The target of more than 98 % precision is neither confirmed nor refuted.

## Load

`pytest -m load -s tests/load`: invented listings, no web pages, and a matcher that knows the answers. This measures
the queue, the database and the result queries.

| | 1,000 products | 10,000 products | 100,000 products |
|---|---|---|---|
| Time | 4.1 s | 48.5 s | 249.2 s |
| Products per second | 244 | 206 | 401 |
| The same store again, nothing changed | 0.2 s | 1.7 s | 18.4 s |
| Unique links | 700 | 7,000 | 70,000 |
| Database after the first scan | 8 MB | 30 MB | 244 MB |
| Database after the second scan | 4 MB | 36 MB | 364 MB |
| Peak memory | 55 MB | 90 MB | 152 MB |
| Longest gap between two progress updates | 0.26 s | 0.28 s | 1.02 s |

The small database shrinks because SQLite's write-ahead log is part of the figure and is emptied in between.

Queries with 100,000 products in the database:

| Query | Time |
|---|---|
| One page of results while the scan runs, slowest | 177 ms |
| Page from the middle of the table | 33 ms |
| Last page of the links | 50 ms |
| Text search | 83 ms |
| Sorting by confidence | 67 ms |
| Counters | 33 ms |
| CSV export of 70,000 links | 330 ms |

The figures are from Linux and the code after version 0.5.0. A product takes longer than before 0.5.0, because the app
keeps and searches whole result pages. That does not grow with the store: from 30,000 products on, the run stayed at
550 to 620 products per second. The first 20,000 are the slowest, because words that are in more than 1,000 titles
are no longer looked up.

Several stores in one database (six stores with 11,000 products, each scanned three times, and one with 100,000; 298,000
results in all): counting everything for the six stores takes 49 ms, a start of the app until its list of stores is
there about 0.1 s without the window. If all stored search results have expired, deleting them takes about 2 s at one
start. Finding a product among 300,000 stored ones takes 2 ms (median, invented titles).

**A real scan is far slower**, because the app waits between two pages on purpose. The shortest pauses allow at most
600 to 1,200 products an hour with Text First and 360 with Image Search. These figures are calculated from the
default settings, not measured.

With the shorter pauses of version 0.3 (1 s, 1 s, 5 s), which have been raised since: old and new order of the search, on
invented sites that answer after 0.8 to 2 s, first 170 s of a store with 1,000 products: version 0.1 searched 19 products, this version 78, 13 of them in the last 20 s. Half of the invented products
were found by title, a quarter by EAN and a quarter by picture. Real sites answer differently and may block.

## Whole app

- Window with the real engine, drawn off screen on Linux: a demo scan of 600 products ran to the end with 387 links, the
  window was blocked for at most 147 ms at a time, and the app closed with exit code 0.
- Killed in the middle of a scan (SIGKILL at 370 of 600 products): the next start showed the scan as interrupted. After
  resuming, all 600 products were there, each once, with no wrong link.
- Windows (GitHub runner, no graphics card): the build workflow runs the tests, builds the app and the installer,
  installs it without administrator rights, starts it, opens the window and runs a demo scan in both search modes. The
  window opened after 3.4 s, the demo scans had no wrong link, and the installed app could start Microsoft Edge.

## Not tested

1. **Real pages of eBay, Google and Amazon.** The page readers were written without access to them and may need
   corrections. The self-test in the app checks this on a normal PC and saves the pages it could not read.
2. **Hit rate, precision and speed on a real store**, and which search mode is better.
3. **How soon a site shows a CAPTCHA or blocks access** at the default pace.
4. **Graphics cards** (CUDA, DirectML). Without one the CPU analyzes the pictures.
5. **Import into EZFOX.** The CSV has one link per line and no header. If the import expects something else, the links
   can be pasted.
6. **Scans that run for days** on a real connection.
7. **The unattended queue on Windows**: keeping the computer awake, and saving while the CSV is open in another program.
   The rest of the queue is covered by tests on Linux.

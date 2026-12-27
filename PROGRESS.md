# Progress

State: 27 December 2026.

## Done

- **Shared types and interfaces** for all parts, settings with safe defaults.
- **Database** (SQLite, WAL): stores, partitions, listings, candidates, results, decisions, exported ASINs, usage.
  Every page and every result is saved in one transaction. A scan that was cut off is offered for resuming.
- **Scan engine**: several stores in a queue, pause, resume, stop, retry, resuming after a crash, batching, retry with
  growing waits, own limit on searches, and an estimate from the measured pace. If one site is blocked, everything
  that does not need it goes on, and the skipped products are searched later in the same scan.
- **Unattended queue**: a store that waits for a blocked site lets the next one run, failed stores get a second try, the
  computer stays awake, and the links are saved to a CSV file by themselves.
- **Scanning a store again** searches only new and changed products, and the export leaves out links that were exported
  before. Both can be switched off for a scan or an export.
- **Search modes**, chosen per scan: *Text First* and *Image Search*.
- **Sources**: eBay store pages, item pages, Amazon search and Google Lens in a browser the app controls; CSV import;
  an invented demo store.
- **Matching** with strict rejection rules, picture comparison and an explanation for every decision.
- **Links**: ASINs only from valid Amazon.de addresses, canonical form, each once. CSV, TXT, ASIN list, clipboard.
- **Window**: dark theme, live figures, virtual results table, review panel, settings.
- **Tests**: see [TEST_REPORT.md](TEST_REPORT.md).

## Open

1. **First scan of a real store.** The page readers were written without access to the real sites. The self-test
   (`src/sourcefinder/providers/selftest.py`) shows on a normal PC whether they fit and when a site blocks.
2. **Precision on real data.** The target of more than 98 % is unproven. The procedure is in
   [docs/matching.md](docs/matching.md).
3. **Windows**: the build workflow builds, installs and starts the app there and runs a demo scan. It has not been used
   on a normal PC yet.
4. **Graphics card**: picture analysis on CUDA or DirectML has not run yet. Without it the CPU does the work.
5. **EZFOX**: the import of the CSV file has not been checked. Pasting one link per line is the fallback.

## Decisions

| Decision | Reason |
|---|---|
| Public pages in a local browser instead of APIs | The app has to be free, automatic and without accounts. The eBay API needs approval; Keepa and the image search APIs cost money or end after some hundred searches a month |
| No way around CAPTCHAs and blocks | The app waits instead, longer each time, and carries on later |
| The database is the work queue | Nothing is lost on a crash, and memory use stays small in large stores |
| One gate per site | A block or outage is noticed once and holds back only the work that needs the site |
| Every search answer is stored as it was given | A product is judged by its own searches only, so the same store always gives the same result |
| Title and picture before the product page | Most of the time goes into opening pages, and many products do not need theirs |
| The pace adapts to each site | Nobody knows what a site tolerates; it gets faster while the site answers and slower after a block |
| Not searched is not the same as not found | A product is searched again instead of being counted as missing |
| Exact match only by named rules, never by confidence alone | A wrong link is worse than a missing one |
| ONNX Runtime instead of PyTorch | The same picture model in 25 MB instead of several GB |
| CSV with plain line feeds, no header, no byte order mark | The simplest form that every importer reads |
| Approvals end when the listing changes, rejections stay | Sellers reuse listings for other products |

## Continue here

Read this file, then `README.md` for the layout. Run `pytest -n 4` before and after a change. Raise
`ProductMatcher.version` when a matching rule changes, and add a migration to `db/schema.py` when a table changes.

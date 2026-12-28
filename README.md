# SourceFinder

SourceFinder reads the listings of an eBay.de store, finds the same products on Amazon.de and exports their links
as a CSV file, one `https://www.amazon.de/dp/ASIN` per line. It is a desktop app for Windows, costs nothing to run
and needs no account or key.

## Use

1. Start **SourceFinder**. Microsoft Edge, which is part of Windows, or Google Chrome has to be
   installed. Settings offers a choice between Edge, Chrome and Brave, as far as they are installed.
2. Paste the store's address or the seller's name.
3. Choose how to search:
   - **Text First**: title and picture, then the code (EAN) from the product page if that is not enough, then a reverse
     image search if both led nowhere. More exact.
   - **Image Search**: only a reverse image search with the address of the eBay picture. Fewer pages per product.
4. Press **Start Scan**. The app opens a browser window of its own and works through the store by itself.
5. Press **Export CSV**, or **Copy All Amazon Links** to paste them elsewhere.

**Try it without the internet:** *Run Demo Scan* works through an invented store. Its products and links do not
exist, and they are never part of the export over all stores.

### What the results mean

| Status | Meaning | Exported |
|---|---|---|
| Exact Match | Same product, by one of the strict rules in [docs/matching.md](docs/matching.md) | yes |
| Review Required | Probably the same, but something is open. Approve or reject it in the side panel, or all of them with *Approve All* and *Reject All* above the list | after approval |
| Not Found | Nothing on Amazon.de fits, or what came closest contradicts the listing | no |
| Error | The product could not be processed. *Search Again* tries again | no |
| Not Searched | A site was not available. The app returns to it by itself, or *Search Again* does | no |

A missing product is better than a wrong link: a contradiction in EAN, model, size, colour, capacity or pack quantity
always prevents an exact match.

### Several stores, for example overnight

Enter several stores, one per line, and press **Start Scan** once. They run one after another in one queue, and more
can be added while it runs. **Stores** shows how each store is doing and takes out stores that have not started.

- **Saved by itself.** All links of the queue go into one CSV file in `Documents\SourceFinder`. It is brought up to
  date every five minutes and after each store. Products that need a review are not in it: approve them and use
  *Export CSV*.
- **Awake.** Windows does not go to sleep by itself during a scan. Closing the lid or running on battery can still do
  that.
- **Trouble.** A store that does not exist is skipped. One that fails for another reason gets a second try at the end.
  If a store only waits for a blocked search site, the next one runs meanwhile. If eBay itself blocks, all of them wait.
- **The end.** A Windows notification and a message in the window say how many stores are done and where the file is.

After a restart of the computer, *Resume Scan* continues the queue and its file. Folder, saving and staying awake are in
Settings under *Unattended scans*.

### Scanning a store again

Enter the store again, or choose *Check This Store for New Products* in the menu at the top right. The app reads the
store's product list again, but searches only what is new or has changed.

- **Changed** means that the title, the picture, the variation or another detail of the product is different. The price
  does not count. eBay's product list does not show the EAN, so a product where only the EAN changed is not noticed.
- **Not Found** is searched again after 30 days (Settings). *Error* and *Not Searched* are searched again every time.
- **Your decisions stay.** An approval is kept until the product changes, a rejection always.
- **Other settings.** With stricter or looser matching settings the products are judged again, mostly without opening
  pages. After a change of the search mode, only products without an exact match are searched again.
- **Everything from the start.** *Search All Products of This Store Again* in the same menu ignores earlier results.

If several products or stores need the same search, for example for the same EAN, it runs once and its answer is used for
30 days.

### Export

**Export CSV** saves only links that were not exported before. *Export All Links as CSV* in the menu next to the button
saves all of them, and Settings can make that the default. TXT (one link per line) and a plain ASIN list are in the
same menu.

CSV has one column and no header; the header `amazon_url` can be turned on in Settings. Files are UTF-8. Each product
appears once, even if several listings or stores lead to it. Export one store or all of them.

Whether another tool accepts the CSV file directly depends on that tool. The import of EZFOX has not been checked. The
copied list has one link per line and can be pasted by hand.

## What to expect

- **Speed.** The app waits between two pages of the same site. The pause gets shorter while a site answers, down to 1.5 s
  on Amazon, 3 s on eBay and 10 s on Google (Settings), and longer after a block. That sets the pace, not the computer:
  at best 2,400 products per hour if each one needs a single Amazon page, 800 if each needs three, and 360 with Image
  Search. Products that were already on a result page loaded for another one come on top, because they need no page.
  These are calculated limits. The speed of a real scan with this version has not been measured yet and will be lower.
- **First search and second look.** Every product is searched on Amazon first and has its result then. Beside that,
  products without an exact match get a second look with the eBay product page and Google Lens, as far as these sites let
  the app in. If they stay closed, the scan ends without it and says how many products that concerns. *Search Again* makes
  up for it later.
- **A site asks a question.** The app does not solve CAPTCHAs. It shows the browser window and a notification, and goes
  on with everything that does not need the site. Once you have answered the question, the scan continues by itself.
- **Interruptions are fine.** Every finished product is saved at once. Pause, stop, close the app or lose power, and
  continue on another day: the app then opens with the list of your stores and their progress, and *Resume Scan* next to
  a store goes on where it stopped. Entering the store's link again does the same. If another store is paused, the
  chosen one runs first and the paused one goes on after it.
- **Blocks.** eBay, Google and Amazon may answer automated visits with a CAPTCHA or refuse access for a while.
  SourceFinder never tries to get around that. It leaves the site alone for 5 to 10 minutes, then longer each time, up to
  an hour, goes on with everything that does not need the site, and searches the rest later.
- **Pages that hang or fail.** eBay and Amazon pages that hang, stay empty or show an error are loaded again, as with F5.
  If that does not help, the other products go on and this one gets another try later. Only several in a row count as a
  block. If eBay does not let the app in at all, the page is loaded again once, and then eBay rests. A CAPTCHA is
  never reloaded.
- **Something is slow or stops.** *Save Log File* in the menu writes one ZIP file and opens its folder. It says when which
  site had trouble and how far each scan got, and lists the scanned products with what was found for them. If a site
  kept the app out, the page it showed is in there, too. The app sends this file nowhere.
- **Large stores.** eBay shows at most 10,000 results per search. The app divides larger stores by price. If part of a
  store stays out of reach, the app says so instead of calling the scan complete.

## Terms of the websites

The app opens public pages in a normal browser, slowly and without signing in. The terms of eBay, Google and Amazon
restrict or forbid automated access, and they may block your connection for a time. Whether to use the app under these
conditions is your decision. Details are in [docs/providers.md](docs/providers.md).

## Data on your computer

Everything stays on your computer: the CSV files in `Documents\SourceFinder`, and the database, settings, logs and the
app's own browser profile in `%LOCALAPPDATA%\SourceFinder`.
Pictures are compared in memory and never saved. Uninstalling the app keeps both folders, so that an update or a new
installation still has your scans. Delete them to remove everything.

## Development

Python 3.12 and [uv](https://docs.astral.sh/uv/).

```
uv venv --python 3.12
uv pip install -e ".[dev,onnx]"
python -m sourcefinder            # start the app
pytest -n 4                       # all tests except load tests
pytest -m load -s tests/load      # 1,000, 10,000 and 100,000 listings, about 4 minutes
ruff check . && ruff format --check .
```

| Path | Content |
|---|---|
| `src/sourcefinder/models.py`, `interfaces.py` | Types and interfaces that all parts share |
| `src/sourcefinder/providers/` | Sources: eBay store pages, Amazon search, Google Lens, CSV import, demo store ([docs/providers.md](docs/providers.md)) |
| `src/sourcefinder/matching/` | Decides whether two offers are the same product ([docs/matching.md](docs/matching.md)) |
| `src/sourcefinder/engine/` | Scan queue, retry, pauses after a block, batching, progress |
| `src/sourcefinder/db/`, `export/` | SQLite storage, CSV and TXT export |
| `src/sourcefinder/ui/` | The window (PySide6) |
| `packaging/` | Windows build: `packaging/build.ps1` creates `SourceFinder.exe` and the installer |

`SOURCEFINDER_DATA_DIR` moves the data folder, `SOURCEFINDER_DEMO_DELAY` (seconds per request) slows the demo down.

State of the work: [PROGRESS.md](PROGRESS.md). What has been tested, and what has not: [TEST_REPORT.md](TEST_REPORT.md).

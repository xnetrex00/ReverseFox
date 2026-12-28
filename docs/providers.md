# Data sources

SourceFinder reads public pages in a browser window on the user's own computer. It needs no
account, no key and no paid service.

| Step | Site | What is opened | Code |
|---|---|---|---|
| Products of a shop | eBay.de | Search limited to one seller, 240 products per page | `providers/ebay.py`, `ebay_pages.py` |
| EAN, brand, part number | eBay.de | The product's page. Can be turned off | `providers/ebay_pages.py` |
| Search by code and keywords | Amazon.de | The normal search page | `providers/amazon.py` |
| Search by picture | Google Lens | `lens.google.com/uploadbyurl` with the address of the eBay picture | `providers/lens.py` |
| Results of the picture search | Amazon.de | The product's page, for at most two results whose links hide the product | `providers/lens.py`, `amazon.py` |

A CSV file with listings can replace the first step (`providers/csv_import.py`). The demo shop
(`providers/demo.py`) is invented and uses no network.

## Search modes

- **Text First**: every listing is searched on Amazon.de first, with title and picture from the shop's list. If the
  hits differ in size, number or version, up to three of their product pages are opened. If nothing was found, one more
  search with fewer words follows. That result counts, and the scan is complete when every listing has one.
  Listings without an exact match then get a **second look** beside this first search: the eBay product page with its EAN,
  and Google Lens if nothing was found. eBay and Google let the app in for a few dozen pages at a time, so the
  most promising listings come first, and a scan ends without the rest if a site stays closed.
- **Image Search**: only Google Lens. eBay product pages and Amazon searches are skipped.

Every hit is compared with the eBay listing before its link counts as exact, in both modes.

### Links in Google Lens

Since the summer of 2026, Google often replaces the address behind a result with one of its own
(`google.com/goto?url=...`), which does not say where it leads. The result still names its shop. The app opens the first two
that name Amazon.de, in the browser and at Amazon's pace, and reads the product page. It does not try to decode Google's
addresses. If the page names Amazon.de products in the clear, no further page is opened.

If a Lens page shows neither results nor a message that there are none, the product counts as failed and can be tried
again, not as "Not Found".

## Rules the browser follows

`providers/browser.py` controls the installed Microsoft Edge, or Google Chrome if there is no Edge.
Settings can name one of Edge, Chrome and Brave instead. If it is missing, the scan pauses and says so.

- It never signs in and uses a profile of its own, not the user's.
- Pages of a site start one after another in two or three tabs. The pause between two starts adapts to the site
  (`providers/pace.py`): it begins at 5 s on eBay, 3 s on Amazon and 12 s on Google, and gets shorter while the site
  answers, down to 3 s, 1.5 s and 10 s (Settings). After a block it is longer, up to 30 s, stays so for 100 pages, and
  the pause that led to the block is remembered for three days. A first sign of trouble (an error page, a page that does
  not load, a check that passes by itself) makes it half as long again for 20 pages.
- **A page that hangs, stays empty or shows an error** (HTTP 500 and above, or a page that says so): eBay and Amazon
  pages are loaded again after 2 s and after 6 s more, as with F5. A page counts as hanging after 20 s. If that does
  not help, the other products go on, and this one gets another round at the end. After three failed pages in a row the
  whole site rests for 5 minutes, then 10 and so on.
- **A closed door** (HTTP 403 without a word, or a check without a question): the page gets 8 s to open by itself and is
  then loaded again once, after 5 s. If the door stays closed, or if it was closed for three pages in a row, the site
  rests for 10 minutes, then 20 and so on, up to an hour. The app says that a reload in the browser window may help.
- **A question, such as a CAPTCHA**: it stops asking that site and does not reload the page. The window comes to the
  front, the app says what happened, and the engine tries one page after 5 minutes, then after 10, 20 and so on, up to an
  hour.
- **A refusal** (HTTP 429, or a page that says so): one minute of rest, or as long as the site says. At the second one
  in a row 10 minutes, then 20 and so on, up to an hour.
- While a site rests, all work that does not need it goes on.
- When the user has answered the question or reloaded the page in the window, the scan goes on by itself. To notice
  that, the app looks only at the page that is open and sends nothing to the site.
- It does not get around blocks: no solving of CAPTCHAs, no proxies, no hiding that it is automated.
- Google's question about cookies is answered with "Alle ablehnen".

## Terms of the sites

Looked up on 2026-12-27, from summaries of the pages. This is not legal advice.

- **eBay**: the user agreement forbids automated access without permission. eBay.de also forbids offering
  products that are then bought from another retailer or marketplace and shipped directly to the customer.
- **Google**: the terms forbid automated access against the instructions in robots.txt. There is no free official
  interface for Google Lens. `uploadbyurl` is not documented and can disappear.
- **Amazon**: the terms could not be opened.

A site can therefore block access at any time or change its pages. Whoever uses the app decides whether to use it
under these terms.

## Limits

- **Speed.** Amazon sets the pace of the first search. At the shortest pause of 1.5 s, a listing that needs one page
  allows 2,400 products per hour, and one that needs three pages 800. Image Search allows 360. These are calculated
  ceilings, not measurements; loading times, blocks and the share of listings that need more pages lower them.
- **eBay and Google close early.** In one real scan with an earlier version, eBay refused access after 25 to 60 pages,
  even at one page per minute, and Google asked its question after about 70. Amazon answered more than 8,000 searches
  of the same scan without a block. That is why only Amazon is needed for a result.
- **Large shops.** eBay shows at most 10,000 results per search. Larger shops are read in price slices. A slice
  that is still too large, or for which eBay reports more products than it shows, is marked as incomplete.
- **Auctions** are left out, only "Sofort-Kaufen" is read.
- **Variations.** A listing with several versions counts as one product unless its link names a version.
- **Google Lens** may return shortened titles and small pictures, so more of its hits need a review.
- **Page layouts.** The readers were written without access to the real pages and tested with invented ones. The
  first self-test on a real shop shows whether they fit.

## Self-test

`providers/selftest.py` measures products per hour, the share of matches and the first block, for both modes with the
same products of one real shop. The default of 40 products is expected to take about 10 minutes.

- It uses the app's own engine with a separate database. Nothing appears among the user's scans.
- Image Search runs first. If Google blocks, Text First is still measured, without its last step.
- After a block page, that site is not opened again in the same test.
- The result is a folder and a zip file under `selftest` in the app's data folder: `report.txt`, `products.csv` and
  copies of some of the pages the test saw. These copies can name the region of the internet connection.

"Exact" in the report is the app's own judgement. To measure accuracy, open the links in `products.csv` and check them.

## Alternatives that were not used

| Source | Reason |
|---|---|
| eBay Buy APIs | Need approval, and the licence forbids "seller arbitrage" |
| Keepa | Paid subscription |
| SerpApi, Tavily | Free plans end at 250 and 1,000 searches a month |

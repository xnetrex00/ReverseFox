# Data sources

SourceFinder reads public pages in a browser window on the user's own computer. It needs no
account, no key and no paid service.

| Step | Site | What is opened | Code |
|---|---|---|---|
| Products of a shop | eBay.de | Search limited to one seller, 240 products per page | `providers/ebay.py`, `ebay_pages.py` |
| EAN, brand, part number | eBay.de | The product's page. Can be turned off | `providers/ebay_pages.py` |
| Search by code and keywords | Amazon.de | The normal search page | `providers/amazon.py` |
| Search by picture | Google Lens | `lens.google.com/uploadbyurl` with the address of the eBay picture | `providers/lens.py` |

A CSV file with listings can replace the first step (`providers/csv_import.py`). The demo shop
(`providers/demo.py`) is invented and uses no network.

## Search modes

- **Text First**: EAN, then one keyword search on Amazon.de, then Google Lens if nothing was found.
- **Image Search**: only Google Lens. eBay product pages and Amazon searches are skipped.

Every hit is compared with the eBay listing before its link counts as exact, in both modes.

## Rules the browser follows

`providers/browser.py` controls the installed Microsoft Edge, or Google Chrome if there is no Edge.

- It never signs in and uses a profile of its own, not the user's.
- One page at a time per site, with a fixed pause: eBay 5 s, Amazon 6 s, Google 15 s.
- At a CAPTCHA, a block page or HTTP 403, 429 or 503 it stops asking that site. The window comes to the
  front, the app says what happened, and the engine tries again after 30 minutes, then after longer waits.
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

- **Speed.** The pauses allow at most about 600 products per hour in Text First and 240 in Image Search.
  These are calculated ceilings, not measurements. Real scans load pages on top and may be blocked much earlier.
- **Large shops.** eBay shows at most 10,000 results per search. Larger shops are read in price slices. A slice
  that is still too large, or for which eBay reports more products than it shows, is marked as incomplete.
- **Auctions** are left out, only "Sofort-Kaufen" is read.
- **Variations.** A listing with several versions counts as one product unless its link names a version.
- **Google Lens** returns shortened titles and no usable picture, so more of its hits need a review.
- **Page layouts.** The readers were written without access to the real pages and tested with invented ones. The
  first self-test on a real shop shows whether they fit.

## Self-test

`providers/selftest.py` measures products per hour, the share of matches and the first block, for both modes with the
same products of one real shop. The default of 40 products is expected to take about 20 minutes.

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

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

- **Text First**: one keyword search on Amazon.de with title and picture from the shop's list. Only if that gives no
  exact match, the eBay product page is opened and its EAN searched. Google Lens comes last, if nothing was found.
  Listings with several versions get their product page first.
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
  (`providers/pace.py`): it begins at 5 s on eBay and Amazon and 12 s on Google, and gets shorter while the site
  answers, down to 3 s, 3 s and 10 s (Settings; shorter ones led to many blocks). After a block it is much longer, stays
  so for 100 pages, and the pause that led to the block is remembered for three days. A first sign of trouble (an error
  page, a page that does not load, a check that passes by itself) makes it half as long again for 20 pages.
- **A question, such as a CAPTCHA**: it stops asking that site. The window comes to the front, the app says what
  happened, and the engine tries one page after 5 minutes, then after 10, 20 and so on, up to 6 hours. Work that does not
  need the site goes on. Check pages that let the browser through by themselves get 8 s.
- **A refusal** (HTTP 403 or 429): one minute of rest, or as long as the site says. At the second one in a row
  10 minutes, then 20 and so on.
- **An error page** (HTTP 500 and above, or a page that says so): a few seconds of rest, then the page is tried again,
  three times at most. The other products go on meanwhile, and the failed one gets one more round at the end. After four
  in a row, on different pages, the whole site rests for 5 minutes, then 10 and so on.
- When the user has answered the question in the window, the scan goes on by itself. To notice that, the app looks
  only at the page that is open and sends nothing to the site.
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

- **Speed.** The slowest site sets the pace. A product takes one or two pages on Amazon, so the shortest pauses allow
  at most 600 to 1,200 products per hour in Text First, fewer if more than about a quarter of them need Google Lens,
  and 360 in Image Search. These are calculated ceilings, not measurements. A block slows a scan down a lot.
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

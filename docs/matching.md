# Product matching

`sourcefinder.matching` decides which Amazon.de product, if any, an eBay listing sells. It makes no searches
itself: it writes the search queries, and the engine hands it the products that were found.

## How a decision is made

1. **Read both offers.** Titles and attributes become comparable facts: EAN/GTIN, brand, part and model numbers,
   series numbers, pack count, dimensions, weight, volume, storage, size, colour, material, scent, side, lamp base,
   and the device an accessory is made for. German and English are both understood (`text.py`, `vocab.py`, `facts.py`).
2. **Compare fact by fact** (`compare.py`). Each comparison ends in one of three ways:
   - *support*: both say the same;
   - *open question*: only one side states it, or the statements cannot be compared. It is *minor* if versions of
     such goods do not differ in it (the length of a lamp, but not of a cable), or if only the long Amazon title
     goes into it (parts of a set, the year of a model);
   - *conflict*: they contradict each other. The product is rejected, whatever else agrees.
3. **Compare pictures** (`images.py`) with the best four candidates that are still possible and undecided. All other
   products of the result page are compared as thumbnails of 160 px, and up to four that seem to show the same photo
   are then compared in full. This includes products that were rejected only for their size, colour or pack count.
4. **Decide** (`score.py`). An exact match needs a confidence of at least 90 (setting) *and* one of the ways below
   with no open question left that this way does not settle.

| Way | Needs | Settles these open questions |
|---|---|---|
| EAN/GTIN | same code in the product data, plus a similar title, brand, model or picture | all except pack count and extra items on eBay |
| EAN search | Amazon returned exactly one product for the code, and 50 % title similarity with the same brand, 60 % without, 30 % with the same picture | all except pack count, extra items on eBay and the device an accessory fits |
| Part number | same manufacturer number and brand, 40 % title similarity | minor ones, series number, extra items |
| Model | same distinctive model number and brand, 60 % title similarity | minor ones |
| Same main picture | 50 % title similarity, 40 % with the same brand | minor ones, a colour that only one side states or that is nearly the same, material, scent, extra items on Amazon |
| Same picture elsewhere | Amazon's main picture is one of the seller's others; 65 % title similarity | minor ones, extra items on Amazon |
| Same picture with a change | a badge, for example; 75 % title similarity, and the same brand or a matching detail | none |
| Title | same brand, a matching detail such as a size, and at least 90 % of both titles found in each other; or 85 % title similarity and pictures that look alike | none |

"Same brand" also covers the first word of the Amazon title if the eBay title has it too, since Amazon titles mostly
start with the brand. Everyday words and names of goods such as "Riemchensandale" do not count.

So the same picture never settles a pack count, a clothing size, the length of a cable, the size of a rug, the storage
of a phone, a version such as "Pro", or the device that an accessory fits. If only one side states one of these, the
product goes to review. The same holds if the eBay page lets the buyer choose more than the colour, and if Amazon
sells the product in several sizes or packs and nothing in both offers tells which one is meant.

Unbranded goods are sold under many labels, and each reseller buys EANs of their own. So a different EAN or label is
only a minor question if the listing names no known brand. For branded goods, a different EAN is a conflict.

A product that an image search found for the listing's picture goes to review even if the titles have little in common,
as long as nothing contradicts: with the same picture always, with a similar one from 30 % title similarity, and without
a usable picture from 50 %. It never becomes exact for that reason alone.

Everything else becomes *Review Required* (confidence 55 and up) or *Not Found*. If two products qualify equally well
and anything tells them apart, they go to review. If nothing does, they are two pages for one product, and the one that
Amazon showed first is taken. A title that ends in "..." never leads to an exact match by title, model or picture,
because the missing part may name another variant.

An EAN that agrees while something essential contradicts goes to review: typically a seller offers a multipack under
the EAN of the single item. If the EAN belongs to a completely different product, it is ignored and the best other
product goes to review.

## Amazon's product page

Amazon's search shows one version of a product, often not the size, colour or pack count that the listing sells. If the
product as such fits (same photo with 45 % title similarity, or same part or model number, brand and 50 %) and only
such a detail is wrong or missing on Amazon's side, the matcher names the product (`MatchResult.look_at`). The engine
then opens its page before it asks eBay's page, the code search or Google, at most two pages per listing. The search by picture alone does without this step, but reads the versions of the products that
it opens anyway.

The page's script lists the ASIN of every version with its values (`providers/amazon_versions.py`). Each becomes a
candidate of its own and is judged like any other. ASINs come only from the page. Versions that differ in size or
quantity share the page's picture. For another colour, the picture is taken from the page if it names one; if not, the
version counts as pictured when the seller's photo shows the page's product in another colour and the colour names
agree. Products with more than 400 versions are not split up.

## Stored results

After an update with new rules, and after a change of the matching settings, the app goes through the Review list by
itself (`engine/recheck.py`): at the start, after each scan, and beside a running one. Clear cases become exact
matches, the others stay with the new reasons. Decisions of the user are left alone. This loads only pictures, no page
of eBay, Amazon or Google. Results that were not found before are judged again when the store is scanned again.

## Pictures

- **Hashes and local comparison.** Two 64-bit hashes find copies at any size. A window-by-window comparison then
  looks for a spot that differs, because "10 pieces" and "20 pieces" often share one picture apart from the number.
  Such pictures, and thumbnails under 230 px, never lead to an exact match on their own.
- **Keypoints.** SIFT finds the same picture after cropping, rotation or a new background.
- **Colour.** The same picture in another colour counts against a match.
- **OpenCLIP** (optional). Tells whether two different photos show similar things. It only raises or lowers the
  confidence, and never approves a match without the same brand and an 85 % similar title.
- **Text recognition** (optional, off by default, `ocr` extra). Reads counts and sizes printed on equal pictures.

Pictures from eBay and Amazon are loaded at 640 px, which is more than the comparison uses.
Downloads are limited to https, public addresses and 10 MB. Only JPEG, PNG, WebP and GIF up to 50 megapixels are
decoded. The pictures stay in memory (600 at most) and are never written to disk.

## Model file

| | |
|---|---|
| Model | image encoder of OpenCLIP ViT-B-32-quickgelu, LAION-400M |
| File | `openclip-vit-b-32-visual-fp16.onnx`, 176 MB |
| Made by | `packaging/export_clip.py` from the OpenCLIP project's GitHub release (MIT licence) |
| Runtime | ONNX Runtime: CUDA or DirectML if available, otherwise CPU |
| Searched in | `<data folder>/models`, then `models` inside the installed `sourcefinder` package |

The app works without the file or the runtime. When GPU memory runs out, the batch is halved; if a single picture
still does not fit, or the driver fails, the CPU takes over.

## What was measured, and what was not

Measured on 4 CPU cores without a GPU:

- Text comparison: 370 listings per second with 7 candidates each (synthetic titles).
- OpenCLIP on the CPU: 27 ms per picture, same output as the original PyTorch model (cosine 1.000).
- 50 candidates per listing: 8 ms; a page with 200 versions: 6 ms to read, 34 ms to judge (one run, without pictures).
- Thumbnails of 160 px on 29 sample photos: 27 recognised, also with 15 % more border; none of 406 pairs of different
  photos taken for the same.
- Picture comparison on 28 public sample photos: 27 of 28 recognised after shrinking to 160 px, strong compression
  or added borders; none of 378 pairs of different photos taken for the same; another printed pack count noticed in
  all 28 at full size. These are general photos, not product pictures.

Not measured yet:

- **Precision on real eBay and Amazon data.** The target of more than 98 % is unproven. The weights in `score.py`
  are set by hand. The automated tests use invented titles and pictures and show only that the rules work.
- **What the rules of version 3 do to the share of wrong links.** They approve much more than before, with less proof.
  With 70 title pairs written by hand and the same picture, 37 of 40 right products are approved instead of 22, and
  none of 30 wrong ones instead of 1. The rules were tuned on these pairs, so this shows that they work as intended,
  not how often they are right. Wrong links are to be expected where neither title mentions the difference: the same
  photo for two sizes or pack counts, or a copy of the product from another maker.
- **The page step of version 4.** The form of the script was taken from excerpts of real pages in public code, and
  the tests use invented pages in that form. It has not been tried on a page of today. If Amazon has changed the form,
  the step brings only the product itself, and the search goes on as before.
- **How often the page step helps.** It costs one page and saves up to three (eBay page, code search, Google Lens)
  when it settles the match. When it does not, it is one page more.
- **GPU operation.** CUDA and DirectML have not run anywhere yet. Recovery from full GPU memory is tested only with a
  simulated graphics card.

## Measuring precision on real stores

1. Scan several real stores from different categories, together at least 1,000 listings.
2. Draw a random sample of the automatic matches:
   `python -m sourcefinder.matching.benchmark sample --out sample.csv --count 300`
3. Open `sample.csv`. For every row open both links and write `y` or `n` into the first column. `y` means: same brand,
   model, size, colour, pack count and scope of delivery. Check every row, also the tedious ones.
4. `python -m sourcefinder.matching.benchmark report sample.csv`

The report gives the share of right matches and the lower limit of the true precision with 95 % confidence. Only that
limit counts: it takes at least 133 checked matches without a single error to show 98 %, or 222 with one error.

After a change to the rules, `... benchmark replay sample.csv` decides the checked pairs again and shows how many
wrong matches are now prevented and how many right ones are lost. Tune on one sample and measure on a new one.
`sample --status review` draws from the uncertain results instead and shows whether the rules are too strict.

## Changing rules

Raise `ProductMatcher.version` whenever a decision can change, so that stored results are not reused. Add the pair
that went wrong to `tests/matching/test_decisions.py`, or to `title_pairs.py` if the pictures were the same. Words are kept in `vocab.py`, brands in `brands.py`.

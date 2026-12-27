# Product matching

`sourcefinder.matching` decides which Amazon.de product, if any, an eBay listing sells. It makes no searches
itself: it writes the search queries, and the engine hands it the products that were found.

## How a decision is made

1. **Read both offers.** Titles and attributes become comparable facts: EAN/GTIN, brand, part and model numbers,
   series numbers, pack count, dimensions, weight, volume, storage, size, colour, material, scent, side, lamp base,
   and the device an accessory is made for. German and English are both understood (`text.py`, `vocab.py`, `facts.py`).
2. **Compare fact by fact** (`compare.py`). Each comparison ends in one of three ways:
   - *support*: both say the same;
   - *open question*: only one side states it, or the statements cannot be compared;
   - *conflict*: they contradict each other. The product is rejected, whatever else agrees.
3. **Compare pictures** (`images.py`), only for the best four candidates that are still possible and undecided.
4. **Decide** (`score.py`). An exact match needs a confidence of at least 90 (setting) *and* one of the ways below
   with no open question left that this way does not settle.

| Way | Needs | Settles these open questions |
|---|---|---|
| EAN/GTIN | same code in the product data, plus a similar title, brand, model or picture | all except pack count and extra items on eBay |
| EAN search | Amazon returned exactly one product for the code, same brand, similar title | size, colour, measurements, series number |
| Part number | same manufacturer number and brand | series number, extra items |
| Model | same distinctive model number and brand, 60 % title similarity | none |
| Picture | same picture, 85 % title similarity (72 % with full product data) | colour, if both main pictures are the same |
| Title | same brand, at least 90 % of both titles found in each other, and a matching detail such as a size | none |

A product that an image search found for the listing's picture goes to review even if the titles have little in common,
as long as nothing contradicts: with the same picture always, with a similar one from 30 % title similarity, and without
a usable picture from 50 %. It never becomes exact for that reason.

Everything else becomes *Review Required* (confidence 55 and up) or *Not Found*. Two products that qualify equally
well always go to review. A title that ends in "..." never leads to an exact match by title, model or picture,
because the missing part may name another variant.

An EAN that agrees while something essential contradicts goes to review: typically a seller offers a multipack under
the EAN of the single item. If the EAN belongs to a completely different product, it is ignored and the best other
product goes to review.

## Pictures

- **Hashes and local comparison.** Two 64-bit hashes find copies at any size. A window-by-window comparison then
  looks for a spot that differs, because "10 pieces" and "20 pieces" often share one picture apart from the number.
  Such pictures, and thumbnails under 230 px, never lead to an exact match on their own.
- **Keypoints.** SIFT finds the same picture after cropping, rotation or a new background.
- **Colour.** The same picture in another colour counts against a match.
- **OpenCLIP** (optional). Tells whether two different photos show similar things. It only raises or lowers the
  confidence and never approves a match.
- **Text recognition** (optional, off by default, `ocr` extra). Reads counts and sizes printed on equal pictures.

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
- Picture comparison on 28 public sample photos: 27 of 28 recognised after shrinking to 160 px, strong compression
  or added borders; none of 378 pairs of different photos taken for the same; another printed pack count noticed in
  all 28 at full size. These are general photos, not product pictures.

Not measured yet:

- **Precision on real eBay and Amazon data.** The target of more than 98 % is unproven. The weights in `score.py`
  are set by hand. The automated tests use invented titles and pictures and show only that the rules work.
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
that went wrong to `tests/matching/test_decisions.py`. Words are kept in `vocab.py`, brands in `brands.py`.

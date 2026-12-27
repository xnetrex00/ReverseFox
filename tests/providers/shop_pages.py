"""Invented shop pages in the layouts that eBay uses. Not copies of real pages."""

IMAGE = "https://i.ebayimg.com/images/g/{token}/s-l{size}.webp"


def image(number: int, size: int = 500) -> str:
    return IMAGE.format(token=f"AbC{number}AAOSw", size=size)


def search_page(cards: str, *, total: str = "3", seller: str = "demo_shop", foot: str = "") -> str:
    """Seller search ("_ssn="), the page with up to 240 products."""
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>x</title>
    <script>var a = "<a href='https://www.ebay.de/itm/999999999999'>script</a>";</script></head>
    <body><div class="srp-controls__count"><h1 class="srp-controls__count-heading">
    <span class="BOLD">{total}</span> Ergebnisse</h1></div>
    <div class="merch-carousel"><div><a href="https://www.ebay.de/itm/888888888888">
      <img src="{image(8)}" alt="Fremder Artikel"></a></div></div>
    <div id="srp-river-results"><ul class="srp-results srp-list">
    <li class="s-card"><a href="https://ebay.com/itm/123456"><span>Shop on eBay</span></a></li>
    {cards}</ul></div>{foot}
    <div id="srp-footer"><a href="https://www.ebay.de/sch/i.html?_ssn={seller}&amp;_pgn=2">2</a>
    <a href="https://www.ebay.de/itm/777777777777">Zuletzt angesehen</a></div></body></html>"""


def card(number: int, title: str, price: str = "EUR 1.234,50", extra: str = "") -> str:
    """The layout with "s-card" classes, two links and a lazily loaded picture."""
    link = f"https://www.ebay.de/itm/{number}?_skw=&amp;hash=item1:g:x&amp;var=0"
    return f"""<li id="item1" data-listingid="{number}" class="s-card s-card--horizontal">
    <div class="su-card-container"><div class="su-media"><a class="su-link" href="{link}">
    <img class="s-card__image" alt="{title}" src="data:image/gif;base64,R0"
      data-defer-load="{image(number)}"></a></div>
    <div class="su-card-container__content"><a class="su-link" href="{link}">
    <div role="heading" class="s-card__title"><span class="su-styled-text primary">{title}</span>
    <span class="clipped">Wird in neuem Fenster oder Tab geöffnet</span></div></a>
    <span class="s-card__price">{price}</span><span>{extra}</span></div></div></li>"""


def legacy_card(number: int, title: str, extra: str = "Sofort-Kaufen") -> str:
    """The layout with "s-item" classes, without closing the list item."""
    return f"""<li class="s-item s-item__pl-on-bottom"><div class="s-item__wrapper">
    <a href="https://www.ebay.de/itm/{number}"><div class="s-item__image-wrapper">
    <img src="{image(number, 225)}" alt=""></div></a>
    <a class="s-item__link" href="https://www.ebay.de/itm/{number}?var=4711">
    <div class="s-item__title"><span><span class="LIGHT_HIGHLIGHT">Neues Angebot</span>{title}
    </span></div></a><span class="s-item__price">EUR 9,99 bis EUR 19,99</span>
    <span>{extra}</span></div>"""


def store_page(numbers: list[int]) -> str:
    """The shop's own page ("/str/")."""
    cards = "".join(
        f"""<article class="str-item-card StoreFrontItemCard"><a class="str-item-card__link"
        href="https://www.ebay.de/itm/schoener-artikel/{n}"><img src="{image(n, 300)}" alt="A{n}">
        <h3 class="str-item-card__header-title">Artikel Nummer {n}</h3>
        <span class="str-item-card__property-displayPrice">12,00 €</span></a></article>"""
        for n in numbers
    )
    return f"""<html><head><link rel="canonical" href="https://www.ebay.de/str/mein-shop"></head>
    <body><section class="str-items-grid">{cards}</section></body></html>"""


def pagination(more: bool) -> str:
    """The "next" control below the results, greyed out on the last page."""
    if more:
        return '<nav><a class="pagination__next" href="?_pgn=2">Weiter</a></nav>'
    return '<nav><a class="pagination__next" aria-disabled="true">Weiter</a></nav>'


ITEM_PAGE = """<html><head><script type="application/ld+json">
{"@context":"https://schema.org","@graph":[{"@type":"Product","name":"x","gtin13":"4006381333931",
"brand":{"@type":"Brand","name":"Bosch"},"image":["https://i.ebayimg.com/images/g/Z1/s-l1600.webp"]},
{"@type":"BreadcrumbList","itemListElement":[{"@type":"ListItem","name":"Heimwerker"},
{"@type":"ListItem","item":{"name":"Bohrschrauber"}}]}]}</script>
<script type="application/ld+json">{broken</script></head><body>
<h1 class="x-item-title__mainTitle"><span>Bosch GSR 12V-15</span></h1>
<a href="https://www.ebay.de/usr/bohr.max">bohr.max</a>
<div class="ux-image-carousel"><button><img src="https://i.ebayimg.com/images/g/Z1/s-l140.webp">
</button><img data-zoom-src="https://i.ebayimg.com/images/g/Z2/s-l1600.jpg" src="x"></div>
<dl class="ux-labels-values"><dt class="ux-labels-values__labels">Versand:</dt>
<dd class="ux-labels-values__values">Kostenlos</dd></dl>
<div data-testid="x-about-this-item">
<dl class="ux-labels-values ux-labels-values--mpn"><dt class="ux-labels-values__labels">
<span>Herstellernummer</span></dt><dd class="ux-labels-values__values"><span>0 601 868 109</span>
<span class="clipped">Mehr zum Thema</span></dd></dl>
<dl class="ux-labels-values"><dt class="ux-labels-values__labels">EAN:</dt>
<dd class="ux-labels-values__values">4006381333931, Nicht zutreffend</dd></dl>
<dl><dt>Farbe</dt><dd>Blau</dd><dt>Anzahl der Einheiten</dt><dd>2</dd></dl></div></body></html>"""


AMAZON_PAGE = """<html><body><span>1-3 von 3 Ergebnissen oder Vorschlägen</span><div class="s-main">
<div data-asin="B0ADVERT01" data-component-type="s-search-result"><h2
 aria-label="Gesponserte Anzeige – Fremder Schrauber 18V"><span>Schrauber</span></h2></div>
<div data-asin="" data-component-type="s-search-result"><h2>Hinweis</h2></div>
<div data-asin="B07ABCDEF1" data-component-type="s-search-result">
<img class="s-image" src="https://m.media-amazon.com/images/I/71abc._AC_UL320_.jpg" alt="x">
<h2 class="a-size-medium"><span>Bosch Professional GSR 12V-15 Akkuschrauber, 2x 2,0Ah</span></h2>
<span class="a-price"><span class="a-offscreen">99,00 €</span></span></div>
<div data-asin="B07ABCDEF2" data-component-type="s-search-result">
<h2><span>Jack &amp; Jones</span></h2>
<a><h2 aria-label="Herren T-Shirt Rundhals Schwarz L"><span>Herren T-Shirt</span></h2></a></div>
</div></body></html>"""

AMAZON_NOTHING = """<html><body><div class="s-no-outline"><span>Keine Ergebnisse für</span>
<span>4006381333931</span></div><div data-asin="B07ABCDEF9" data-component-type="s-search-result">
<h2>Etwas anderes</h2></div></body></html>"""


LENS_PAGE = """<html><body><div id="search">
<a href="https://www.amazon.de/Bosch-GSR/dp/B07ABCDEF1?th=1"><img src="data:image/gif;base64,R0">
<div role="heading">Bosch Professional GSR 12V-15 Akku ...</div><span>Amazon.de</span></a>
<a href="https://www.amazon.de/Bosch-GSR/dp/B07ABCDEF1"><span>99,00 €</span></a>
<a href="https://www.google.com/url?url=https%3A%2F%2Fwww.amazon.de%2Fgp%2Fproduct%2FB07ABCDEF2&amp;x=1"
 aria-label="Schrauber Set 129,00 €* - Amazon.de"><img
 src="https://encrypted-tbn0.gstatic.com/images?q=tbn:1"></a>
<a href="https://www.amazon.com/dp/B07ABCDEF3">US-Angebot im anderen Land</a>
<a href="https://www.obi.de/p/1">Bosch bei OBI</a></div></body></html>"""


def _hidden_result(token: str, shop: str, title: str) -> str:
    return f"""<div><div><a href="/goto?url={token}"><img src="data:image/gif;base64,R0"></a>
    <a href="/goto?url={token}"><span>{shop}</span><div role="heading">{title}</div></a></div>
    <span>12,99 €*</span></div>"""


#: Google writes addresses of its own into the links. Only the text names the shop.
LENS_HIDDEN_PAGE = f"""<html><body><div id="search">
{_hidden_result("CAES1", "OBI", "Halter für Amazon Echo")}
{_hidden_result("CAES2", "Amazon.de", "Bosch Professional Akkuschrauber GSR ...")}
{_hidden_result("CAES3", "Amazon.com", "Bosch US")}
<div><a href="https://www.google.com/goto?url=CAES4"><h3>Bosch Schrauber</h3></a>
<cite>https://www.amazon.de › Bosch</cite></div>
{_hidden_result("CAES5", "Amazon.de", "Drittes Angebot")}
</div><a href="https://support.google.com/">Hilfe</a></body></html>"""

LENS_SCRIPT_PAGE = r"""<html><body><script>var m={"K1":[0,"t1",["https://encrypted-tbn0.gstatic.com/images?q\u003dtbn:1",200,200],
["https://m.media-amazon.com/images/I/71x.jpg",1500,1500],null,0,{"2003":[null,"d1",
"https://www.amazon.de/Bosch-GSR/dp/B07ABCDEF1?th\u003d1",
"Bosch GSR 12V-15 \x26 Koffer : Amazon.de: Bad"]}],
"K2":[0,"t2",["https://encrypted-tbn0.gstatic.com/images?q\u003dtbn:2",200,200],
["https://www.obi.de/2.jpg",800,800],null,0,{"2003":[null,"d2","https://www.obi.de/2","Bei OBI"]}],
"K3":[0,"t3",["https://encrypted-tbn0.gstatic.com/images?q\u003dtbn:3",200,200],
["https://m.media-amazon.com/images/I/72x.jpg",900,900],null,0,{"2003":[null,"d3",
"https:\/\/www.amazon.de\/dp\/B07ABCDEF2","Bosch GSR 18V Akkuschrauber"]}]};</script>
<div id="search"><a href="/goto?url=CAES1"><span>Amazon.de</span></a></div></body></html>"""

LENS_EMPTY_PAGE = """<html><body><div id="search">Keine Treffer für deine Suche</div>
<a href="https://support.google.com/">Hilfe</a></body></html>"""

AMAZON_PRODUCT_PAGE = """<html><body><a id="bylineInfo">Besuche den Bosch Professional-Store</a>
<span id="productTitle"> Bosch Professional 12V System Akkuschrauber GSR 12V-15 </span>
<img id="landingImage" src="https://m.media-amazon.com/images/I/71abc._AC_SX300_.jpg">
<div id="productOverview_feature_div"><table><tr><td>Farbe</td><td>Blau</td></tr></table></div>
<table id="productDetails_techSpec_section_1">
<tr><th>Modellnummer</th><td>\u200e0601868109</td></tr>
</table><div id="detailBullets_feature_div"><ul><li><span>
<span class="a-text-bold">EAN \u200f : \u200e
</span><span>4006381333931</span></span></li></ul></div></body></html>"""

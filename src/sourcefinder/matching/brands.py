# ruff: noqa: E501
"""Common brand names on eBay.de and Amazon.de, folded. Used when a source gives no brand field."""

from __future__ import annotations

import re

_TEXT = """
3m|abus|acer|adidas|aeg|aiwa|akg|alcatel|alfi|alpina|amazfit|amd|anker|ansmann|apc|apple|aqara|ariete|arzum|asics|asrock|asus
audio technica|aukey|avent|avm|babyliss|baseus|bauknecht|bayer|beats|beko|belkin|benq|bestway|beurer|bialetti|bic|birkenstock
bissell|black decker|black+decker|blackberry|blaupunkt|bomann|bosch|bose|braun|brennenstuhl|brita|brooks|brother|bruder|busch jaeger
caldigit|calvin klein|camelbak|campingaz|canon|canton|carrera|casio|caso|caterpillar|cellularline|champion|chicco|cisco|clatronic
cloer|coleman|compo|converse|corsair|crocs|crucial|cybex|d-link|deuter|dell|delonghi|de longhi|denon|devolo|dewalt|diadora|digitus
dji|dolce gusto|dr martens|dr oetker|dremel|duracell|dymo|dyson|eastpak|ecco|ecovacs|edding|ednet|einhell|electrolux|elgato|emsa
energizer|epson|esprit|eufy|eufylab|faber castell|falke|falmec|fein|festool|fiskars|fila|fisher price|fissler|fitbit|fossil|fritz
fujifilm|fujitsu|garmin|gardena|geox|gigabyte|gillette|google|goobay|goodyear|gopro|gorenje|graef|grohe|grundig|gtech|guess
hama|hansgrohe|hasbro|haribo|hazet|heitronic|hikvision|hisense|hitachi|homematic|honeywell|honor|hoover|hp|hq power|htc|huawei
hugo boss|husqvarna|hyperx|ikea|imetec|indesit|ingenico|inateck|instax|intel|intex|irobot|jabra|jack jones|jack wolfskin|jbl|jura
karcher|kaercher|kenwood|kingston|kitchenaid|knipex|kodak|kosmos|krups|kyocera|lacoste|lamy|laica|legamaster|lego|leifheit|leitz
lenovo|levis|levi's|lexmark|lg|liebherr|logitech|lowa|lowepro|makita|mammut|manfrotto|marantz|mattel|mavic|medion|medisana|melitta
merrell|metabo|michelin|microsoft|miele|milwaukee|mobil|moleskine|moulinex|msi|mustang|nespresso|netgear|new balance|nike|nikon
nilfisk|ninja|nintendo|nivea|nokia|nubert|nvidia|olaplex|olympus|omron|on running|oneplus|onkyo|oppo|oral b|oral-b|osram|otterbox
otto wilde|packard bell|panasonic|paulmann|pelikan|petzl|philips|philips hue|pioneer|playmobil|playstation|polaroid|polar|polk|puma
pyrex|qnap|quechua|ravensburger|ray ban|razer|realme|reebok|remington|ricoh|rieker|ring|ritter|ritzenhoff|roborock|roccat|roland
romika|rommelsbacher|rosle|roesle|rothenberger|rowenta|russell hobbs|ryobi|saeco|salomon|samsonite|samsung|sandisk|satisfyer
schleich|schneider|scholl|schulte|seagate|sebamed|seiko|sennheiser|severin|sharkoon|sharp|shimano|shure|siemens|sigma|silit|silvercrest
skechers|skullcandy|smeg|sodastream|sonos|sonoff|sony|soundcore|spigen|stabila|stabilo|stanley|steelseries|steiff|stiebel eltron|stihl
suunto|superdry|swarovski|synology|tado|tamron|tamiya|tchibo|tefal|telefunken|teufel|tfa dostmann|thermos|thomas|thule|timberland
timex|tommy hilfiger|tom tailor|toshiba|tp link|tp-link|trixie|trust|ubiquiti|ugreen|under armour|unold|vans|varta|vaude|velleman
victorinox|viewsonic|vileda|vorwerk|wacom|wago|wahl|wd|weber|weleda|wella|wenko|wera|western digital|wiha|wilkinson|wilson|withings
wmf|wolf garten|wolfcraft|worx|wrangler|xiaomi|xbox|yale|yamaha|yeelight|zalman|zanussi|zebra|zotac|zte|zwilling|zyxel
"""
BRANDS: frozenset[str] = frozenset(
    " ".join(re.sub(r"[-+']", " ", name).split())
    for name in _TEXT.replace("\n", "|").split("|")
    if name.strip()
)
# Everyday words that are also brands count only at the start of a title.
AMBIGUOUS = frozenset(
    "ring trust thomas braun champion mustang polar weber wolf sharp stanley fein bic honor sigma wilson ritter".split()
)


def find_brands(words: list[str]) -> frozenset[str]:
    """Known brands in a list of folded title words."""
    found = set()
    for i, word in enumerate(words):
        if i + 1 < len(words) and f"{word} {words[i + 1]}" in BRANDS:
            found.add(f"{word} {words[i + 1]}")
        elif word in BRANDS and (word not in AMBIGUOUS or i == 0):
            found.add(word)
    return frozenset(found)

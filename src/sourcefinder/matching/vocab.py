# ruff: noqa: E501  (word tables)
"""German and English vocabulary used to normalise titles and to recognise product variants.

Everything here is matched against folded tokens: lower case, ä->ae, ö->oe, ü->ue, ß->ss.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

# --- words without identifying value ---------------------------------------------------------------
STOPWORDS = frozenset(
    """der die das den dem des ein eine einer eines einem einen und oder mit ohne fuer von vom zum zur im
    in am an auf aus bei bis als auch ist sind nur sehr mehr alle the a an and or with of to from by on
    at is are your our this that it its for per je pro""".split()
) - {"pro", "ohne"}

MARKETING = frozenset(
    """neu neue neuer neues new brandneu ovp nib bnib original originale originaler originales orig
    originalverpackt top toll tolle super mega hammer angebot angebote sale deal rabatt reduziert
    schnaeppchen guenstig guenstige billig sonderangebot sonderposten restposten aktion bestpreis
    preishit tipp hit bestseller topseller neuheit trend trendig stylisch exklusiv exclusive premium
    hochwertig hochwertige hochwertiger hochwertiges qualitaet qualitaets quality high beste bester
    bestes best perfekt perfekte ideal ideale ideales praktisch praktische praktischer praktisches
    versandkostenfrei versand gratis kostenlos kostenloser free shipping blitzversand sofort lieferbar
    schnell schnelle schneller lieferung deutscher haendler haendlerware rechnung garantie jahre
    gewaehrleistung geschenk geschenkidee geschenke weihnachten weihnachtsgeschenk geburtstag
    geburtstagsgeschenk ebay amazon wow must have blickfang highlight limitiert limited
    versiegelt sealed unbenutzt ungeoeffnet unbespielt zustand sehr gut gebraucht wie""".split()
)

# Words that say little about which product it is; they weigh less in the text comparison.
GENERIC = frozenset(
    """set stueck stk pcs pieces pack packung paar teilig teile zubehoer accessories modell model
    typ type farbe color colour groesse size gr serie series edition version design style produkt
    product artikel item verschiedene various wahl auswahl farben groessen inkl inklusive incl
    including universal multifunktional multifunktions haushalt home garten kueche outdoor
    indoor modern moderne klein gross grosse kleine""".split()
)

# --- synonyms: German / English / spelling variants -> one canonical token --------------------------
SYNONYMS: dict[str, str] = {}
for _group in (
    """
kabel cable cord|kopfhoerer headphones headphone headset|ohrhoerer earbuds earphones earphone inear
lautsprecher speaker speakers boxen|tastatur keyboard|maus mouse|bildschirm monitor display
ladegeraet charger ladeadapter|netzteil adapter powersupply|akku battery batterie batterien batteries akkus
huelle case schutzhuelle cover etui|tasche bag beutel|rucksack backpack|koffer suitcase trolley
halterung holder halter mount halterungen|staender stand|lampe lamp leuchte light licht bulb gluehbirne birne leuchtmittel|taschenlampe flashlight
stuhl chair|tisch table|regal shelf|schrank cabinet|bett bed|matratze mattress|kissen pillow cushion
decke blanket|bettwaesche bedding|handtuch towel handtuecher towels|vorhang curtain vorhaenge curtains gardine
teppich rug carpet laeufer runner|spiegel mirror|uhr watch clock|armbanduhr wristwatch|messer knife|messerset knifeset
pfanne pan|topf pot|kochtopf saucepan|flasche bottle|trinkflasche waterbottle|becher tasse mug cup tassen becherset
glas glass glaeser glasses|teller plate plates|besteck cutlery|schuessel bowl|wasserkocher kettle
kaffeemaschine coffeemaker|muehle grinder|staubsauger vacuum|saugroboter robotvacuum|luftentfeuchter dehumidifier
luftbefeuchter humidifier|ventilator fan|heizung heater heizluefter|wecker alarmclock|waage scale
schraubendreher screwdriver schraubenzieher|bohrmaschine drill|bohrschrauber akkuschrauber akkubohrschrauber
hammer mallet|zange pliers|saege saw|schraube screw schrauben screws|werkzeug tool tools|leiter ladder
schlauch gartenschlauch|schuh shoe schuhe shoes|stiefel boots|hemd shirt|tshirt t-shirt tee|hose pants trousers
jeans denimhose|jacke jacket|kleid dress|socken socks|handschuhe gloves|muetze beanie hat|guertel belt
spielzeug toy toys|puppe doll|puzzle jigsaw|brettspiel boardgame|kinderwagen stroller|hund dog hunde dogs
katze cat katzen cats|futter food|leine leash|halsband collar|zelt tent|schlafsack sleepingbag|fahrrad bike bicycle
helm helmet|schloss lock|pumpe pump|ball fussball football|matte mat|yogamatte yogamat|seife soap|creme cream
duft fragrance|parfum perfume parfuem|kerze candle|duftkerze scentedcandle|buch book|stift pen stifte pens
drucker printer|tinte ink|druckerpatrone cartridge patrone patronen tintenpatrone|papier paper|kamera camera
objektiv lens|stativ tripod|speicherkarte memorycard|festplatte harddrive harddisk|stecker plug|steckdose socket
schalter switch|fernbedienung remote|schutzfolie screenprotector panzerglas schutzglas|kabellos wireless
wasserdicht waterproof|verstellbar adjustable|faltbar foldable klappbar|tragbar portable|wiederaufladbar rechargeable
elektrisch electric elektrische elektrischer|automatisch automatic|digital digitale digitaler|laenge length
ersatz replacement ersatzteil spare|filter filters|buerste brush|reiniger cleaner|korb basket|kasten box kiste
behaelter container dose|eimer bucket|kinder kids children|baby babys|garten garden|kueche kitchen|bad bathroom badezimmer
auto car kfz pkw|motorrad motorcycle|reifen tire tyre
damen frauen women womens ladies|herren maenner herrn men mens|jungen boys|maedchen girls
kissenbezug kissenhuelle zierkissenbezug zierkissenhuelle dekokissenbezug pillowcase cushioncover
spannbettlaken spannbetttuch fittedsheet|bettdecke steppdecke duvet|bettbezug duvetcover|wandbild leinwandbild
halskette kette necklace collier|armband bracelet|ohrringe earrings|sneaker sneakers turnschuhe
geldboerse portemonnaie geldbeutel brieftasche wallet|sonnenbrille sunglasses|schreibtisch desk
buerostuhl drehstuhl buerodrehstuhl schreibtischstuhl officechair|sofa couch|muelleimer abfalleimer papierkorb trashcan
fussmatte doormat|klebeband tape|wandhalterung wallmount|ladekabel chargingcable|bademantel bathrobe
""".strip()
    .replace("\n", "|")
    .split("|")
):
    _words = _group.split()
    for _word in _words:
        SYNONYMS.setdefault(_word, _words[0])

# --- facets: values that separate variants of one product -------------------------------------------
COLORS: dict[str, str] = {}
for _canonical, _listed in {
    "black": "schwarz schwarze schwarzer schwarzes black noir tiefschwarz mattschwarz",
    "white": "weiss weisse weisser weisses white blanc reinweiss",
    "grey": "grau graue grauer graues grey gray hellgrau dunkelgrau lichtgrau",
    "anthracite": "charcoal anthrazit anthracite graphit graphite schiefer spacegrau spacegrey spacegray",
    "silver": "silber silbern silberne silberner silver",
    "gold": "gold golden goldene goldener goldfarben",
    "rosegold": "rosegold",
    "copper": "kupfer copper kupferfarben",
    "bronze": "bronze",
    "red": "rot rote roter rotes red dunkelrot hellrot",
    "burgundy": "bordeauxrot bordeaux weinrot burgundy",
    "blue": "koenigsblau royalblau blau blaue blauer blaues blue hellblau himmelblau",
    "navy": "navy marine marineblau dunkelblau navyblau",
    "turquoise": "tuerkis turquoise petrol teal cyan",
    "mint": "mint mintgruen",
    "green": "salbei salbeigruen smaragdgruen waldgruen flaschengruen gruen gruene gruener gruenes green hellgruen dunkelgruen",
    "olive": "oliv olive olivgruen khaki armygreen",
    "yellow": "senfgelb senffarben senf mustard gelb gelbe gelber gelbes yellow",
    "orange": "orange orangefarben",
    "pink": "pink magenta fuchsia",
    "rose": "rosa rose altrosa hellrosa",
    "purple": "pflaume plum aubergine mauve lila violett purple violet flieder lavendelfarben",
    "brown": "braun braune brauner braunes brown dunkelbraun hellbraun cognac",
    "blond": "blond blonde blonder blondes hellblond dunkelblond",
    "beige": "beige sand taupe",
    "cream": "creme cremeweiss elfenbein ivory offwhite",
    "transparent": "transparent durchsichtig klar clear",
    "multicolor": "bunt bunte mehrfarbig multicolor multicolour multicolored rainbow regenbogen",
}.items():
    for _word in _listed.split():
        COLORS[_word] = _canonical

# Pairs that sellers use for the same product; such a pair neither supports nor contradicts a match.
CLOSE_COLORS = [
    {"grey", "anthracite"},
    {"grey", "silver"},
    {"anthracite", "black"},
    {"blue", "navy"},
    {"cream", "white"},
    {"cream", "beige"},
    {"beige", "brown"},
    {"blond", "beige"},
    {"blond", "gold"},
    {"blond", "yellow"},
    {"red", "burgundy"},
    {"green", "olive"},
    {"green", "mint"},
    {"turquoise", "blue"},
    {"turquoise", "green"},
    {"turquoise", "mint"},
    {"rosegold", "gold"},
    {"rosegold", "pink"},
    {"rosegold", "rose"},
    {"pink", "rose"},
    {"rose", "purple"},
    {"rosegold", "copper"},
    {"copper", "bronze"},
    {"gold", "bronze"},
    {"pink", "purple"},
    {"olive", "brown"},
]

MATERIALS: dict[str, str] = {}
for _canonical, _listed in {
    "stainless": "edelstahl stainless inox",
    "steel": "stahl steel metall metal eisen iron stahlblech",
    "aluminium": "aluminium aluminum alu",
    "wood": "holz wood wooden hoelzern",
    "oak": "eiche oak eichenholz",
    "beech": "buche beech buchenholz",
    "pine": "kiefer kiefernholz",
    "walnut": "nussbaum walnut",
    "bamboo": "bambus bamboo",
    "plastic": "kunststoff plastik plastic abs polypropylen",
    "glass": "borosilikatglas",
    "ceramic": "keramik ceramic porzellan porcelain steingut",
    "leather": "leder leather echtleder rindsleder",
    "fauxleather": "kunstleder pu-leder",
    "cotton": "baumwolle cotton biobaumwolle",
    "polyester": "polyester mikrofaser microfiber microfibre",
    "linen": "leinen linen",
    "wool": "wolle wool merino merinowolle",
    "silk": "seide silk",
    "silicone": "silikon silicone",
    "rubber": "gummi rubber kautschuk",
}.items():
    for _word in _listed.split():
        MATERIALS[_word] = _canonical
CLOSE_MATERIALS = [
    {"stainless", "steel"},
    {"steel", "aluminium"},
    {"wood", "oak"},
    {"wood", "beech"},
    {"wood", "pine"},
    {"wood", "walnut"},
    {"wood", "bamboo"},
    {"leather", "fauxleather"},
    {"silicone", "rubber"},
    {"silicone", "plastic"},
    {"cotton", "polyester"},
    {"cotton", "linen"},
    {"plastic", "rubber"},
]

FLAVORS: dict[str, str] = {}
for _canonical, _listed in {
    "vanilla": "vanille vanilla",
    "chocolate": "schokolade schoko chocolate chocolat",
    "strawberry": "erdbeere erdbeer strawberry",
    "raspberry": "himbeere himbeer raspberry",
    "cherry": "kirsche kirsch cherry",
    "banana": "banane banana",
    "lemon": "zitrone zitronen lemon citrus",
    "lime": "limette lime",
    "mango": "mango",
    "coconut": "kokos kokosnuss coconut",
    "apple_flavor": "apfel",
    "peach": "pfirsich peach",
    "caramel": "karamell caramel",
    "hazelnut": "haselnuss hazelnut",
    "peppermint": "pfefferminz pfefferminze minze peppermint",
    "lavender": "lavendel lavender",
    "eucalyptus": "eukalyptus eucalyptus",
    "cinnamon": "zimt cinnamon",
    "sandalwood": "sandelholz sandalwood",
    "chicken": "huhn huehnchen chicken gefluegel",
    "beef": "rind beef rindfleisch",
    "salmon": "lachs salmon",
    "lamb": "lamm lamb",
    "decaf": "entkoffeiniert decaf",
}.items():
    for _word in _listed.split():
        FLAVORS[_word] = _canonical

# Terms inside one axis exclude each other.
AXES: dict[str, dict[str, str]] = {
    "gender": {
        "herren": "men",
        "herrn": "men",
        "men": "men",
        "mens": "men",
        "maenner": "men",
        "damen": "women",
        "women": "women",
        "womens": "women",
        "frauen": "women",
        "jungen": "boys",
        "boys": "boys",
        "maedchen": "girls",
        "girls": "girls",
    },
    "side": {
        "links": "left",
        "linke": "left",
        "linker": "left",
        "left": "left",
        "linksseitig": "left",
        "rechts": "right",
        "rechte": "right",
        "rechter": "right",
        "right": "right",
        "rechtsseitig": "right",
    },
    "position": {
        "vorne": "front",
        "vorn": "front",
        "vorderachse": "front",
        "front": "front",
        "hinten": "rear",
        "hinterachse": "rear",
        "rear": "rear",
    },
    "sheen": {"matt": "matt", "glaenzend": "gloss", "glossy": "gloss", "hochglanz": "gloss"},
    "light": {
        "warmweiss": "warm",
        "kaltweiss": "cold",
        "neutralweiss": "neutral",
        "tageslichtweiss": "cold",
        "warmwhite": "warm",
        "coldwhite": "cold",
        "coolwhite": "cold",
    },
    # "Hellgrau" and "Dunkelgrau" are both grey, and still two versions.
    "shade": {
        **dict.fromkeys(
            """hellgrau lichtgrau hellblau himmelblau babyblau eisblau hellgruen mintgruen hellbraun
            hellrot hellrosa hellbeige helllila lightgrey lightgray lightblue skyblue lightgreen
            lightbrown lightpink lightbeige""".split(),
            "light",
        ),
        **dict.fromkeys(
            """dunkelgrau anthrazit anthracite dunkelblau marineblau navyblau navy dunkelgruen
            tannengruen flaschengruen dunkelbraun dunkelrot weinrot bordeaux dunkellila darkgrey
            darkgray darkblue navyblue darkgreen darkbrown darkred""".split(),
            "dark",
        ),
    },
    "layout": {"qwertz": "qwertz", "qwerty": "qwerty", "azerty": "azerty"},
    "bed": {
        "twin": "twin",
        "queen": "queen",
        "queensize": "queen",
        "king": "king",
        "kingsize": "king",
        "superking": "super king",
        "groesseeinzelbett": "single",
        "groessedoppelbett": "double",
        "groessesuperking": "super king",
        "groessesuperkingsize": "super king",
    },
    "scale": {
        "klein": "small",
        "kleine": "small",
        "kleiner": "small",
        "kleines": "small",
        "small": "small",
        "mittel": "medium",
        "mittelgross": "medium",
        "medium": "medium",
        "gross": "large",
        "grosse": "large",
        "grosser": "large",
        "grosses": "large",
        "large": "large",
        "extragross": "extra large",
        "extralarge": "extra large",
    },
    "hardness": {
        "weich": "soft",
        "soft": "soft",
        "hart": "hard",
        "hard": "hard",
    },
    "condition": {
        "generalueberholt": "refurbished",
        "generalueberholte": "refurbished",
        "generalueberholter": "refurbished",
        "generalueberholtes": "refurbished",
        "wiederaufbereitet": "refurbished",
        "refurbished": "refurbished",
        "renewed": "refurbished",
        "erneuert": "refurbished",
    },
    "ruling": {
        "liniert": "lined",
        "linierte": "lined",
        "liniertes": "lined",
        "lined": "lined",
        "kariert": "squared",
        "karierte": "squared",
        "kariertes": "squared",
        "squared": "squared",
        "blanko": "blank",
        "blank": "blank",
        "gepunktet": "dotted",
        "punktraster": "dotted",
        "dotted": "dotted",
    },
    "filling": {
        "nurbezug": "cover only",
        "nurhuelle": "cover only",
        "ohnefuellung": "cover only",
        "ohneinlett": "cover only",
        "ohneeinsatz": "cover only",
        "ohneinnenkissen": "cover only",
        "coveronly": "cover only",
        "mitfuellung": "with filling",
        "mitinlett": "with filling",
        "miteinsatz": "with filling",
        "undeinsatz": "with filling",
        "mitinnenkissen": "with filling",
        "undinnenkissen": "with filling",
        "undfuellung": "with filling",
    },
    "perfume": {
        "detoilette": "eau de toilette",
        "edt": "eau de toilette",
        "deparfum": "eau de parfum",
        "edp": "eau de parfum",
        "decologne": "eau de cologne",
        "edc": "eau de cologne",
    },
    "coffee": {
        "gemahlen": "ground",
        "gemahlener": "ground",
        "ground": "ground",
        "ganzebohne": "beans",
        "ganzebohnen": "beans",
        "bohnen": "beans",
        "kaffeebohnen": "beans",
        "beans": "beans",
    },
    "form": {
        "kapseln": "capsules",
        "capsules": "capsules",
        "tabletten": "tablets",
        "tabs": "tablets",
        "tablets": "tablets",
        "pulver": "powder",
        "powder": "powder",
        "tropfen": "drops",
        "drops": "drops",
    },
}

# Model suffixes. "iPhone 15" and "iPhone 15 Pro" are different products, so a one-sided word matters.
EDITIONS = frozenset(
    """pro max plus ultra mini lite se fe air slim xl xxl junior deluxe advanced elite evo neo turbo gt gti
    essential classic oled solo refill nachfuell nachfuellpack digitaledition discedition
    ii iii iv vi vii viii mk2 mk3 mkii mkiii gen1 gen2 gen3 gen4 v2 v3 v4""".split()
)

#: Those of the above that also describe products of all kinds: "Mini Mixer", "Air Fryer".
DESCRIBING_EDITIONS = frozenset(
    "mini air slim classic essential deluxe solo advanced elite junior".split()
)
#: Only right after a number: "Forerunner 255 Music", but not "Music Box".
EDITIONS_OF_A_MODEL = frozenset("music solar saphir sapphire cellular lte".split())

# --- what a number counts ---------------------------------------------------------------------------
FEATURES: dict[str, str] = {}
for _feature, _names in {
    "magnification": "fach facher fache fachen faches",
    "modes": "modi modus modes betriebsarten",
    "levels": "stufen stufig stufige stufiger level levels gaenge",
    "spray patterns": "strahlarten",
    "functions": "funktionen functions",
    "programmes": "programme programmen programs",
    "colours": "farben colors colours",
    "languages": "sprachen",
    "compartments": "faecher faechern",
    "shelves": "ebenen etagen boeden tiers",
    "drawers": "schubladen",
    "ports": "port ports",
    "channels": "kanal kanaele channel channels",
    "persons": "personen persons",
    "LEDs": "leds",
    "layers": "lagen lagig lagige",
    "burners": "flammig flammige flammiger",
}.items():
    FEATURES.update(dict.fromkeys(_names.split(), _feature))
#: Features by which versions of a product differ. Others are just described or not.
DECISIVE_FEATURES = frozenset(
    ("compartments", "shelves", "drawers", "ports", "channels", "persons", "LEDs", "burners")
)

# --- which measure tells versions of a product apart ------------------------------------------------
#: Goods that are sold in several lengths, sizes and so on, as endings of German compounds. For all
#: other goods a measure that only one title mentions is a detail.
SIZED_GOODS: dict[str, tuple[str, ...]] = {
    _kind: tuple(_words.split())
    for _kind, _words in {
        "length": """kabel cable leitung verlaengerung schlauch hose seil kette band gurt guertel rohr stange
            armband halskette collier fusskette leiste profil strip streifen schiene draht schnur kordel leiter bett koerbchen hundeleine
            schleppleine waescheleine leine teppich laeufer matte topf pfanne deckel abdeckung abdeckhaube kopfteil plane folie netz""",
        "dimensions": """bettwaesche bezug laken teppich laeufer matte vorhang vorhaenge gardine rollo plissee
            jalousie rahmen bild bilder leinwand poster spiegel plane folie netz matratze topper karton
            abdeckung abdeckhaube abdeckplane kopfteil druck wandkunst korb
            beutel tuch tuecher tischdecke wolldecke kuscheldecke bett koerbchen platte fliesen aufkleber
            sticker schild umschlaege segel zelt pavillon auflage""",
        "content": """creme lotion shampoo duschgel haargel gel spuelung seife parfum parfuem edt edp duft oel
            spray serum pulver powder protein kaffee tee tea futter leckerli wandfarbe lackfarbe acrylfarbe
            lack lasur kleber reiniger waschmittel spuelmittel duenger gewuerz honig sirup saft wein whisky
            gin schokolade bonbons samen blumenerde salz wachs paste salbe balsam flasche bottle dose becher
            trockenfrucht trockenfruechte nuesse mandeln muesli riso reis nudeln pasta mehl zucker schokolinsen
            tasse kanister eimer tonne topf rucksack backpack koffer hantel kettlebell gewicht gewichte""",
        "inch": """monitor bildschirm display fernseher tv notebook laptop tablet tasche huelle case sleeve
            reifen schlauch felge rad fahrrad koffer armband halskette kette collier fusskette folie halterung schluessel nuss""",
        "electric": """lampe leuchtmittel birne strahler spot roehre netzteil ladegeraet charger adapter trafo
            treiber wechselrichter akku batterie batterien strip panel""",
    }.items()
}
_WHOLE_WORDS = frozenset("wein leine gel tee tea gin tv rad edt edp nuss hose spot".split())


def sold_by(kind: str, words: Iterable[str]) -> bool:
    """Whether one of the words names goods whose versions differ in this measure."""
    return any(
        word == goods
        or (goods not in _WHOLE_WORDS and word.endswith((goods, f"{goods}n", f"{goods}s")))
        for word in words
        if word not in GENERIC
        for goods in SIZED_GOODS[kind]
    )


#: Ends of words that name goods, so "Riemchensandale" at the start of a title is no brand.
_GOODS = tuple(
    """sandale sandalen schuh schuhe stiefel stiefeletten sneaker pantoffeln hausschuhe hose hosen jeans shirt
    hemd bluse kleid kleider rock jacke weste mantel pullover pulli cardigan socke socken struempfe strumpfhose
    slip unterhose pyjama schlafanzug bademantel muetze schal handschuhe guertel kostuem lampe lampen leuchte
    leuchten laterne stuhl stuehle tisch regal schrank kommode sofa sessel hocker kissen decke decken spiegel uhr
    wecker waage halter halterung staender haken ringe schraube schrauben duebel naegel bohrer zange messer schere
    saege schrauber schluessel hammer mixer maschine kocher ofen grill spiel spielzeug puzzle puppe figur ball
    korb box kiste beutel pumpe ventil motor schalter stecker buchse sensor halskette armband ohrringe anhaenger
    kette brille geldboerse portemonnaie spender buerste buersten pinsel rolle rollen besteck teller glaeser
    schuessel schale vase girlande luftballons kerze kerzen aufbewahrung organizer abdeckung zubehoer""".split()
)


def names_goods(word: str) -> bool:
    return word.endswith(_GOODS) or any(sold_by(kind, [word]) for kind in SIZED_GOODS)


#: Names of a choice that only changes the look: "Farbe", "Motiv".
IS_LOOK = re.compile(r"farb|colou?r|motiv|muster|design")

#: After "für" these do not name a device that the product has to fit.
PEOPLE_AND_PLACES = frozenset(
    """kinder kind kids kleinkinder babys baby neugeborene jungen maedchen jungs teenager jugendliche
    erwachsene damen herren frauen maenner senioren anfaenger profis familie freunde sie ihn hunde hund
    katzen katze haustiere voegel wildvoegel kaninchen hamster buero zuhause haus haushalt kueche garten
    balkon terrasse schlafzimmer wohnzimmer badezimmer bad kinderzimmer esszimmer flur keller garage
    camping reise reisen urlaub strand sport fitness yoga outdoor indoor unterwegs party weihnachten
    ostern geburtstag geburtstage hochzeit kaffee tee wand decke seitenschlaefer""".split()
)

# Words that make a title about an accessory, a part or packaging instead of the main product.
PART_MARKERS = frozenset(
    """ersatz ersatzteil ersatzteile ersatzakku ersatzfilter ersatzkopf ersatzkoepfe zubehoer spare replacement
    schutzhuelle huelle case cover etui schutzfolie panzerglas schutzglas ladekabel ladegeraet netzteil charger
    akku halterung holder staender adapter aufsatz aufsteckbuersten armband strap ersatzarmband dichtung filter
    folie skin sticker aufkleber anleitung handbuch manual tasche bag koffer""".split()
)
EMPTY_BOX = frozenset(
    "leerkarton leerverpackung leerbox emptybox karton-leer defekt bastler ersatzteilspender".split()
)

# "Hülle für iPhone 15": the words after these markers name a compatible device, not the product.
COMPAT_MARKERS = frozenset("fuer for passend kompatibel compatible passt geeignet fits".split())

BUNDLE_MARKERS = frozenset(
    "bundle inkl inklusive incl including samt sparset komplettset plus-zubehoer".split()
)

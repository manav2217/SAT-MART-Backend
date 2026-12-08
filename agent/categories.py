"""
Picks an app category for a Turnover Center item.

Most SAT MART items have no category in TOC, so we work it out in this order:
  1. The category typed in TOC (e.g. "PERSONAL CARE", "TOOTHPEST"), mapped to ours.
     Only ~455 items have one, but it is the owner's own choice.
  2. HSN code (GST tariff code): 6-digit, then 4-digit heading, then 2-digit chapter.
     About half the items have one; "00"/"0" means "not filled in".
  3. Keywords in the item name (English and common Gujarati transliterations).
  4. "Others".

Only NEW items get this category; after that the owner can change it in the
dashboard and the sync never overwrites it.
"""
from __future__ import annotations

import re

# App categories, in the order the owner will probably want them.
STAPLES = "Atta, Rice & Dal"
OIL = "Oil & Ghee"
MASALA = "Masala & Spices"
DRY_FRUITS = "Dry Fruits & Nuts"
SUGAR = "Sugar, Salt & Jaggery"
TEA = "Tea & Coffee"
DAIRY = "Dairy"
BISCUITS = "Biscuits & Bakery"
SNACKS = "Snacks & Namkeen"
READY = "Ready to Cook & Eat"
SWEETS = "Chocolates & Sweets"
MUKHWAS = "Mukhwas & Pan"
DRINKS = "Beverages"
PERSONAL = "Personal Care"
BABY = "Baby Care"
HOME = "Home Care & Cleaning"
POOJA = "Pooja Needs"
HEALTH = "Health & Ayurveda"
KITCHEN = "Kitchen & Household"
STATIONERY = "Stationery"
OTHERS = "Others"

ALL = [STAPLES, OIL, MASALA, DRY_FRUITS, SUGAR, TEA, DAIRY, BISCUITS, SNACKS, READY,
       SWEETS, MUKHWAS, DRINKS, PERSONAL, BABY, HOME, POOJA, HEALTH, KITCHEN, STATIONERY, OTHERS]

# HSN 6-digit sub-headings that differ from their heading.
HSN6 = {
    "330741": POOJA,                                 # agarbatti (rest of 3307 is deodorant etc.)
    "340120": HOME,                                  # laundry soap bars
}

# HSN 4-digit headings that differ from their chapter.
HSN4 = {
    "0401": DAIRY, "0402": DAIRY, "0403": DAIRY, "0405": OIL, "0406": DAIRY,
    "0409": SUGAR,                                   # honey
    "0713": STAPLES,                                 # dried pulses (dal)
    "0801": DRY_FRUITS, "0802": DRY_FRUITS, "0806": DRY_FRUITS, "0813": DRY_FRUITS,
    "0901": TEA, "0902": TEA,
    "1202": DRY_FRUITS,                              # groundnuts (sing)
    "1704": SWEETS,                                  # sugar confectionery
    "1806": SWEETS,
    "1901": BABY,                                    # infant food, malt drinks mix
    "1902": READY,                                   # noodles, pasta, vermicelli
    "1904": READY,                                   # cornflakes, poha, puffed rice
    "1905": BISCUITS,
    "2101": TEA,                                     # instant coffee / tea extracts
    "2103": READY,                                   # sauces, ketchup, mixed masala
    "2106": SNACKS,                                  # namkeen, mixes
    "2201": DRINKS, "2202": DRINKS,
    "2501": SUGAR,                                   # salt
    "3004": HEALTH,
    "3006": PERSONAL,
    "3306": PERSONAL,                                # toothpaste, mouthwash
    "3401": PERSONAL,                                # bath soap
    "3402": HOME,                                    # detergents
    "3405": HOME,                                    # polishes (shoe, floor)
    "3406": POOJA,                                   # candles
    "3605": POOJA,                                   # matches
    "3808": HOME,                                    # mosquito repellent, insecticide
    "4818": PERSONAL,                                # tissue, toilet paper
    "4820": STATIONERY,
    "9603": PERSONAL,                                # toothbrush
    "9608": STATIONERY, "9609": STATIONERY,          # pens, pencils
    "9615": PERSONAL,                                # combs
    "9619": PERSONAL,                                # sanitary pads, diapers
}

HSN2 = {
    "04": DAIRY, "07": STAPLES, "08": DRY_FRUITS, "09": MASALA, "10": STAPLES,
    "11": STAPLES, "12": STAPLES, "13": MASALA, "15": OIL, "17": SUGAR, "18": SWEETS,
    "19": BISCUITS, "20": READY, "21": SNACKS, "22": DRINKS, "25": SUGAR,
    "30": HEALTH, "33": PERSONAL, "34": HOME, "36": POOJA, "38": HOME,
    "39": KITCHEN, "40": KITCHEN, "44": KITCHEN, "48": STATIONERY, "63": KITCHEN,
    "69": KITCHEN, "70": KITCHEN, "73": KITCHEN, "74": KITCHEN, "76": KITCHEN,
    "82": KITCHEN, "85": KITCHEN, "96": PERSONAL,
}

# Categories typed in TOC (GlobalVals 115 / Drug group), upper-case, mapped to ours.
TOC_NAMES = {
    "PERSONAL CARE": PERSONAL, "SHAMPOO": PERSONAL, "CONDITIONER": PERSONAL,
    "SERUM": PERSONAL, "HANDWASH": PERSONAL, "FASH WASH": PERSONAL, "FACE WASH": PERSONAL,
    "TOOTHPASTE": PERSONAL, "TOOTHPEST": PERSONAL, "PASTE": PERSONAL, "COSMETICS": PERSONAL,
    "HAIR COLOUR": PERSONAL, "HAIR OIL": PERSONAL, "TALC": PERSONAL, "HAIR CARE": PERSONAL,
    "ORAL CARE": PERSONAL, "SKIN CARE": PERSONAL, "PERSONAL HYGIENE": PERSONAL,
    "DEOS & PERFUMES": PERSONAL, "SHAVING NEEDS": PERSONAL,
    "STAPLES": STAPLES, "GROCERY": STAPLES, "RICE": STAPLES, "RICE & RICE PRODUCTS": STAPLES,
    "FLOURS & SOOJI": STAPLES, "FLOUR": STAPLES, "DALS & PULSES": STAPLES,
    "OIL": OIL, "EDIBLE OILS & GHEE": OIL,
    "MASALA": MASALA, "SPICES": MASALA, "MASALAS & SPICES": MASALA,
    "SUGAR": SUGAR,
    "TEA": TEA, "TEA & COFFEE": TEA,
    "DAIRY & BAKERY": DAIRY,
    "BISCUIT": BISCUITS, "BISCUITE": BISCUITS,
    "SNACK & BRANDED FOODS": SNACKS, "NAMKIN": SNACKS, "BRANDED FOOD": SNACKS,
    "FOOD": READY, "READY TO EAT & COOK": READY, "SAUCE": READY, "KETCHAP": READY,
    "CHOCOLATES & SWEETS": SWEETS,
    "BEVERAGES": DRINKS, "DRINKS": DRINKS, "SODA": DRINKS,
    "BABY CARE": BABY,
    "HOME CARE": HOME, "HOUSEHOLD": HOME, "CLENNER": HOME, "CLEANER": HOME,
    "DETERGENTS": HOME, "TOILET CLEANER": HOME, "REPELLENTS & FRESHENERS": HOME,
    "SHOE CARE": HOME,
    "POOJA": POOJA, "POOJA NEEDS": POOJA,
    "OTC": HEALTH, "AYURVEDIC FOOD": HEALTH, "KATHOD": HEALTH,
    "DRY FRUITS": DRY_FRUITS, "DRY FRUITS & NUTS": DRY_FRUITS,
}

# Name keywords, checked in this order (more specific first). Whole words only.
KEYWORDS: list[tuple[str, list[str]]] = [
    (BABY, ["diaper", "diapers", "cerelac", "johnson baby", "baby"]),
    (POOJA, ["agarbatti", "agarbati", "dhoop", "dhup", "kapur", "camphor", "diva", "vat",
             "kanku", "kumkum", "abil", "gulal", "pooja", "puja", "match box", "matchbox",
             "diya", "candle", "candles", "cotton wicks", "silver leaves", "chandan",
             "aggarbati", "aggarbatti", "agarbathi", "batti"]),
    (HOME, ["detergent", "surf", "rin", "tide", "ariel", "wheel", "nirma", "ghadi", "vim",
            "pril", "harpic", "lizol", "phenyl", "colin", "odonil", "goodknight", "all out",
            "mortein", "hit", "naphthalene", "scrubber", "dishwash", "cleaner", "bleach",
             "napthalene", "naphthalene ball", "dish wash", "dishwasher", "clean", "floor", "toilet", "glass cleaner", "air freshener", "freshener", "ujala", "robin", "safewash", "comfort", "fabric",
             "dish", "wiper", "car freshener", "car gel"]),
    (PERSONAL, ["shampoo", "conditioner", "soap", "facewash", "face wash", "toothpaste",
                "toothbrush", "brush", "cream", "lotion", "talc", "face powder", "deo", "perfume",
                "hair oil", "kesh", "colgate", "pepsodent", "closeup", "dabur red",
                "sensodyne", "lux", "lifebuoy", "dettol", "santoor", "dove", "pears",
                "nivea", "vaseline", "ponds", "himalaya", "sanitary", "whisper", "stayfree",
                "razor", "blade", "gillette", "comb", "handwash", "sanitizer", "mehndi",
                "henna", "hair colour", "hair color", "kajal", "lipstick", "serum",
             "smp", "head", "shoulders", "pantene", "sunsilk", "loreal", "streax", "gatsby", "fogg", "fiama", "nycil", "aloe", "vera", "gel", "parachut", "parachute", "fnd", "fair", "crm", "toner", "body", "spray", "charliee", "sandal", "neem", "cotton buds", "face", "wash", "clinic", "tresemme", "garnier", "lakme", "boroline", "glycerin", "moisturiser", "sunscreen", "scrub", "wax", "hair", "nail", "sindoor",
             "aritha", "reetha", "shikakai", "hairika"]),
    (TEA, ["tea", "chai", "coffee", "nescafe", "bru", "wagh bakri", "taj mahal", "tata tea",
             "red label", "society", "girnar"]),
    (DAIRY, ["milk", "doodh", "dahi", "curd", "butter", "paneer", "cheese", "amul taaza",
             "chhash", "buttermilk", "lassi", "shrikhand", "malai",
             "vadilal", "ice cream", "cone", "kulfi", "havmor", "ghee butter"]),
    (OIL, ["oil", "tel", "ghee", "ghi", "vanaspati", "dalda"]),
    (SUGAR, ["sugar", "khand", "sakar", "gol", "jaggery", "salt", "mithu", "namak", "honey",
             "madh", "mishri", "sakar",
             "sendha", "rock salt", "sindhav", "goal"]),
    (MUKHWAS, ["mukhwas", "mukhvas", "pan", "paan", "jirasar", "gotli", "dhanadal",
               "dhana dal", "supari", "pan shot", "meetha pan", "sopari", "elaichi dana",
               "saunf mix", "variyali mix", "amla candy", "hajmola"]),
    (MASALA, ["masala", "haldi", "turmeric", "marchu", "mirchi", "chilli", "chili", "jeeru",
              "jeera", "cumin", "rai", "mustard", "methi", "dhana", "dhaniya", "coriander",
              "hing", "asafoetida", "elaichi", "elchi", "cardamom", "lavang", "clove",
              "tajj", "dalchini", "cinnamon", "mari", "pepper", "ajmo", "ajwain", "variyali",
              "saunf", "sunth", "kalonji", "til", "sesame", "kasuri", "garam",
             "tal", "khaskhas", "khus khus", "amchur", "javantri", "jaiphal", "elacha", "laving", "jiru", "shajiru", "taj", "lasan", "garlic", "aamli", "imli", "kokam", "kashmiri", "pulav", "pav bhaji", "sambhar", "rasam", "biryani", "kitchen king", "everest", "mdh", "badshah", "rmd", "black salt", "sanchal",
             "badiyan", "chakri phool", "star anise"]),
    (STAPLES, ["atta", "aata", "lot", "flour", "maida", "besan", "suji", "sooji", "rava",
               "rice", "chokha", "basmati", "kolam", "dal", "daal", "toor", "tuver", "moong",
               "mag", "chana", "chana dal", "masoor", "urad", "adad", "rajma", "chola",
               "vatana", "poha", "pauva", "wheat", "ghau", "bajri", "jowar", "juvar",
               "sabudana", "makai",
             "moraiya", "morayo", "sago", "ragi", "daliya", "dalia", "barley", "jav", "kalathi", "kodri", "kaboli", "kabuli", "soya", "chana mosambi", "vatana", "valor", "math", "kulthi", "nagli", "quinoa", "millet",
             "kamod", "kolam", "jirasar rice", "surti kolam"]),
    (DRY_FRUITS, ["kaju", "cashew", "badam", "almond", "pista", "pistachio", "kismis",
                  "raisin", "akhrot", "walnut", "anjeer", "anjir", "khajur", "dates",
                  "makhana", "sing", "groundnut", "peanut", "dry fruit",
             "kismish", "kharek", "kharak", "dried", "magajtari", "magaj", "charoli", "seeds", "seed", "dry fruts", "dryfruits", "dryfruts", "blueberry", "cranberry", "alsi", "flax", "topra", "copra", "happilo", "roasted", "fig", "apricot", "gundar", "gond", "chia", "sunflower", "watermelon",
             "munakka", "date", "anjir", "kaju katli"]),
    (BISCUITS, ["biscuit", "biscuits", "cookie", "cookies", "rusk", "toast", "khari",
                "bread", "cake", "parle", "britannia", "sunfeast", "oreo", "marie",
                "good day", "bourbon", "monaco", "hide & seek",
             "digestive", "mcvities", "unibic", "nankhatai", "wafer", "crackjack", "hide", "seek", "jim jam", "50 50", "krackjack", "treat", "dark fantasy"]),
    (SWEETS, ["chocolate", "choco", "dairy milk", "kitkat", "5 star", "munch", "candy",
              "toffee", "eclairs", "mithai", "sweet", "peda", "barfi", "chikki",
             "jelly", "lollipop", "gems", "perk", "kitkat", "snickers", "bar one", "chokdi", "mango bite", "pulse", "alpenliebe", "center fresh", "gum", "halwa", "laddu", "soan papdi",
             "revdi", "sakariya", "jamun", "gulab jamun", "rasgulla", "petha"]),
    (SNACKS, ["namkeen", "namkin", "chips", "wafers", "kurkure", "lays", "bingo", "sev",
              "gathiya", "ganthiya", "chevdo", "chevda", "bhujia", "mixture", "farsan",
              "khakhra", "papad", "fryums", "popcorn", "mamra", "chakri",
             "puri", "farsi", "bhel", "kachori", "ratlami", "balaji", "haldirams", "haldiram", "bikaji", "vadi", "khichiya", "khakhara", "bhakharwadi", "farali", "makhana", "nachos", "pringles", "uncle chips", "moong dal"]),
    (READY, ["maggi", "noodles", "pasta", "vermicelli", "sevai", "ketchup", "sauce",
             "pickle", "athanu", "achar", "jam", "soup", "instant", "ready", "mix",
             "cornflakes", "oats", "muesli", "vinegar", "papad",
             "chutney", "pazzta", "french fries", "fries", "hyfun", "frozen", "mayo", "mayonnaise", "spread", "peanut butter", "kissan", "knorr", "ching", "yippee", "top ramen", "macaroni", "custard", "jelly crystal", "baking", "yeast", "essence", "corn flour", "cornflour",
             "gorkeri", "chhundo", "methiya", "nilons", "ajino", "ajinomoto", "khichdi", "lapshi", "upma", "dhokla", "handvo", "idli", "dosa"]),
    (DRINKS, ["juice", "cold drink", "soda", "pepsi", "coca", "coke", "thums up", "sprite",
              "fanta", "maaza", "frooti", "slice", "limca", "red bull", "sharbat",
              "rasna", "tang", "horlicks", "bournvita", "boost", "complan", "water",
             "bourn", "real", "paper boat", "glucon", "glucose", "electral", "energy drink", "kokum sharbat", "rooh afza", "roohafza", "mojito"]),
    (HEALTH, ["churna", "churan", "chyawanprash", "ayurvedic", "musli", "kamarkash",
              "isabgol", "triphala", "ashwagandha", "giloy", "kadha", "tablet", "syrup",
              "balm", "vicks", "zandu", "iodex", "moov", "volini", "eno", "hajmola",
             "amla", "aloe juice", "honey", "kadha", "dabur", "patanjali", "baidyanath", "gulkand", "harde", "ajwain ark", "ark"]),
    (KITCHEN, ["foil", "container", "bottle", "tiffin", "steel", "plastic", "bucket",
               "mop", "broom", "zadu", "bag", "glass", "plate", "spoon", "knife",
               "lighter", "bulb", "battery", "cell",
             "paper", "cup", "cups", "roll", "tissue", "napkin", "plates", "dona", "straw", "toothpick", "ziplock", "garbage", "match"]),
    (STATIONERY, ["pen", "pencil", "notebook", "eraser", "sharpener", "register",
                  "glue", "tape", "stapler",
             "doms", "fevi", "fevicol", "fevikwik", "camlin", "natraj", "apsara", "classmate", "crayon", "marker", "scale"]),
]

_NO_HSN = {"", "0", "00", "0000", "00000000"}
_KEYWORD_RES = [
    (cat, re.compile(r"\b(?:" + "|".join(re.escape(w) for w in words) + r")\b"))
    for cat, words in KEYWORDS
]


def _hsn_digits(hsn) -> str:
    return re.sub(r"\D", "", str(hsn or ""))


def from_hsn(hsn) -> str | None:
    d = _hsn_digits(hsn)
    if d in _NO_HSN or set(d) == {"0"}:
        return None
    if len(d) >= 6 and d[:6] in HSN6:
        return HSN6[d[:6]]
    if len(d) >= 4 and d[:4] in HSN4:
        return HSN4[d[:4]]
    if len(d) >= 2:
        return HSN2.get(d[:2])
    return None


def from_toc_name(name) -> str | None:
    if not name:
        return None
    key = re.sub(r"\s+", " ", str(name)).strip().upper()
    if key in ("", "NA", "N/A", "-", "Q"):
        return None
    return TOC_NAMES.get(key)


def from_keywords(item_name) -> str | None:
    text = re.sub(r"[^a-z0-9& ]+", " ", str(item_name or "").lower())
    for cat, pattern in _KEYWORD_RES:
        if pattern.search(text):
            return cat
    return None


def categorize(item_name, hsn=None, toc_group=None) -> str:
    """App category for one item. Never returns None."""
    return (from_toc_name(toc_group)
            or from_hsn(hsn)
            or from_keywords(item_name)
            or OTHERS)

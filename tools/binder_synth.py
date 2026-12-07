"""Seeded synthetic row-binding data with controlled semantic near-misses."""

from __future__ import annotations

import random
from typing import Any

from tools.binder_dataset import stable_id

REASON_INCLUDE = "synthetic_constraint_satisfied"
BRANDS = ["Anker", "Oral-B", "Nike", "Sony", "Belkin", "Logitech"]
PRODUCTS = {
    "charging cable": ("cable", ["charging cable", "USB-C cable"]),
    "toothbrush heads": ("brush heads", ["toothbrush heads", "replacement brush heads"]),
    "running shoes": ("shoes", ["running shoes", "trainers"]),
    "wireless headphones": ("headphones", ["wireless headphones", "over-ear headphones"]),
}
ASPECTS = {
    "customer service": {
        "positive": ["support never answered my emails", "customer service was unhelpful", "I could not get help from support"],
        "negative": ["customer service was excellent", "support solved it quickly", "I have no complaint about support"],
        "unrelated": ["the box arrived late", "the color is nice", "setup was confusing"],
    },
    "battery life": {
        "positive": ["the battery drains before lunch", "battery life is much too short", "it needs charging every few hours"],
        "negative": ["the battery lasts all week", "battery life is not a problem", "it holds a charge well"],
        "unrelated": ["the case feels cheap", "the buttons are loud", "the screen is bright"],
    },
    "print quality": {
        "positive": ["prints look faded and streaky", "the print quality is poor", "photos come out blurry"],
        "negative": ["print quality is crisp", "I do not have print quality issues", "text looks sharp"],
        "unrelated": ["it is bulky", "the price increased", "shipping was fast"],
    },
}


def field(value: Any) -> dict[str, Any]:
    return {"text": str(value), "value": value, "unit": None, "state": {}}


def row(key: str, values: dict[str, Any]) -> dict[str, Any]:
    return {"key": key, "key_quality": "synthetic", "fields": {k: field(v) for k, v in values.items()}}


def base_record(template: str, goal: str, collection: dict[str, Any], group: str) -> dict[str, Any]:
    return {"source": "synthetic", "family": f"synthetic:{template}", "task": template, "goal": goal,
            "subgoal": "select rows that satisfy the goal constraints", "output_schema": None,
            "collection": collection, "coverage": {"complete": True, "required": True}, "group_id": group}


def emit(base: dict[str, Any], item: dict[str, Any], include: bool | None, reason: str, near: str = "") -> dict[str, Any]:
    rec = dict(base)
    rec["row"] = item
    rec["label"] = {"include": include, "abstain": include is None, "reason_code": reason}
    if near:
        rec["near_miss_type"] = near
    rec["id"] = stable_id(base["group_id"], item["key"], reason, include)
    return rec


def catalog_rows(rng: random.Random, brand: str, product: str, price_cap: int, rating_min: int) -> list[dict[str, Any]]:
    noun, aliases = PRODUCTS[product]
    alias = rng.choice(aliases)
    price = price_cap - rng.randint(2, 8)
    other_product = rng.choice([name for name in PRODUCTS if name != product])
    other_alias = rng.choice(PRODUCTS[other_product][1])
    other_brand = rng.choice([name for name in BRANDS if name != brand])
    genuine = rng.choice(["Genuine ", ""])
    rows = [
        row("target", {"title": f"{genuine}{brand} {alias} 2m", "price": price, "rating": rating_min + 0.4}),
        row("compatible", {"title": f"Compatible with {brand} {alias} 2m", "price": price - 3, "rating": 4.8}),
        row("offbrand", {"title": f"{other_brand} {alias} 2m", "price": price - 1, "rating": rating_min + 0.3}),
        row("other_product", {"title": f"{brand} {other_alias}", "price": price - 1, "rating": rating_min + 0.2}),
        row("accessory", {"title": f"{brand} {alias} carrying case", "price": price - 1, "rating": 4.7}),
        row("bundle", {"title": f"{brand} {alias} 2m bundle of 3", "price": price - 2, "rating": 4.6}),
        row("expensive", {"title": f"{brand} {alias} premium", "price": price_cap + 5, "rating": 4.9}),
        row("low_rating", {"title": f"{brand} {alias} basic", "price": price - 4, "rating": rating_min - 0.5}),
    ]
    rng.shuffle(rows)
    return rows


def catalog_case(rng: random.Random, index: int) -> list[dict[str, Any]]:
    brand, product = rng.choice(BRANDS), rng.choice(list(PRODUCTS))
    price_cap, rating_min = rng.choice([20, 25, 40, 60]), rng.choice([3, 4])
    goal = rng.choice([
        f"Find genuine {brand} {product} under ${price_cap} with at least {rating_min} stars; exclude accessories, compatible-only items, and bundles.",
        f"Which single genuine {brand} {product} cost less than ${price_cap} and have a rating of {rating_min} stars or higher?",
    ])
    collection = {"label": "Search results", "kind": "catalog", "columns": ["title", "price", "rating"]}
    base = base_record("catalog_boundary", goal, collection, f"synth:catalog:{index}")
    out = []
    for item in catalog_rows(rng, brand, product, price_cap, rating_min):
        key = item["key"]
        labels = {
            "target": (True, REASON_INCLUDE, ""),
            "compatible": (False, "compatible_not_genuine", "genuine_brand_vs_compatible"),
            "offbrand": (False, "brand_mismatch", "genuine_brand_vs_compatible"),
            "other_product": (False, "product_type_mismatch", "product_type_boundary"),
            "accessory": (False, "product_vs_accessory", "product_vs_accessory"),
            "bundle": (False, "bundle_not_single", "bundle_vs_single"),
            "expensive": (False, "price_above_threshold", "price_threshold"),
            "low_rating": (False, "rating_below_threshold", "rating_threshold"),
        }
        out.append(emit(base, item, *labels[key]))
    return out


def review_rows(rng: random.Random, aspect: str) -> list[dict[str, Any]]:
    spec = ASPECTS[aspect]
    rows = []
    for index, text in enumerate(spec["positive"][:2]):
        rows.append(row(f"pos{index}", {"author": f"Reviewer {index}", "content": text, "rating": 2}))
    rows.append(row("negated", {"author": "Happy User", "content": rng.choice(spec["negative"]), "rating": 5}))
    rows.append(row("unrelated", {"author": "Other User", "content": rng.choice(spec["unrelated"]), "rating": 3}))
    duplicate = dict(rows[0])
    duplicate["key"] = "duplicate"
    rows.append(duplicate)
    rng.shuffle(rows)
    return rows


def review_case(rng: random.Random, index: int) -> list[dict[str, Any]]:
    aspect = rng.choice(list(ASPECTS))
    goal = rng.choice([
        f"Which reviewers complain about {aspect}?",
        f"List reviewer names whose reviews mention problems with {aspect}.",
    ])
    collection = {"label": "Customer Reviews", "kind": "reviews", "columns": ["author", "content", "rating"]}
    base = base_record("review_aspect", goal, collection, f"synth:review:{index}")
    out = []
    for item in review_rows(rng, aspect):
        key = item["key"]
        include = key.startswith("pos") or key == "duplicate"
        reason = "aspect_affirmed" if include else ("aspect_negated" if key == "negated" else "aspect_not_relevant")
        near = "duplicate" if key == "duplicate" else ("negation" if key == "negated" else "")
        out.append(emit(base, item, include, reason, near))
    return out


def order_case(rng: random.Random, index: int) -> list[dict[str, Any]]:
    product = rng.choice(["framed print", "desk lamp", "office chair"])
    color, size = rng.choice(["blue", "green", "black"]), rng.choice(["16 in x 24 in", "small", "large"])
    goal = f"What {rng.choice(['color', 'size'])} was the purchased {product}?"
    rows = [
        row("target", {"product": product, "option-color": color, "option-size": size, "price": 29.99}),
        row("other_variant", {"product": product, "option-color": "red", "option-size": "12 in x 18 in", "price": 19.99}),
        row("other_product", {"product": "poster tube", "option-color": color, "option-size": size, "price": 9.99}),
    ]
    rng.shuffle(rows)
    collection = {"label": "Items Ordered", "kind": "order_items", "columns": ["product", "option-color", "option-size", "price"]}
    base = base_record("order_variant", goal, collection, f"synth:order:{index}")
    return [emit(base, item, item["key"] == "target", "purchased_variant" if item["key"] == "target" else "wrong_order_item",
                 "product_type_boundary" if item["key"] == "other_product" else "") for item in rows]


def file_case(rng: random.Random, index: int) -> list[dict[str, Any]]:
    ext, size_cap = rng.choice(["pdf", "csv", "png"]), rng.choice([2, 5, 10])
    goal = f"Select {ext.upper()} files smaller than {size_cap} MB that were modified after 2026-01-01."
    rows = [
        row("target", {"name": f"report.{ext}", "type": ext, "size_mb": size_cap - 1, "modified": "2026-02-03"}),
        row("wrong_type", {"name": f"report.{ext}x", "type": ext + "x", "size_mb": size_cap - 1, "modified": "2026-02-03"}),
        row("too_large", {"name": f"archive.{ext}", "type": ext, "size_mb": size_cap + 4, "modified": "2026-02-03"}),
        row("too_old", {"name": f"old.{ext}", "type": ext, "size_mb": size_cap - 1, "modified": "2025-11-20"}),
    ]
    rng.shuffle(rows)
    collection = {"label": "Files", "kind": "file_list", "columns": ["name", "type", "size_mb", "modified"]}
    base = base_record("file_filter", goal, collection, f"synth:file:{index}")
    reasons = {"target": (True, REASON_INCLUDE, ""), "wrong_type": (False, "type_extension_near_miss", "file_type_near_miss"),
               "too_large": (False, "size_above_threshold", "size_threshold"), "too_old": (False, "date_before_threshold", "date_threshold")}
    return [emit(base, item, *reasons[item["key"]]) for item in rows]


def settings_case(rng: random.Random, index: int) -> list[dict[str, Any]]:
    domain, setting = rng.choice(["editor", "terminal", "browser"]), rng.choice(["autosave", "shortcut", "notifications"])
    goal = f"Select enabled {domain} {setting} settings for the workspace profile."
    rows = [
        row("target", {"setting": f"{domain}.{setting}", "enabled": True, "profile": "workspace", "value": "on"}),
        row("similar_name", {"setting": f"{domain}.{setting}.advanced", "enabled": True, "profile": "workspace", "value": "on"}),
        row("wrong_profile", {"setting": f"{domain}.{setting}", "enabled": True, "profile": "user", "value": "on"}),
        row("disabled", {"setting": f"{domain}.{setting}", "enabled": False, "profile": "workspace", "value": "off"}),
    ]
    rng.shuffle(rows)
    collection = {"label": "Settings", "kind": "settings_list", "columns": ["setting", "enabled", "profile", "value"]}
    base = base_record("settings_filter", goal, collection, f"synth:settings:{index}")
    reasons = {"target": (True, REASON_INCLUDE, ""), "similar_name": (False, "setting_name_near_miss", "settings_name_near_miss"),
               "wrong_profile": (False, "wrong_settings_scope", "settings_scope"), "disabled": (False, "setting_disabled", "boolean_state")}
    return [emit(base, item, *reasons[item["key"]]) for item in rows]


def abstain_case(rng: random.Random, index: int) -> list[dict[str, Any]]:
    goal = "Find products rated at least 4 stars under $30."
    rows = [row("missing_rating", {"title": "Genuine Acme cable", "price": 19.99}),
            row("other", {"title": "Acme cable case", "price": 9.99})]
    collection = {"label": "Products", "kind": "catalog", "columns": ["title", "price"]}
    base = base_record("missing_evidence", goal, collection, f"synth:abstain:{index}")
    return [emit(base, item, None, "missing_required_column") for item in rows]


# Catalog-v2 vocabulary and generator. These rows model long marketplace result lists with exact-by-construction
# inclusion decisions; row keys are deliberately non-numeric so they cannot collide with the entity-id fence.
CATALOG_V2_BRANDS = [
    "Anker", "Sony", "Oral-B", "Nike", "Belkin", "Logitech", "Samsung", "JBL", "Philips", "Bose",
    "Cuisinart", "Keurig", "Instant Pot", "Dyson", "Shark", "LEGO", "Crayola", "Adidas", "Puma", "KitchenAid",
    "AmazonBasics", "HP", "Canon", "Brother", "Neutrogena", "Olay", "Nature Made", "Gatorade", "Brita", "Thermos",
]
CATALOG_V2_TYPES = {
    "bluetooth headphones": {"aliases": ["Bluetooth headphones", "wireless headphones", "Bluetooth headset", "wireless in-ear headphones", "noise cancelling headphones", "over-ear wireless headphones"], "attrs": ["noise cancelling", "over-ear", "sports", "hi-res"], "accessories": ["carrying case", "ear pads", "charging cable", "headphone stand"], "parts": ["replacement ear cushions", "headband repair part"]},
    "wireless earbuds": {"aliases": ["wireless earbuds", "Bluetooth earbuds", "true wireless earphones"], "attrs": ["noise cancelling", "waterproof", "small ears", "wireless charging"], "accessories": ["charging case cover", "silicone case", "ear tips", "neck strap"], "parts": ["replacement charging case", "replacement ear tips"]},
    "usb charger": {"aliases": ["USB wall charger", "USB-C charger", "USB C charger", "fast wall charger", "wireless charger", "power adapter"], "attrs": ["GaN", "dual port", "compact", "foldable plug", "20W", "30W", "fast charging"], "accessories": ["charger carrying pouch", "cable organizer", "outlet shelf"], "parts": ["replacement plug prongs", "charger housing part"]},
    "portable charger": {"aliases": ["portable charger", "power bank", "battery pack"], "attrs": ["20000mAh", "10000mAh", "fast charging", "slim", "solar"], "accessories": ["travel pouch", "protective case", "charging cable"], "parts": ["replacement battery cell", "power bank circuit board"]},
    "bluetooth speaker": {"aliases": ["Bluetooth speaker", "wireless speaker", "portable speaker"], "attrs": ["waterproof", "outdoor", "bass", "mini"], "accessories": ["speaker case", "mounting bracket", "dust cover"], "parts": ["replacement speaker grill", "battery replacement kit"]},
    "smart watch": {"aliases": ["smart watch", "fitness smartwatch", "GPS smart watch"], "attrs": ["heart rate", "GPS", "sleep tracking", "waterproof"], "accessories": ["watch band", "screen protector", "charging dock"], "parts": ["replacement watch strap pin", "battery replacement"]},
    "toothbrush heads": {"aliases": ["replacement toothbrush heads", "electric toothbrush heads", "brush heads"], "attrs": ["soft bristles", "kids", "children", "sensitive", "whitening"], "accessories": ["brush head holder", "travel case", "protective caps"], "parts": ["replacement caps", "sealed refill parts"]},
    "electric toothbrush": {"aliases": ["electric toothbrush", "rechargeable toothbrush", "sonic toothbrush"], "attrs": ["pressure sensor", "kids", "sonic", "travel case"], "accessories": ["toothbrush travel case", "brush head storage", "charger stand"], "parts": ["replacement charger base", "handle repair part"]},
    "slide slippers": {"aliases": ["slide slippers", "slide sandals", "slides"], "attrs": ["comfort", "beach", "cushioned", "athletic"], "accessories": ["shoe bag", "sandals cleaning brush", "travel pouch"], "parts": ["replacement insoles", "strap repair kit"]},
    "running shoes": {"aliases": ["running shoes", "road running shoes", "athletic running sneakers"], "attrs": ["lightweight", "trail", "cushioned", "breathable"], "accessories": ["shoe bag", "laces", "insoles", "cleaning kit"], "parts": ["replacement laces", "heel repair patch"]},
    "yoga pants": {"aliases": ["yoga pants", "high waist yoga leggings", "workout leggings"], "attrs": ["pockets", "high waist", "tummy control", "capri"], "accessories": ["gym bag", "clothing care bag", "yoga strap"], "parts": ["replacement drawstring", "fabric patch kit"]},
    "desk lamp": {"aliases": ["desk lamp", "LED desk lamp", "office table lamp"], "attrs": ["dimmable", "USB charging", "adjustable", "eye caring"], "accessories": ["lamp shade", "desk clamp", "power adapter"], "parts": ["replacement bulb", "power supply board"]},
    "coffee maker": {"aliases": ["coffee maker", "drip coffee machine", "single serve coffee maker"], "attrs": ["programmable", "compact", "thermal carafe", "single serve"], "accessories": ["coffee filter", "carafe lid", "descaling solution"], "parts": ["replacement carafe", "water reservoir part"]},
    "water bottle": {"aliases": ["water bottle", "insulated water bottle", "stainless steel bottle"], "attrs": ["insulated", "straw lid", "BPA free", "wide mouth"], "accessories": ["bottle carrier", "cleaning brush", "boot sleeve"], "parts": ["replacement lid", "gasket seal refill"]},
    "vacuum cleaner": {"aliases": ["vacuum cleaner", "cordless vacuum", "stick vacuum cleaner"], "attrs": ["cordless", "pet hair", "HEPA", "lightweight"], "accessories": ["vacuum storage bag", "floor nozzle adapter", "cleaning tool"], "parts": ["replacement filter", "battery refill kit"]},
    "kitchen knife": {"aliases": ["kitchen knife", "chef knife", "utility knife"], "attrs": ["stainless steel", "ergonomic", "sharp", "dishwasher safe"], "accessories": ["knife sheath", "blade guard", "sharpening stone"], "parts": ["replacement handle scale", "rivet repair kit"]},
    "picture frame": {"aliases": ["picture frame", "photo frame", "wall picture frame"], "attrs": ["wood", "black", "8x10", "gallery"], "accessories": ["frame hanging kit", "glass cleaner", "corner protectors"], "parts": ["replacement glass pane", "backing board part"]},
    "artificial plants": {"aliases": ["artificial plants", "fake plants", "faux greenery"], "attrs": ["indoor", "hanging", "UV resistant", "small potted"], "accessories": ["plant pot", "hanging chain", "plant stand"], "parts": ["replacement leaves", "stem repair wire"]},
    "shampoo": {"aliases": ["shampoo", "hydrating shampoo", "hair shampoo"], "attrs": ["sulfate free", "moisturizing", "color safe", "volumizing"], "accessories": ["travel bottle", "pump dispenser", "shower caddy"], "parts": ["replacement cap", "refill pouch"]},
    "sunscreen": {"aliases": ["sunscreen", "sunscreen lotion", "SPF sun screen"], "attrs": ["SPF 50", "water resistant", "mineral", "face"], "accessories": ["travel pouch", "application mitt", "beach bag"], "parts": ["replacement cap", "tube refill"]},
}
CATALOG_V2_TYPE_BRANDS = {
    "bluetooth headphones": ["Sony", "JBL", "Bose", "Anker", "Philips", "Samsung"],
    "wireless earbuds": ["Sony", "JBL", "Bose", "Anker", "Samsung", "AmazonBasics"],
    "usb charger": ["Anker", "Belkin", "Samsung", "AmazonBasics", "Philips"],
    "portable charger": ["Anker", "Belkin", "Samsung", "AmazonBasics"],
    "bluetooth speaker": ["Anker", "JBL", "Bose", "Sony", "Logitech"],
    "smart watch": ["Samsung", "Amazfit", "Fitbit", "Garmin"],
    "toothbrush heads": ["Oral-B", "Philips", "AmazonBasics"],
    "electric toothbrush": ["Oral-B", "Philips"],
    "slide slippers": ["Nike", "Adidas", "Puma"],
    "running shoes": ["Nike", "Adidas", "Puma"],
    "yoga pants": ["Nike", "Adidas", "Puma", "AmazonBasics"],
    "desk lamp": ["Philips", "AmazonBasics", "Belkin"],
    "coffee maker": ["Cuisinart", "Keurig", "Instant Pot", "KitchenAid"],
    "water bottle": ["Thermos", "Brita", "AmazonBasics"],
    "vacuum cleaner": ["Dyson", "Shark", "AmazonBasics"],
    "kitchen knife": ["Cuisinart", "KitchenAid", "AmazonBasics"],
    "picture frame": ["AmazonBasics", "MCS", "Malden"],
    "artificial plants": ["Nearly Natural", "AmazonBasics", "Bornbridge"],
    "shampoo": ["Neutrogena", "Olay", "Aveeno", "Pantene"],
    "sunscreen": ["Neutrogena", "Olay", "Coppertone", "Banana Boat"],
}
CATALOG_V2_GOAL_SURFACES = {
    "bluetooth headphones": ["bluetooth headphones", "Bluetooth headphones", "Bluetooth headset"],
    "wireless earbuds": ["wireless earbuds", "Bluetooth earbuds", "true wireless earphones"],
    "usb charger": ["usb charger", "USB chargers", "USB wall chargers"],
    "portable charger": ["portable charger", "portable chargers", "power banks"],
    "bluetooth speaker": ["bluetooth speaker", "Bluetooth speakers", "wireless speakers"],
    "smart watch": ["smart watch", "smart watches", "smartwatches"],
    "toothbrush heads": ["toothbrush heads", "brush heads", "replacement brush heads"],
    "electric toothbrush": ["electric toothbrush", "electric toothbrushes", "rechargeable toothbrushes"],
    "slide slippers": ["slide slippers", "slides", "slide sandals"],
    "running shoes": ["running shoes", "running sneakers"],
    "yoga pants": ["yoga pants", "yoga leggings"],
}


CATALOG_V2_INCOMPLETE_TYPES = {
    "bluetooth headphones": ["wired headphones", "stereo headphones", "over-ear monitor headphones"],
    "wireless earbuds": ["wired earphones", "earbuds with cable", "mono headset"],
    "usb charger": ["USB charging cable", "power cable", "charger cord"],
    "portable charger": ["wall charger", "charging cable", "battery case"],
    "bluetooth speaker": ["wired speaker", "speaker dock", "audio cable"],
    "smart watch": ["analog watch", "fitness band strap", "watch band"],
    "toothbrush heads": ["manual toothbrush", "electric toothbrush handle", "toothbrush travel set"],
    "electric toothbrush": ["manual toothbrush", "replacement toothbrush heads", "toothbrush charger"],
    "slide slippers": ["fitness shoes", "running sneakers", "casual sandals"],
    "running shoes": ["casual sneakers", "slide sandals", "walking shoes"],
    "yoga pants": ["track pants", "running shorts", "casual leggings"],
    "desk lamp": ["floor lamp", "light bulb", "wall light"],
    "coffee maker": ["coffee grinder", "kettle", "espresso pods"],
    "water bottle": ["water filter", "hydration pack", "bottle cap"],
    "vacuum cleaner": ["carpet sweeper", "vacuum hose", "cleaning brush"],
    "kitchen knife": ["knife sharpener", "cutting board", "kitchen scissors"],
    "picture frame": ["photo album", "wall poster", "frame glass"],
    "artificial plants": ["plant pots", "garden tools", "dried flowers"],
    "shampoo": ["conditioner", "hair serum", "shower gel"],
    "sunscreen": ["after sun lotion", "moisturizer", "beach towel", "lip balm", "tanning oil"],
}


CATALOG_V2_DEVICE_DISTRACTORS = {
    "bluetooth headphones": ["Bluetooth media receiver", "wireless disc player", "game console", "radio cassette player", "Bluetooth audio transmitter", "home theater receiver"],
    "wireless earbuds": ["wireless audio transmitter", "Bluetooth neckband adapter", "portable speaker", "digital media player", "microphone headset stand"],
    "usb charger": ["USB charging cable", "wireless mouse", "power strip", "portable projector", "phone protective case", "laptop docking station"],
    "portable charger": ["USB charging cable", "wall outlet adapter", "wireless mouse", "power strip", "phone battery case", "portable projector"],
    "bluetooth speaker": ["speaker mounting bracket", "wired microphone", "audio receiver", "karaoke machine accessory", "radio cassette player"],
    "smart watch": ["analog wrist watch", "fitness band strap", "heart rate chest strap", "watch display stand", "digital pedometer"],
    "toothbrush heads": ["manual toothbrush", "electric toothbrush handle", "toothpaste gift set", "toothbrush travel case", "replacement toothbrush charger"],
    "electric toothbrush": ["replacement brush heads", "manual toothbrush", "toothpaste gift set", "toothbrush travel case", "charger base"],
    "slide slippers": ["fitness shoes", "basketball shoes", "crew socks", "track pants", "casual walking shoes"],
    "running shoes": ["slide sandals", "crew socks", "basketball jersey", "track pants", "shoe cleaning kit"],
    "yoga pants": ["track jacket", "running shoes", "gym socks", "training shirt", "yoga mat"],
}

CATALOG_V2_NOISE = ["warehouse deal", "renewed edition", "holiday exclusive", "open box special"]
CATALOG_V2_MODELS = ["LX", "Pro", "Max", "Ultra", "Go", "Prime", "Air", "HD", "Plus", "Lite"]
CATALOG_V2_SCHEMA = {"type": "array", "items": {"type": "object", "properties": {"names": {"type": "array", "items": {"type": "string"}}, "min": {"type": "number", "format": "currency"}, "max": {"type": "number", "format": "currency"}}}}


def catalog_v2_goal(kind: str, brand: str, product: str, price_cap: int, attribute: str) -> str:
    if kind == "type_only":
        return (f"Provide me with the full names of all products that are {product}, excluding accessories, "
                "parts, refills and cases, and also share the price range. Return names, min and max only.")
    if kind == "genuine":
        return f"Find genuine {brand} {product}; do not select compatible-with, for-use-with, replica, accessory, part, or refill listings."
    if kind == "single_unit":
        return f"Select single-unit {brand} {product}, not bundles, multipacks, cases, accessories, parts, or refills."
    if kind == "brand_type":
        return (f"Provide me with the full names of {product} from {brand}, and also share the price range for the available models. "
                "Return names, min and max only.")
    if kind == "brand_type_attribute":
        return (f"Provide me with the full names of {brand} {product} with {attribute}, and also share the price range. "
                "Return names, min and max only.")
    return f"Select {brand} {product} under ${price_cap} with {attribute}; exclude accessories, replacement parts, refills, cases, and compatible-only products."


def brand_surface(rng: random.Random, brand: str) -> str:
    variants = [brand, brand.upper(), brand.lower(), brand.replace("-", " "), brand.replace(" ", "-")]
    return rng.choice(list(dict.fromkeys(variants)))


def marketplace_brand_title(rng: random.Random, brand: str, alias: str, attribute: str = "", single_unit: bool = False) -> str:
    letters = rng.choice(["LX", "MX", "QR", "ZP", "HD"])
    model = rng.choice([f"{rng.choice(CATALOG_V2_MODELS)}-{rng.randint(100, 999)}", f"{letters}{rng.randint(100, 9999)}"])
    line = rng.choice(["PowerLine", "Elite", "Essential", "ProSeries", "Everyday", "Advanced"])
    surface = brand_surface(rng, brand)
    embedded = ""
    if attribute and " " in alias and rng.random() < 0.4:
        head, tail = alias.rsplit(" ", 1)
        alias = f"{head} {attribute} {tail}"
    else:
        embedded = attribute
    style = rng.random()
    if style < 0.22:
        core = " ".join(part for part in [alias, "with", embedded, "by", surface, line, model] if part)
    elif style < 0.57:
        core = " ".join(part for part in [surface, line, model + ",", embedded, alias] if part)
    else:
        core = " ".join(part for part in [surface, embedded, alias + ",", line, model] if part)
    suffix = rng.choice([
        f"for Home Office Travel Daily Use ({rng.choice(['Black', 'White', 'Blue', 'Grey'])})",
        f"with Fast Charging Packaging and User Manual, {rng.randint(1, 5)} Year Support",
        f"New Upgraded Version {rng.randint(2021, 2026)} Official Store Listing",
        f"for Women Men Kids Family Use - Premium Quality",
        f"with Carrying Pouch and Quick Start Guide, {rng.choice(['Black', 'Red', 'White', 'Blue'])}",
        f"Renewed Open Box Tested - Ships in Retail Packaging",
    ])
    noise = ""
    if rng.random() < 0.45:
        safe_noise = ["warehouse deal", "renewed edition", "open box special"]
        noise = rng.choice(safe_noise if single_unit else CATALOG_V2_NOISE)
    return " ".join(part for part in [core, noise, suffix] if part)


def accessory_title(rng: random.Random, brand: str, product: str, accessory: str) -> str:
    style = rng.choice(["{acc} for {brand} {product}", "{brand} {product} {acc}", "{acc} compatible with {brand} {product}"])
    return style.format(acc=accessory.title(), brand=brand, product=product) + f" - Universal Fit Model Z{rng.randint(100, 999)}"


def compatible_title(rng: random.Random, brand: str, product: str, alias: str) -> str:
    maker = rng.choice(["ValuePlus", "PowerPro", "EverFit", "HomeMarque", "UniversalDirect"])
    style = rng.randrange(4)
    if style == 0:
        return f"Compatible with {brand} {alias}, {maker} High Capacity Alternative Model {rng.randint(1000, 9999)}"
    if style == 1:
        return f"{maker} {alias} for {brand} {product}, aftermarket replacement model {rng.randint(1000, 9999)}"
    if style == 2:
        return f"{alias} for {brand} {product}, {maker} replacement compatible edition"
    return f"For use with {brand} {alias}, {maker} aftermarket alternative"


def pack_title(rng: random.Random, brand: str, alias: str, attribute: str = "") -> str:
    count = rng.choice([2, 3, 4, 6, 8, 12])
    prefix = rng.choice(["", "Genuine ", "Official "])
    pack = rng.choice([f"{count}-Pack", f"Pack of {count}", f"Bundle of {count}", f"{count} Count Value Pack"])
    extra = f" {attribute}" if attribute else ""
    return f"{prefix}{brand} {alias}{extra} {pack}, Bulk Family Set with Free Organizer"


def catalog_v2_row(key: str, title: str, price: float, rating: float = 0.0) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "title": field(title),
        "price": {"text": f"${price:.2f}", "value": round(price, 2), "unit": "$", "state": {"currency": "USD"}},
    }
    if rating:
        percent = int(rating * 20)
        reviews = int(rating * 37 + len(title))
        fields["rating"] = {"text": f"{percent}%", "value": round(rating, 1), "unit": "stars", "state": {"of": 5, "percent": percent}}
        fields["review_count"] = {"text": f"{reviews} Reviews", "value": reviews, "unit": "reviews", "state": {}}
    return {"key": key, "key_quality": "synthetic", "fields": fields}


def type_brands(product: str) -> list[str]:
    return CATALOG_V2_TYPE_BRANDS.get(product) or CATALOG_V2_BRANDS[:8]


def catalog_v2_positive_rows(rng: random.Random, brand: str, product: str, spec: dict[str, Any], count: int,
                             price_cap: int, attribute: str, strict_attribute: bool,
                             mixed_brands: bool = False, single_unit: bool = False) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    out = []
    for index in range(count):
        row_brand = rng.choice(type_brands(product)) if mixed_brands else brand
        alias = rng.choice(spec["aliases"])
        attr = attribute if strict_attribute else (rng.choice(spec["attrs"]) if rng.random() < 0.5 else "")
        title = marketplace_brand_title(rng, row_brand, alias, attr, single_unit)
        price = max(4.0, price_cap - rng.uniform(1.0, max(2.0, price_cap * 0.45)))
        item = catalog_v2_row(f"v2p{index}", title, price, rng.uniform(3.5, 5.0))
        out.append((item, {"positive": True, "single": True, "genuine": True, "attribute": attr}))
    return out


def near_name_brand(brand: str) -> str:
    if brand == "Sony":
        return "SONYe"
    if brand == "Oral-B":
        return "Oral-Bio"
    if brand == "Nike":
        return "Nikee"
    return brand + "x"


def refill_title(rng: random.Random, brand: str, product: str, alias: str) -> str:
    words = rng.choice(["Refill for", "Replacement refill compatible with", "Refill kit for"])
    return f"{words} {brand} {alias} {product} Supply, {rng.choice(['ValuePlus', 'HomeMarque', 'EverFit'])} Aftermarket"


def device_distractor_title(rng: random.Random, brand: str, product: str) -> str:
    fallback = ["household gadget", "personal care accessory", "home utility kit"]
    device = rng.choice(CATALOG_V2_DEVICE_DISTRACTORS.get(product) or fallback)
    feature = rng.choice(["with Bluetooth", "with rechargeable battery", "with digital display", "with wireless connectivity"])
    surface = brand_surface(rng, brand)
    model = f"D{rng.randint(100, 999)}"
    suffix = rng.choice(["for Home Theater Travel Daily Use", "with Remote, Cables and User Manual", "New Upgraded Retail Version"])
    if rng.random() < 0.3:
        return f"{device} by {surface}, {feature} {model}, {suffix}"
    return f"{surface} {model}, {device} {feature}, {suffix}"


def catalog_v2_negative_row(rng: random.Random, brand: str, product: str, spec: dict[str, Any], index: int, price_cap: int, required_attribute: str = "") -> tuple[dict[str, Any], dict[str, Any]]:
    alias = rng.choice(spec["aliases"])
    kinds = ["wrong_brand", "wrong_type", "missing_attribute", "no_attribute", "device", "accessory", "part", "compatible", "pack", "expensive", "noise", "near_name", "refill"]
    kind = rng.choices(kinds, weights=[10, 18, 8, 1, 16, 14, 8, 14, 1, 1, 5, 4, 4])[0]
    other_brand = rng.choice([item for item in type_brands(product) if item != brand] or [item for item in CATALOG_V2_BRANDS if item != brand])
    if kind == "wrong_brand":
        title = marketplace_brand_title(rng, other_brand, alias, rng.choice(spec["attrs"]))
    elif kind == "wrong_type":
        other = rng.choice([name for name in CATALOG_V2_TYPES if name != product])
        title = marketplace_brand_title(rng, brand, rng.choice(CATALOG_V2_TYPES[other]["aliases"]), "")
    elif kind == "missing_attribute":
        incomplete = rng.choice(CATALOG_V2_INCOMPLETE_TYPES.get(product) or [product.rsplit(" ", 1)[-1]])
        title = marketplace_brand_title(rng, brand, incomplete, "")
    elif kind == "no_attribute":
        title = marketplace_brand_title(rng, brand, alias, "")
    elif kind == "device":
        title = device_distractor_title(rng, brand, product)
    elif kind == "accessory":
        title = accessory_title(rng, brand, product, rng.choice(spec["accessories"]))
    elif kind == "part":
        title = accessory_title(rng, brand, product, rng.choice(spec["parts"]))
    elif kind == "compatible":
        title = compatible_title(rng, brand, product, alias)
    elif kind == "near_name":
        title = marketplace_brand_title(rng, near_name_brand(brand), alias, rng.choice(spec["attrs"]))
    elif kind == "refill":
        title = refill_title(rng, brand, product, alias)
    elif kind == "pack":
        title = pack_title(rng, brand, alias, required_attribute or rng.choice(spec["attrs"]))
    elif kind == "expensive":
        title = marketplace_brand_title(rng, brand, alias, required_attribute or rng.choice(spec["attrs"]), True) + " Premium Deluxe Edition"
    else:
        title = f"Sponsored {other_brand} {rng.choice(['Universal Kit', 'Home Essential Set', 'Premium Gadget'])} {rng.randint(100, 999)}"
    price = price_cap + rng.uniform(3, 30) if kind == "expensive" else max(2.0, price_cap - rng.uniform(0, 12))
    return catalog_v2_row(f"v2n{index}", title, price, rng.uniform(2.5, 5.0)), {"kind": kind, "positive": False}


def catalog_v2_label(meta: dict[str, Any], kind: str, price: float, price_cap: int, attribute: str) -> tuple[bool, str, str]:
    sort = str(meta.get("kind") or "")
    wrong_types = {"wrong_type", "missing_attribute", "device", "accessory", "part", "compatible", "noise", "near_name", "refill"}
    if sort in wrong_types or (sort == "wrong_brand" and kind != "type_only"):
        reasons = {"wrong_brand": "brand_mismatch", "wrong_type": "product_type_mismatch", "missing_attribute": "product_type_mismatch",
                   "device": "product_type_mismatch", "accessory": "accessory_not_product", "part": "replacement_part_not_product",
                   "compatible": "compatible_not_genuine", "noise": "unrelated_row", "near_name": "brand_mismatch", "refill": "replacement_part_not_product"}
        return False, reasons[sort], "catalog_v2_" + sort
    if kind == "brand_type_attribute" and sort == "no_attribute":
        return False, "constraint_not_met", "catalog_v2_no_attribute"
    if kind == "single_unit" and sort == "pack":
        return False, "bundle_not_single", "catalog_v2_bundle"
    if kind == "price_attribute" and price >= price_cap:
        return False, "price_above_threshold", "catalog_v2_price_threshold"
    return True, REASON_INCLUDE, ""


def catalog_v2_case(rng: random.Random, index: int) -> list[dict[str, Any]]:
    product = rng.choice(sorted(CATALOG_V2_TYPES))
    spec = CATALOG_V2_TYPES[product]
    brand = rng.choice(type_brands(product))
    kind = rng.choices(["type_only", "genuine", "single_unit", "price_attribute", "brand_type", "brand_type_attribute"],
                       weights=[1, 2, 1, 1, 3, 2])[0]
    price_cap = rng.choice([15, 20, 25, 30, 40, 50, 75, 100, 150])
    attribute = rng.choice(spec["attrs"])
    row_count = rng.choice([rng.randint(50, 90), rng.randint(91, 160), rng.randint(161, 300)])
    positive_count = max(2, min(12, round(row_count * rng.uniform(0.025, 0.08))))
    strict_attribute = kind in {"price_attribute", "brand_type_attribute"}
    pairs = catalog_v2_positive_rows(rng, brand, product, spec, positive_count, price_cap, attribute, strict_attribute,
                                     mixed_brands=kind == "type_only", single_unit=kind == "single_unit")
    while len(pairs) < row_count:
        pairs.append(catalog_v2_negative_row(rng, brand, product, spec, len(pairs), price_cap, attribute if strict_attribute else ""))
    rng.shuffle(pairs)
    goal_product = rng.choice(CATALOG_V2_GOAL_SURFACES.get(product) or [product, product + "s"])
    goal = catalog_v2_goal(kind, brand_surface(rng, brand), goal_product, price_cap, attribute)
    query = goal_product if kind == "type_only" else brand_surface(rng, brand).lower()
    label = f"Search results for: '{query}'" if rng.random() < 0.65 else "Search results"
    collection_kind = "cards" if rng.random() < 0.75 else "catalog"
    collection = {"label": label, "kind": collection_kind, "columns": ["title", "price", "rating", "review_count"]}
    base = base_record("catalog_v2", goal, collection, f"synth:catalogv2:{index}")
    base["output_schema"] = CATALOG_V2_SCHEMA
    coverage = {"required": True, "seen": row_count, "matched": row_count, "pages": max(1, row_count // 36),
                "state": "loaded", "start_boundary": True, "row_limit": 10000}
    if rng.random() < 0.3:
        coverage.update({"complete": False, "total": row_count + rng.choice([36, 72, 144, 288]), "stop_reason": "time_budget"})
    else:
        coverage.update({"complete": True, "total": None if rng.random() < 0.55 else row_count, "stop_reason": "no_next"})
    base["coverage"] = coverage
    out = []
    for position, (item, meta) in enumerate(pairs):
        item["key"] = f"sv2-{index}-{position}"
        price = float(str(item["fields"]["price"]["value"]).strip("$"))
        include, reason, near = catalog_v2_label(meta, kind, price, price_cap, attribute)
        out.append(emit(base, item, include, reason, near))
    return rebalance_type_only_inclusions(out, kind)


def rebalance_type_only_inclusions(records: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    if kind != "type_only":
        return records
    for rec in records:
        reason = rec["label"]["reason_code"]
        if rec["label"]["include"] is False and reason == "bundle_not_single":
            rec["label"].update({"include": True, "reason_code": REASON_INCLUDE})
            rec.pop("near_miss_type", None)
    return records


def generate_catalog_v2_records(*, groups: int = 55, seed: int = 20261207) -> list[dict[str, Any]]:
    rng = random.Random(seed + 917)
    return [record for index in range(groups) for record in catalog_v2_case(rng, index)]


def generate_case(rng: random.Random, index: int) -> list[dict[str, Any]]:
    if index % 17 == 16:
        return abstain_case(rng, index)
    makers = [catalog_case, review_case, order_case, file_case, settings_case]
    return makers[index % len(makers)](rng, index)


def generate_synthetic_records(*, count: int = 1200, seed: int = 20261207) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    records, index = [], 0
    while len(records) < count:
        records.extend(generate_case(rng, index))
        index += 1
    return records

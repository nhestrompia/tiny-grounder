"""Step compiler: a spoken request becomes an ordered list of small typed steps.

    "open notes and add milk to my shopping list"
        -> open(app=Notes) -> go_to(place="shopping list") -> type(text="milk")

Step types (fixed): open, go_to, search, click, type, toggle, select, set_value, read, key, confirm, save, save_as,
rename, menu, replace, append, compute, copy, move, close_tab. Every text and target comes from the request's own
words; the grammar never invents text. A request the grammar cannot cover returns None and goes to the model
splitter (one json_schema call) or the model planner.

The verbs and sentence shapes are the ones people use with voice assistants in general; nothing here is written for
a particular benchmark task (tests/test_assistant.py keeps benchmark ids and phrasings out of this package).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

STEP_TYPES = ("setting", "quit", "open", "go_to", "search", "click", "type", "toggle", "select", "set_value", "read", "key", "confirm",
              "save", "save_as", "rename", "menu", "replace", "append", "compute", "copy", "move", "close_tab",
              "open_folder", "open_item", "find_file", "new_folder", "duplicate", "add_note", "add_reminder", "new_text_file",
              "timer", "alarm", "calendar_event", "new_tab", "bookmark")

# the user folders a spoken request names ("my documents", "the desktop"), by their listed name
USER_FOLDERS = {"desktop": "Desktop", "documents": "Documents", "my documents": "Documents", "downloads": "Downloads",
                "pictures": "Pictures", "photos": "Pictures", "music": "Music", "movies": "Movies", "videos": "Videos",
                "home": "Home", "home folder": "Home"}
FOLDER_WORDS = "|".join(sorted((re.escape(k) for k in USER_FOLDERS), key=len, reverse=True))
FILE_NOUN = r"(?:file|document|doc|folder)"


@dataclass
class Step:
    type: str
    args: dict[str, Any] = field(default_factory=dict)
    source: str = ""  # the words of the request this step came from

    def label(self) -> str:
        inner = ", ".join(f"{k}={v!r}" for k, v in self.args.items() if v not in (None, ""))
        return f"{self.type}({inner})"

    def record(self) -> dict[str, Any]:
        return {"type": self.type, "args": dict(self.args), "source": self.source}


# --------------------------------------------------------------------------- vocabulary (generic)

APP_ALIASES = {
    # spoken name -> (mac app, windows app)
    "notes": ("Notes", None), "reminders": ("Reminders", None), "calendar": ("Calendar", None),
    "calculator": ("Calculator", "Calculator"), "safari": ("Safari", None), "edge": (None, "Microsoft Edge"),
    "microsoft edge": (None, "Microsoft Edge"), "the browser": ("Safari", "Microsoft Edge"),
    "browser": ("Safari", "Microsoft Edge"), "web browser": ("Safari", "Microsoft Edge"),
    "settings": ("System Settings", "Settings"), "system settings": ("System Settings", "Settings"),
    "system preferences": ("System Settings", "Settings"), "control panel": (None, "Settings"),
    "finder": ("Finder", "File Explorer"), "file explorer": ("Finder", "File Explorer"),
    "explorer": (None, "File Explorer"), "files": ("Finder", "File Explorer"), "my files": ("Finder", "File Explorer"),
    "textedit": ("TextEdit", None), "text edit": ("TextEdit", None), "notepad": (None, "Notepad"),
    "a text editor": ("TextEdit", "Notepad"), "text editor": ("TextEdit", "Notepad"),
    "stickies": ("Stickies", None), "sticky notes": ("Stickies", None), "clock": ("Clock", None),
    "maps": ("Maps", None), "weather app": ("Weather", None), "the weather app": ("Weather", None),
    "stocks": ("Stocks", None), "dictionary": ("Dictionary", None), "music": ("Music", None),
    "quicktime": ("QuickTime Player", None), "quick time": ("QuickTime Player", None), "preview": ("Preview", None),
    "paint": (None, "Paint"), "ms paint": (None, "Paint"), "media player": (None, "Media Player"),
    "snipping tool": (None, "Snipping Tool"), "terminal": (None, None), "photos": ("Photos", "Photos"),
    "mail": ("Mail", None), "messages": ("Messages", None), "facetime": ("FaceTime", None),
    "app store": ("App Store", None), "font book": ("Font Book", None), "shortcuts": ("Shortcuts", None),
    "word": ("Microsoft Word", "Word"), "excel": ("Microsoft Excel", "Excel"),
}
BROWSERS = {"Safari", "Microsoft Edge", "Google Chrome", "Firefox"}

SITES = {
    # spoken site -> domain
    "youtube": "youtube.com", "you tube": "youtube.com", "google": "google.com", "bing": "bing.com",
    "wikipedia": "en.wikipedia.org", "reddit": "reddit.com", "amazon": "amazon.com", "ebay": "ebay.com",
    "twitter": "x.com", "x": "x.com", "facebook": "facebook.com", "instagram": "instagram.com",
    "linkedin": "linkedin.com", "github": "github.com", "netflix": "netflix.com", "spotify": "open.spotify.com",
    "gmail": "mail.google.com", "google maps": "google.com/maps", "maps": "google.com/maps",
    "binance": "binance.com", "coinbase": "coinbase.com", "kraken": "kraken.com", "tradingview": "tradingview.com",
    "trading view": "tradingview.com", "yahoo finance": "finance.yahoo.com", "google finance": "google.com/finance",
    "coinmarketcap": "coinmarketcap.com", "coin market cap": "coinmarketcap.com", "coingecko": "coingecko.com",
    "bbc": "bbc.com", "bbc news": "bbc.com/news", "cnn": "cnn.com", "the guardian": "theguardian.com",
    "guardian": "theguardian.com", "new york times": "nytimes.com", "the new york times": "nytimes.com",
    "hacker news": "news.ycombinator.com", "google news": "news.google.com", "imdb": "imdb.com",
    "weather.com": "weather.com", "duckduckgo": "duckduckgo.com", "stack overflow": "stackoverflow.com",
    "soundcloud": "soundcloud.com", "twitch": "twitch.tv", "pinterest": "pinterest.com", "etsy": "etsy.com",
    "walmart": "walmart.com", "target": "target.com", "best buy": "bestbuy.com", "craigslist": "craigslist.org",
    "google translate": "translate.google.com", "translate": "translate.google.com",
    "dictionary.com": "dictionary.com", "merriam webster": "merriam-webster.com", "espn": "espn.com",
}
SEARCH_TEMPLATES = {
    # domain -> search URL template ({q} is the url-encoded query)
    "youtube.com": "youtube.com/results?search_query={q}", "google.com": "google.com/search?q={q}",
    "bing.com": "bing.com/search?q={q}", "en.wikipedia.org": "en.wikipedia.org/w/index.php?search={q}",
    "reddit.com": "reddit.com/search/?q={q}", "amazon.com": "amazon.com/s?k={q}", "ebay.com": "ebay.com/sch/i.html?_nkw={q}",
    "github.com": "github.com/search?q={q}", "duckduckgo.com": "duckduckgo.com/?q={q}", "imdb.com": "imdb.com/find/?q={q}",
    "google.com/maps": "google.com/maps/search/{q}", "news.google.com": "news.google.com/search?q={q}",
    "etsy.com": "etsy.com/search?q={q}", "walmart.com": "walmart.com/search?q={q}",
    "stackoverflow.com": "stackoverflow.com/search?q={q}", "soundcloud.com": "soundcloud.com/search?q={q}",
    "open.spotify.com": "open.spotify.com/search/{q}", "x.com": "x.com/search?q={q}",
}
CRYPTO = {
    "bitcoin": "BTC", "btc": "BTC", "ethereum": "ETH", "ether": "ETH", "eth": "ETH", "dogecoin": "DOGE", "doge": "DOGE",
    "solana": "SOL", "sol": "SOL", "cardano": "ADA", "ada": "ADA", "ripple": "XRP", "xrp": "XRP", "litecoin": "LTC",
    "polkadot": "DOT", "shiba inu": "SHIB", "shib": "SHIB", "tether": "USDT", "bnb": "BNB", "binance coin": "BNB",
    "avalanche": "AVAX", "chainlink": "LINK", "tron": "TRX", "polygon": "MATIC", "toncoin": "TON", "pepe": "PEPE",
}
CRYPTO_SLUG = {"BTC": "bitcoin", "ETH": "ethereum", "DOGE": "dogecoin", "SOL": "solana", "ADA": "cardano", "XRP": "xrp",
               "LTC": "litecoin", "DOT": "polkadot-new", "SHIB": "shiba-inu", "USDT": "tether", "BNB": "bnb",
               "AVAX": "avalanche", "LINK": "chainlink", "TRX": "tron", "MATIC": "polygon", "TON": "toncoin", "PEPE": "pepe"}
STOCKS = {
    "apple": "AAPL", "microsoft": "MSFT", "google": "GOOGL", "alphabet": "GOOGL", "amazon": "AMZN", "tesla": "TSLA",
    "nvidia": "NVDA", "meta": "META", "facebook": "META", "netflix": "NFLX", "intel": "INTC", "amd": "AMD",
    "ibm": "IBM", "disney": "DIS", "nike": "NKE", "coca cola": "KO", "boeing": "BA", "walmart": "WMT",
}
CURRENCIES = {
    "dollar": "USD", "dollars": "USD", "usd": "USD", "us dollars": "USD", "euro": "EUR", "euros": "EUR", "eur": "EUR",
    "pound": "GBP", "pounds": "GBP", "gbp": "GBP", "british pounds": "GBP", "yen": "JPY", "jpy": "JPY",
    "japanese yen": "JPY", "yuan": "CNY", "rmb": "CNY", "rupee": "INR", "rupees": "INR", "inr": "INR",
    "franc": "CHF", "francs": "CHF", "swiss francs": "CHF", "canadian dollars": "CAD", "cad": "CAD",
    "australian dollars": "AUD", "aud": "AUD", "peso": "MXN", "pesos": "MXN", "mexican pesos": "MXN",
    "lira": "TRY", "turkish lira": "TRY", "won": "KRW", "ruble": "RUB", "rubles": "RUB", "real": "BRL", "reais": "BRL",
    "krona": "SEK", "kronor": "SEK", "zloty": "PLN", "rand": "ZAR",
}
LANGUAGES = {"spanish": "es", "french": "fr", "german": "de", "italian": "it", "portuguese": "pt", "japanese": "ja",
             "chinese": "zh-CN", "korean": "ko", "russian": "ru", "arabic": "ar", "turkish": "tr", "dutch": "nl",
             "greek": "el", "hindi": "hi", "polish": "pl", "swedish": "sv", "english": "en", "hebrew": "iw",
             "vietnamese": "vi", "thai": "th", "ukrainian": "uk", "indonesian": "id"}

NUM = r"(\d+(?:[.,]\d+)?)"
ARTICLE = r"(?:the|a|an|my|this|that|our|some)\s+"


def norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s.%+#'-]", " ", text.casefold()).split())


def strip_article(text: str) -> str:
    return re.sub(rf"^{ARTICLE}", "", text.strip(), flags=re.I).strip()


def url_q(text: str) -> str:
    from urllib.parse import quote_plus

    return quote_plus(text.strip())


# --------------------------------------------------------------------------- one-step web intents (URL templates)

@dataclass
class WebIntent:
    kind: str  # site | search | weather | convert | translate | define | directions | place | video | music | news | chart | price | wiki
    address: str  # what product mode types into the address bar (no scheme)
    query: str  # what strict mode types into the browser's default search
    site: str = ""  # the site the request named (strict mode: open it through search, then its own search box)
    site_query: str = ""  # strict mode: the text for the site's own search box
    expect: tuple[str, ...] = ()  # words the page title or address should show once loaded
    answer: str = ""  # what to read back for a question (temperature, amount, price, translation, definition)
    play: bool = False  # click the first result (a video or a track)

    def steps(self, strict: bool = False) -> list[Step]:
        args = {"address": self.address, "query": self.query, "site": self.site, "site_query": self.site_query,
                "expect": list(self.expect), "intent": self.kind, "strict": strict}
        out = [Step("open", {"url": self.address, **args}, source=self.kind)]
        if self.play:
            out.append(Step("click", {"target": "first result", "first_result": True}, source="play"))
        if self.answer:
            out.append(Step("read", {"question": self.answer, "intent": self.kind}, source=self.kind))
        return out


QUESTION_WORDS = r"(?:what(?:'s| is| are| was)?|how(?:'s| is| much| many)?|is it|will it|tell me|show me|give me|check|look up|find out|find)"


def _site_in(text: str) -> tuple[str, str]:
    """The site a request names ("... on youtube", "... at binance"), as (spoken name, domain)."""
    t = norm(text)
    best = ("", "")
    for name, domain in SITES.items():
        if re.search(rf"\b(?:on|at|in|from|using|via|with)\s+(?:the\s+)?{re.escape(name)}(?:\.com)?\b", t) and len(name) > len(best[0]):
            best = (name, domain)
    return best


def web_intent(text: str) -> WebIntent | None:
    """A request that a well-known web page answers or shows, as a one-step plan. None when it is not one."""
    t = norm(text)
    t = re.sub(r"\b(?:right now|currently|today's|at the moment|please)\b", " ", t)
    t = " ".join(t.split())
    site_name, site = _site_in(t)

    # weather
    m = re.search(r"\b(?:weather|forecast|temperature|how (?:hot|cold|warm)|(?:going to|gonna) (?:rain|snow)|"
                  r"is it (?:raining|snowing|sunny|cold|hot))\b(?:\s+(?:like|be|today|tomorrow|this week|forecast))*"
                  r"(?:\s+(?:in|for|at|near)\s+(?P<place>[\w .'-]+?))?(?:\s+(?:today|tomorrow|this week|now|like))*$", t)
    if m and not re.search(r"\b(?:app|setting|settings)\b", t):
        place = (m.group("place") or "").strip()
        q = f"weather {place}".strip()
        return WebIntent("weather", f"bing.com/search?q={url_q(q)}", q, expect=("weather",) + ((place.split()[0],) if place else ()),
                         answer=("temperature" if re.search(r"\b(?:temperature|how (?:hot|cold|warm)|degrees)\b", t)
                                 else "question" if re.search(r"^(?:what|how|is|will|does|tell|should)\b", t) else ""))

    # currency conversion
    cur = "|".join(sorted((re.escape(c) for c in CURRENCIES), key=len, reverse=True))
    m = re.search(rf"\b(?:convert\s+|how much is\s+|what(?:'s| is)\s+)?{NUM}?\s*(?P<a>{cur})\s+(?:to|in|into)\s+(?P<b>{cur})\b", t)
    if m:
        amount = m.group(1) or "1"
        a, b = CURRENCIES[m.group("a")], CURRENCIES[m.group("b")]
        q = f"{amount} {a} to {b}"
        return WebIntent("convert", f"bing.com/search?q={url_q(q)}", q, expect=(a, b) if False else (), answer="amount")

    # translation
    lang = "|".join(LANGUAGES)
    m = (re.search(rf"\btranslate\s+(?P<x>.+?)\s+(?:in)?to\s+(?P<l>{lang})\b", t)
         or re.search(rf"\bhow (?:do|would) (?:you|i) say\s+(?P<x>.+?)\s+in\s+(?P<l>{lang})\b", t)
         or re.search(rf"\bwhat(?:'s| is)\s+(?P<x>.+?)\s+in\s+(?P<l>{lang})\b", t))
    if m:
        x, code = m.group("x").strip(" '\""), LANGUAGES[m.group("l")]
        q = f"translate {x} to {m.group('l')}"
        return WebIntent("translate", f"translate.google.com/?sl=auto&tl={code}&text={url_q(x)}&op=translate", q,
                         site="google translate", site_query=x, expect=("translate",), answer="translation"
                         if not t.startswith("translate") else "")

    # definition
    m = re.search(r"\b(?:define|definition of|what does\s+(?P<w2>[\w'-]+)\s+mean|meaning of|what is the meaning of)\s*(?P<w>[\w' -]*)$", t)
    if m:
        word = (m.group("w2") or m.group("w") or "").strip()
        if word:
            return WebIntent("define", f"merriam-webster.com/dictionary/{url_q(word)}", f"define {word}",
                             site="merriam webster", site_query=word, expect=(word.split()[0],), answer="definition")

    # directions and places
    m = re.search(r"\b(?:directions|route|how (?:do i|to|can i) get|navigate|take me)\s+(?:from\s+(?P<a>.+?)\s+)?to\s+(?P<b>.+?)(?:\s+from\s+(?P<a2>.+?))?$", t)
    if m and not re.search(r"\b(?:tab|folder|page|settings|section)\b", m.group("b")):
        a, b = (m.group("a") or m.group("a2") or "").strip(), strip_article(m.group("b"))
        addr = f"google.com/maps/dir/{url_q(a)}/{url_q(b)}" if a else f"google.com/maps/dir//{url_q(b)}"
        return WebIntent("directions", addr, f"directions to {b}" + (f" from {a}" if a else ""), site="google maps",
                         site_query=b, expect=("maps",))
    m = re.search(r"\b(?:show me|find|where is|where's|locate|show)\s+(?P<p>.+?)\s+on (?:a |the )?(?:map|maps|google maps)$", t) \
        or re.search(r"^(?:where is|where's)\s+(?P<p>(?!.*\b(?:file|folder|document|doc|note|download)s?$).+)$", t)
    if m:
        p = strip_article(m.group("p"))
        return WebIntent("place", f"google.com/maps/search/{url_q(p)}", f"{p} map", site="google maps", site_query=p,
                         expect=("maps",))

    # crypto and stock charts / prices
    coin = "|".join(sorted((re.escape(c) for c in CRYPTO), key=len, reverse=True))
    m = re.search(rf"\b(?P<c>{coin})\b", t)
    if m and re.search(r"\b(?:chart|price|trading|at|worth|cost|value|graph|show|pull up|open|how much|trade)\b", t):
        sym = CRYPTO[m.group("c")]
        chart = bool(re.search(r"\b(?:chart|graph|trading|trade|candles?)\b", t)) or bool(site)
        question = bool(re.search(r"\b(?:what|how much|price of|at|worth)\b", t)) and not chart
        if site == "binance.com" or (chart and not site):
            addr, sname = f"binance.com/en/trade/{sym}_USDT", "binance"
        elif site == "coinbase.com":
            addr, sname = f"coinbase.com/price/{CRYPTO_SLUG.get(sym, sym.lower())}", "coinbase"
        elif site == "tradingview.com":
            addr, sname = f"tradingview.com/symbols/{sym}USD/", "tradingview"
        elif site == "kraken.com":
            addr, sname = f"kraken.com/prices/{CRYPTO_SLUG.get(sym, sym.lower())}", "kraken"
        else:
            addr, sname = f"coinmarketcap.com/currencies/{CRYPTO_SLUG.get(sym, sym.lower())}/", "coinmarketcap"
        return WebIntent("chart" if chart else "price", addr, f"{m.group('c')} price", site=sname,
                         site_query=sym if sname == "binance" else m.group("c"), expect=(sym,),
                         answer="price" if question else "")
    stock = "|".join(sorted((re.escape(c) for c in STOCKS), key=len, reverse=True))
    m = re.search(rf"\b(?P<s>{stock})\s+(?:stock|shares|share price|stock price|chart)\b|\bstock (?:price )?(?:of|for)\s+(?P<s2>{stock})\b", t)
    if m:
        sym = STOCKS[m.group("s") or m.group("s2")]
        question = bool(re.search(r"\b(?:what|how much|at|trading at|worth|price)\b", t))
        addr = f"tradingview.com/symbols/{sym}/" if site == "tradingview.com" else f"finance.yahoo.com/quote/{sym}/"
        return WebIntent("chart" if not question else "price", addr, f"{sym} stock", site="yahoo finance", site_query=sym,
                         expect=(sym,), answer="price" if question else "")

    # media: play X (on a free web player)
    m = re.search(r"^(?:play|put on|turn on|listen to|i want to (?:hear|listen to)|start playing)\s+(?P<x>.+?)(?:\s+(?:on|in|from)\s+(?:youtube|you tube|spotify|soundcloud|the browser))?$", t)
    if m and t.startswith("turn on") and not re.search(r"\b(?:music|songs?|radio|playlist|podcast|jazz|rock|pop|blues|hip hop|rap|"
                                                       r"classical|country|reggae|metal|lofi|lo-fi|techno|edm|soul|funk|disco)\b", t):
        m = None  # "turn on bluetooth" is a toggle, "turn on some jazz" is media
    if m and not re.search(r"\b(?:file|song file|local|my music library|from my|the music app|in music|downloads?)\b", t):
        x = re.sub(r"^(?:some|a|an|the|me some|me)\s+", "", m.group("x")).strip()
        if x:
            q = x if re.search(r"\b(?:music|song|songs|playlist|album|mix|video|radio|podcast)\b", x) or len(x.split()) > 3 else f"{x} music"
            dom = site if site in ("open.spotify.com", "soundcloud.com") else "youtube.com"
            return WebIntent("music", SEARCH_TEMPLATES[dom].format(q=url_q(q)), f"{q} {dom.split('.')[0]}",
                             site=site_name or "youtube", site_query=q, expect=("youtube",) if dom == "youtube.com" else (),
                             play=True)

    # videos: "search youtube for X", "find a video about X", "watch X on youtube"
    m = re.search(r"\b(?:search|look)\s+(?:on\s+)?youtube\s+for\s+(?P<x>.+)$", t) \
        or re.search(r"^(?:watch|find|show me|search for|look up|search)\s+(?:a\s+|some\s+)?(?:videos?\s+(?:of|about|on)\s+)?(?P<x>.+?)\s+(?:on|in)\s+youtube$", t) \
        or re.search(r"^(?:find|show me|search for)\s+(?:a\s+|some\s+)?videos?\s+(?:of|about|on|for)\s+(?P<x>.+)$", t)
    if m:
        x = m.group("x").strip()
        return WebIntent("video", SEARCH_TEMPLATES["youtube.com"].format(q=url_q(x)), f"{x} youtube", site="youtube",
                         site_query=x, expect=("youtube",), play=t.startswith("watch"))

    # news
    m = re.search(r"\b(?:news|headlines)\b", t)
    if m and re.search(r"^(?:show|open|what(?:'s| is| are)|read|give|get|check|go to|pull up|latest|top|tell)\b|\bnews$|headlines$", t):
        about = re.search(r"\b(?:news|headlines)\s+(?:about|on|for|from)\s+(?P<x>.+)$", t)
        if site and not about:
            return WebIntent("news", site, f"{site_name} news", site=site_name, expect=(site_name.split()[0],))
        if about:
            x = about.group("x")
            return WebIntent("news", SEARCH_TEMPLATES["news.google.com"].format(q=url_q(x)), f"{x} news",
                             site="google news", site_query=x, expect=("news",))
        return WebIntent("news", "news.google.com", "news", site="google news", expect=("news",))

    # wikipedia
    m = re.search(r"\b(?:look up|search|find|open|show me|read about)?\s*(?P<x>.+?)\s+on wikipedia$", t) \
        or re.search(r"^wikipedia\s+(?:for\s+|article (?:on|about)\s+)?(?P<x>.+)$", t) \
        or re.search(r"^(?:search|look up|open)\s+wikipedia\s+(?:for|about)\s+(?P<x>.+)$", t)
    if m:
        x = strip_article(m.group("x").strip())
        return WebIntent("wiki", f"en.wikipedia.org/wiki/Special:Search?search={url_q(x)}&go=Go", f"{x} wikipedia",
                         site="wikipedia", site_query=x, expect=("wikipedia",))

    # site search: "search amazon for X", "search for X on reddit", "google X"
    m = re.search(r"^(?:search|look)\s+(?:on\s+)?(?P<s>[\w .]+?)\s+for\s+(?P<x>.+)$", t)
    if m and m.group("s") in SITES and SITES[m.group("s")] in SEARCH_TEMPLATES:
        dom = SITES[m.group("s")]
        return WebIntent("search", SEARCH_TEMPLATES[dom].format(q=url_q(m.group("x"))), f"{m.group('x')} {m.group('s')}",
                         site=m.group("s"), site_query=m.group("x"), expect=(m.group("x").split()[0],))
    m = re.search(r"^(?:search for|search|look up|find|look for)\s+(?P<x>.+?)\s+(?:on|at)\s+(?P<s>[\w .]+)$", t)
    if m and m.group("s") in SITES and SITES[m.group("s")] in SEARCH_TEMPLATES:
        dom = SITES[m.group("s")]
        return WebIntent("search", SEARCH_TEMPLATES[dom].format(q=url_q(m.group("x"))), f"{m.group('x')} {m.group('s')}",
                         site=m.group("s"), site_query=m.group("x"), expect=(m.group("x").split()[0],))
    m = re.search(r"^(?:google|bing)\s+(?P<x>.+)$", t) or re.search(r"^(?:search the web|search online|web search)\s+for\s+(?P<x>.+)$", t)
    if m:
        eng = "google.com" if t.startswith("google") else "bing.com"
        return WebIntent("search", SEARCH_TEMPLATES[eng].format(q=url_q(m.group("x"))), m.group("x"),
                         expect=(m.group("x").split()[0],))

    # open a site: "go to reddit", "open youtube.com", "take me to the bbc"
    m = re.search(r"^(?:go to|open|visit|take me to|navigate to|pull up|bring up|load|show me)\s+(?P<s>.+?)(?:\s+(?:website|site|page|homepage|dot com))?$", t)
    if m:
        s = strip_article(m.group("s"))
        if s in SITES:
            return WebIntent("site", SITES[s], s, site=s, expect=(s.split()[0],))
        if re.fullmatch(r"(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|org|net|io|edu|gov|co|uk|de|fr|tv|ai|dev|app)(?:/\S*)?", s):
            return WebIntent("site", s, s, expect=(s.split(".")[0].replace("www", "") or s,))
    return None


# --------------------------------------------------------------------------- clause grammar

CLAUSE_VERBS = (
    "open", "launch", "start", "go", "navigate", "switch", "bring", "click", "press", "tap", "hit", "choose", "pick",
    "select", "type", "write", "enter", "add", "put", "append", "insert", "search", "look", "find", "turn", "enable",
    "disable", "set", "change", "make", "increase", "decrease", "raise", "lower", "mute", "unmute", "read", "tell",
    "what", "how", "show", "save", "rename", "close", "copy", "move", "replace", "create", "new", "delete", "check",
    "uncheck", "toggle", "submit", "confirm", "play", "pause", "stop", "reload", "refresh", "zoom", "scroll", "empty",
)
SPLIT = re.compile(r"\s*(?:,\s*(?:and\s+)?(?:then\s+)?|\s+and\s+then\s+|\s+then\s+|\s+and\s+|;\s*)(?=(?:" +
                   "|".join(CLAUSE_VERBS) + r")\b)", re.I)


def split_clauses(text: str) -> list[str]:
    """Split on and/then/commas, but only where the next words start a new clause with a verb
    ("add milk and eggs" stays one clause; "open notes and add milk" is two)."""
    parts = [p.strip(" ,.") for p in SPLIT.split(text.strip()) if p and p.strip(" ,.")]
    return parts


def app_name(spoken: str, platform: str) -> str | None:
    """The app a spoken name means on this platform (None: not a known app)."""
    s = strip_article(norm(spoken)).removesuffix(" app").strip()
    if s not in APP_ALIASES:
        # spacing and case are not part of a name: speech writes "text edit", "quick time", "Face Time", "safari"
        squash = s.replace(" ", "").replace("-", "")
        s = next((k for k in APP_ALIASES if k.replace(" ", "").replace("-", "") == squash), "") or next(
            (k for k, apps in APP_ALIASES.items() if any(a and a.casefold().replace(" ", "") == squash for a in apps)), s)
    if s in APP_ALIASES:
        mac, win = APP_ALIASES[s]
        return (win if platform == "windows" else mac) or None
    return None


ON = r"(?:on|true|enable|enabled|1)"


SETTINGS: dict[str, Any] = json.loads((Path(__file__).parent.parent / "skills" / "library" / "settings.json")
                                      .read_text(encoding="utf-8"))["settings"]
OFF_WORDS = re.compile(r"\b(?:off|disable|deactivate|stop|don't|dont|do not|never|no longer|uncheck|untick|hide|remove|"
                       r"get rid of|without)\b")
MAX_WORDS = re.compile(r"\b(?:max|maximum|fastest|quickest|highest|as fast as|all the way up|top speed)\b")
MIN_WORDS = re.compile(r"\b(?:min|minimum|slowest|lowest|as slow as|all the way down)\b")


def setting_match(t: str, os_key: str) -> tuple[str, str] | None:
    """(setting name, matched phrase) of the settings index entry a normalised request names on this OS: the longest
    phrase wins ("auto hide the taskbar" over "hide the taskbar")."""
    best: tuple[str, str] | None = None
    for name, spec in SETTINGS.items():
        if os_key not in spec:
            continue
        for phrase in spec["words"]:
            pw = norm(phrase)
            if re.search(r"(?<![\w-])" + re.escape(pw) + r"(?![\w-])", t) and (best is None or len(pw) > len(best[1])):
                best = (name, pw)
    return best


def setting_clause(c: str, t: str, platform: str) -> list[Step] | None:
    """A change to a known system setting ("make the key repeat rate as fast as it goes", "use 24-hour time",
    "always show the scroll bars"): one setting step that opens the settings app, goes to the setting's pane and sets
    its control. Opening a pane is navigation, not a change, and stays with the pane rule."""
    if re.match(r"^(?:open|go to|take me to|bring up|pull up|show me the|where (?:is|are))\b", t) \
            or re.search(r"\b(?:settings|preferences|pane)$", t):
        return None
    os_key = "windows" if platform == "windows" else "macos"
    hit = setting_match(t, os_key)
    if hit is None:
        return None
    name, phrase = hit
    spec, place = SETTINGS[name], SETTINGS[name][os_key]
    rest = t.replace(phrase, " ")
    off = bool(OFF_WORDS.search(rest))
    if any(norm(w) in t for w in place.get("invert_words", [])):
        off = not off
    if name == "appearance":  # the measured dark-mode path (do_toggle -> appearance)
        dark = "light" not in t and "auto" not in t
        if "auto" in t:
            return None
        on = dark != off
        return [Step("toggle", {"setting": "dark mode", "on": on, "appearance": "Dark" if on else "Light"}, c)]
    args: dict[str, Any] = {"name": name}
    kind = place["kind"]
    if kind == "toggle":
        args["on"] = not off
    elif kind in ("choice", "select"):
        options = spec.get("options", {})
        word = max((w for w in options if re.search(r"(?<![\w-])" + re.escape(norm(w)) + r"(?![\w-])", t)), key=len, default="")
        value = options.get(word) or (spec.get("default_on") if not off else None)
        if not value:
            return None
        args["value"] = value
    elif kind == "slider":
        n = re.search(r"\b(\d{1,3})\b", rest)
        value = "max" if MAX_WORDS.search(rest) else "min" if MIN_WORDS.search(rest) else (n.group(1) if n else "")
        if not value:
            return None
        args["value"] = value
    return [Step("setting", args, c)]


def parse_clause(clause: str, platform: str, prev: list[Step]) -> list[Step] | None:
    c = clause.strip()
    t = norm(c)

    # appearance: "switch to dark mode", "use light mode"
    m = re.match(r"^(?:switch|change|set)\s+(?:to|it to)\s+(?P<x>dark|light)\s+(?:mode|theme|appearance)$", t) \
        or re.match(r"^(?:use|go)\s+(?P<x>dark|light)\s+(?:mode|theme)$", t) \
        or re.match(r"^make (?:it|everything|the screen|the computer)\s+(?P<x>dark|light)$", t)
    if m:
        on = m.group("x") == "dark"
        return [Step("toggle", {"setting": "dark mode", "on": on, "appearance": "Dark" if on else "Light"}, c)]


    # ---- files, folders, notes and reminders (Finder / File Explorer, Notes, Reminders, Notepad)
    files = _file_clause(c, t, platform)
    if files is not None:
        return files

    # quit an app: "quit the calculator" (a tab or a window is not an app)
    m = re.match(r"^(?:close|quit|exit|shut down)\s+(?P<x>.+?)$", t)
    if m and not re.search(r"\b(?:tab|tabs|window|dialog|popup)$", m.group("x")):
        app = app_name(re.sub(r"\s+(?:app|application)$", "", m.group("x")), platform)
        if app:
            return [Step("quit", {"app": app}, c)]

    # a change to a known system setting (the settings index in the skill library): open the app, the pane, set the control
    setting = setting_clause(c, t, platform)
    if setting is not None:
        return setting

    # a settings pane: "show me the bluetooth settings", "bring up the displays pane", "notifications in settings"
    m = re.match(r"^(?:open|show(?: me)?|bring up|pull up|take me to|go to|get me)\s+(?:the\s+)?"
                 r"(?P<x>[a-z][\w &'-]{1,30}?)\s+in\s+(?:system\s+)?settings$", t) \
        or re.match(r"^(?:open|show(?: me)?|bring up|pull up|take me to|go to|get me|i need|i want)?\s*(?:the\s+|my\s+)?"
                    r"(?P<x>[a-z][\w &'-]{1,30}?)\s+(?:settings|preferences|pane|settings pane|section)$", t)
    if m and strip_article(m.group("x")) not in ("system", "the", "my", "all", "app", "open", "show", "show me", "launch",
                                                  "start", "go to", "get me", "pull up", "bring up", "change", "reset"):
        settings = "Settings" if platform == "windows" else "System Settings"
        place = strip_article(_orig(c, m.group("x")))
        place = re.sub(r"\band\b", "&", place) if platform != "windows" else place
        return [Step("open", {"app": settings}, c), Step("go_to", {"place": place}, c)]

    # "i need the calculator", "get me the reminders app"
    m = re.match(r"^(?:i need|i want|get me|give me)\s+(?P<x>.+?)$", t)
    if m:
        app = app_name(re.sub(r"\s+(?:app|application|window)$", "", m.group("x")), platform)
        if app:
            return [Step("open", {"app": app}, c)]

    # open / launch an app (or a site inside a desktop request)
    m = re.match(r"^(?:open|launch|start|bring up|fire up|run|switch to|go to|bring)\s+(?:up\s+)?(?P<x>.+?)$", t)
    if m:
        x = m.group("x")
        x = re.sub(r"\s+(?:app|application|window)$", "", x)
        app = app_name(x, platform)
        if app:
            return [Step("open", {"app": app}, c)]
        if prev and m.group(0).startswith(("go to", "switch to")):
            return [Step("go_to", {"place": strip_article(x)}, c)]
        tab = re.match(r"^(?:the\s+)?(?P<x>.+?)\s+tab$", x)
        if tab:
            return [Step("go_to", {"place": tab.group("x"), "tab": True}, c)]
        if m.group(0).startswith(("go to", "switch to")):
            return [Step("go_to", {"place": strip_article(x)}, c)]
        if re.fullmatch(r"[a-z][\w .-]{1,30}", x) and len(x.split()) <= 3 and not prev:
            return [Step("open", {"app": " ".join(w.capitalize() for w in strip_article(x).split())}, c)]
        return [Step("go_to", {"place": strip_article(x)}, c)]

    # browser tabs and navigation
    m = re.match(r"^close\s+(?:the\s+|this\s+|that\s+|my\s+)?(?:(?P<x>.+?)\s+)?tab$", t)
    if m:
        return [Step("close_tab", {"tab": (m.group("x") or "").strip()}, c)]
    if re.match(r"^(?:open|make)?\s*(?:a\s+)?new tab$", t):
        return [Step("key", {"keys": "MOD+T", "expect": "new tab"}, c)]
    if re.match(r"^(?:go back|back|previous page)$", t):
        return [Step("key", {"keys": "ALT+LEFT" if platform == "windows" else "CMD+[", "expect": "back"}, c)]
    if re.match(r"^(?:reload|refresh)(?: the| this)?(?: page)?$", t):
        return [Step("key", {"keys": "MOD+R", "expect": "reload"}, c)]

    # add X to Y / put X in Y
    m = re.match(r"^(?:add|put|append|insert|write)\s+(?P<x>.+?)\s+(?:to|in|into|on|onto)\s+(?:the\s+|my\s+)?(?P<y>.+?)$", t)
    if m:
        x, y = _orig(c, m.group("x")), m.group("y")
        return [Step("go_to", {"place": y}, c), Step("append", {"text": x}, c)]
    m = re.match(r"^(?:add|append)\s+(?P<x>.+)$", t)
    if m and prev:
        return [Step("append", {"text": _orig(c, m.group("x"))}, c)]

    # type X [in/into Y]
    m = re.match(r"^(?:type|write|enter|input)\s+(?P<x>.+?)(?:\s+(?:in|into|in the|into the)\s+(?:the\s+)?(?P<y>[\w ]+?(?:field|box|bar|search|area))\b)?$", t)
    if m:
        args = {"text": _orig(c, m.group("x")), "field": m.group("y") or None}
        return [Step("type", args, c)]

    # search for X (in the current app)
    m = re.match(r"^(?:search|look)\s+(?:for\s+)?(?P<x>.+?)$", t)
    if m:
        return [Step("search", {"query": _orig(c, m.group("x"))}, c)]

    # toggles
    m = (re.match(r"^(?:turn|switch|set)\s+(?P<o>on|off)\s+(?:the\s+)?(?P<x>.+)$", t)
         or re.match(r"^(?:turn|switch|set)\s+(?:the\s+)?(?P<x>.+?)\s+(?P<o>on|off)$", t)
         or re.match(r"^(?P<o>enable|disable|activate|deactivate)\s+(?:the\s+)?(?P<x>.+)$", t)
         or re.match(r"^(?P<o>check|uncheck|tick|untick)\s+(?:the\s+)?(?P<x>.+?)(?:\s+(?:box|checkbox))?$", t))
    if m:
        on = m.group("o") in ("on", "enable", "activate", "check", "tick")
        x = m.group("x")
        if re.fullmatch(r"dark mode|dark theme|night mode", x):
            return [Step("toggle", {"setting": "dark mode", "on": on, "appearance": "Dark" if on else "Light"}, c)]
        return [Step("toggle", {"setting": x, "on": on}, c)]
    if re.match(r"^(?:mute|silence)(?: the)?(?: sound| volume| audio| computer)?$", t):
        return [Step("set_value", {"control": "volume", "value": 0, "unit": "percent"}, c)]

    # numeric settings: "set the volume to 20 percent", "turn the brightness down to 30%"
    m = re.match(rf"^(?:set|turn|change|put|make|bring|move)\s+(?:the\s+|my\s+)?(?P<x>[\w ]+?)\s+(?:up\s+|down\s+)?(?:to|at)\s+(?:about\s+|around\s+)?{NUM}\s*(?P<u>%|percent|per cent|points?)?$", t) \
        or re.match(rf"^(?:turn|bring)\s+(?:up|down)\s+(?:the\s+)?(?P<x>[\w ]+?)\s+to\s+{NUM}\s*(?P<u>%|percent|per cent)?$", t)
    if m:
        return [Step("set_value", {"control": m.group("x").strip(), "value": float(m.group(2)) if "." in m.group(2) else int(m.group(2)),
                                   "unit": "percent" if m.group("u") else ""}, c)]
    m = re.match(r"^(?:turn|crank|bring)\s+(?:the\s+)?(?P<x>volume|sound|brightness)\s+(?P<d>up|down)(?:\s+(?:a bit|a little|some))?$", t) \
        or re.match(r"^(?P<d>increase|decrease|raise|lower)\s+(?:the\s+)?(?P<x>volume|sound|brightness)(?:\s+(?:a bit|a little|some))?$", t)
    if m:
        up = m.group("d") in ("up", "increase", "raise")
        return [Step("set_value", {"control": m.group("x"), "delta": 25 if up else -25, "unit": "percent"}, c)]

    # set X to Y (an option)
    m = re.match(r"^(?:set|change|switch|make)\s+(?:the\s+|my\s+)?(?P<x>[\w ]+?)\s+(?:to|into)\s+(?P<y>.+)$", t)
    if m:
        return [Step("select", {"control": m.group("x"), "option": _orig(c, m.group("y"))}, c)]

    # save / save as / rename
    m = re.match(r"^save\s+(?:it|this|the (?:file|document|note))?\s*as\s+(?P<x>.+)$", t)
    if m:
        return [Step("save_as", {"path": _orig(c, m.group("x"))}, c)]
    if re.match(r"^save(?:\s+(?:it|this|the (?:file|document|changes|note)))?$", t):
        return [Step("save", {}, c)]
    m = re.match(r"^rename\s+(?:the\s+)?(?P<x>.+?)\s+(?:to|as)\s+(?P<y>.+)$", t)
    if m:
        return [Step("rename", {"item": _orig(c, m.group("x")), "new_name": _orig(c, m.group("y"))}, c)]
    m = re.match(r"^replace\s+(?P<x>.+?)\s+with\s+(?P<y>.+)$", t)
    if m:
        return [Step("replace", {"find": _orig(c, m.group("x")), "text": _orig(c, m.group("y"))}, c)]
    m = re.match(r"^(?P<v>copy|move)\s+(?:the\s+)?(?P<x>.+?)\s+(?:to|into)\s+(?:the\s+)?(?P<y>.+)$", t)
    if m:
        return [Step(m.group("v"), {"item": _orig(c, m.group("x")), "destination": _orig(c, m.group("y"))}, c)]
    m = re.match(r"^(?:choose|pick|use)\s+(?P<x>.+?)\s+from\s+(?:the\s+)?(?P<y>.+?)(?:\s+menu)?$", t)
    if m:
        return [Step("menu", {"path": [m.group("y").title(), _orig(c, m.group("x"))]}, c)]

    # click / select an item
    m = re.match(r"^(?:click|press|tap|hit|choose|pick|select)\s+(?:on\s+)?(?:the\s+)?(?P<x>.+?)(?:\s+(?:button|link|option|tab))?$", t)
    if m:
        return [Step("click", {"target": _orig(c, m.group("x"))}, c)]
    if re.match(r"^(?:submit|confirm|ok|okay|done|send it|go)$", t):
        return [Step("confirm", {}, c)]

    # a question: read it off the screen
    if re.match(r"^(?:what|how|when|where|who|which|is|are|does|do|did|can|tell me|read|show me|give me|list)\b", t):
        return [Step("read", {"question": c}, c)]
    return None


def user_folder(spoken: str) -> str | None:
    """The listed name of a user folder the words name ("my documents" -> Documents), else None."""
    x = re.sub(r"^(?:the|my)\s+", "", spoken.strip())
    x = re.sub(r"\s+folder$", "", x)
    return USER_FOLDERS.get(x) or USER_FOLDERS.get("my " + x)


def _item(c: str, x: str) -> str:
    """An item's name as said, without "the"/"my" and a trailing "file"/"folder" ("the projects folder" -> projects)."""
    x = re.sub(r"^(?:the|my|a|an)\s+", "", x.strip())
    x = re.sub(r"\s+(?:file|document|doc|folder)$", "", x)
    return _orig(c, x)


def split_location(x: str) -> tuple[str, str | None]:
    """An item said with where it is ("the essay outline in my documents", "a scan from my downloads"): (the item's words,
    the user folder's listed name). (x, None) when no user folder ends the words."""
    m = re.match(rf"^(?P<i>.+?)\s+(?:{FILE_NOUN}\s+)?(?:in|on|from|inside|under)\s+(?:the\s+|my\s+)?(?P<f>{FOLDER_WORDS})"
                 rf"(?:\s+folder)?$", x.strip(), flags=re.I)
    if not m:
        return x, None
    return m.group("i"), USER_FOLDERS[m.group("f").casefold()]


def _with_location(c: str, x: str) -> dict[str, Any]:
    item, where = split_location(x)
    return {"item": _item(c, item), **({"from": where} if where else {})}


def _file_clause(c: str, t: str, platform: str) -> list[Step] | None:
    browser_word = r"(?:finder|file explorer|explorer|files)"
    place = rf"(?:on|in|inside|into|to|under)\s+(?:the\s+|my\s+)?(?P<p>{FOLDER_WORDS}|here|this folder)(?:\s+folder)?"

    # open a user folder: "take me to my downloads", "pull up downloads in finder", "show me the desktop folder"
    m = re.match(rf"^(?:open|show(?: me)?|pull up|bring up|take me to|go to|get me|jump to|navigate to)\s+(?:the\s+|my\s+)?"
                 rf"(?P<f>{FOLDER_WORDS})(?:\s+folder)?(?:\s+(?:in|with)\s+{browser_word})?$", t)
    if m:
        return [Step("open_folder", {"folder": USER_FOLDERS[m.group("f")]}, c)]

    # a new folder: "make a new folder called receipts on the desktop", "set up a receipts folder on my desktop"
    m = re.match(rf"^(?:make|create|add|set up|start)\s+(?:me\s+)?(?:a\s+)?(?:new\s+)?folder\s+(?:called|named|for)\s+"
                 rf"(?P<n>.+?)(?:\s+{place})?$", t) \
        or re.match(rf"^(?:make|create|add|set up|start)\s+(?:me\s+)?(?:a|an)\s+(?:new\s+)?(?P<n>[\w '&.-]+?)\s+folder"
                    rf"(?:\s+{place})?$", t) \
        or re.match(rf"^new folder\s+(?:called|named)\s+(?P<n>.+?)(?:\s+{place})?$", t)
    if m:
        p = m.group("p")
        return [Step("new_folder", {"name": _orig(c, m.group("n")), "place": USER_FOLDERS.get(p or "", None)}, c)]

    # a text file with its text: "make a text file called shopping on the desktop that says buy milk"
    m = re.match(rf"^(?:make|create|write|start)\s+(?:me\s+)?(?:a\s+)?(?:new\s+)?(?:text\s+)?(?:file|document)\s+(?:called|named)\s+"
                 rf"(?P<n>[\w '&.-]+?)\s+{place}\s+(?:that says|saying|with|containing|that reads)\s+(?P<x>.+)$", t)
    if m:
        return [Step("new_text_file", {"name": _orig(c, m.group("n")), "place": USER_FOLDERS.get(m.group("p"), None),
                                       "text": _orig(c, m.group("x"))}, c)]

    # a note: "make a note that says buy milk", "take a note: call the bank", "note down pick up the keys"
    m = re.match(r"^(?:make|take|write|create|add|jot down|start)\s+(?:me\s+)?(?:a\s+)?(?:new\s+|quick\s+)?note\s*"
                 r"(?:that says|saying|that reads|to say|reading|:|-|that)?\s+(?P<x>.+)$", t) \
        or re.match(r"^(?:note down|jot down|write down)\s+(?P<x>.+)$", t)
    if m:
        return [Step("add_note", {"text": _orig(c, m.group("x"))}, c)]

    # a reminder: "remind me to water the plants", "add renew passport to my reminders"
    m = re.match(r"^(?:remind me to|remember to|set a reminder to|add a reminder to|make a reminder to)\s+(?P<x>.+)$", t)
    if m:
        return [Step("add_reminder", {"text": _orig(c, m.group("x"))}, c)]
    m = re.match(r"^(?:add|put)\s+(?P<x>.+?)\s+(?:to|on|in)\s+(?:my\s+|the\s+)?(?:reminders|reminder list|to-do list|todo list|to do list)$", t)
    if m and platform != "windows":
        return [Step("add_reminder", {"text": _orig(c, m.group("x"))}, c)]
    m = re.match(r"^(?:add|put)\s+(?P<x>.+?)\s+(?:to|in)\s+(?:my\s+|the\s+)?notes(?: app)?$", t)
    if m and platform != "windows":
        return [Step("add_note", {"text": _orig(c, m.group("x"))}, c)]

    # find a file: "find the file called taxes", "look for the file named lighthouse", "where's the taxes file"
    m = re.match(rf"^(?:find|locate|look for|search for|where is|where's|wheres)\s+(?:the\s+|my\s+)?{FILE_NOUN}\s+"
                 rf"(?:called|named)\s+(?P<n>.+)$", t) \
        or re.match(rf"^(?:find|locate|look for|search for|where is|where's|wheres)\s+(?:the\s+|my\s+)?(?P<n>[\w '&.-]+?)\s+{FILE_NOUN}$", t)
    if m:
        name, where = split_location(m.group("n"))
        return [Step("find_file", {"name": _orig(c, name), **({"from": where} if where else {})}, c)]

    # open a file: "open the file called poem", "open budget.txt in textedit", "open my report in notepad"
    m = re.match(rf"^(?:open|show me|bring up|pull up)\s+(?:the\s+|my\s+)?{FILE_NOUN}\s+(?:called|named)\s+(?P<n>.+?)"
                 r"(?:\s+(?:in|with)\s+(?P<a>[\w ]+))?$", t) \
        or re.match(r"^(?:open|show me|bring up|pull up)\s+(?:the\s+|my\s+)?(?P<n>[\w '&-]+\.[a-z0-9]{2,4})"
                    r"(?:\s+(?:in|with)\s+(?P<a>[\w ]+))?$", t) \
        or re.match(r"^(?:open|show me|bring up|pull up)\s+(?:the\s+|my\s+)?(?P<n>[\w '&.-]+?)\s+(?:in|with)\s+(?P<a>[\w ]+)$", t)
    if m:
        app = app_name(m.group("a"), platform) if m.group("a") else None
        if m.group("a") and not app:
            # "open the cover letter in my downloads": the "in" names where the item is, not an app
            name, where = split_location(f"{m.group('n')} in {m.group('a')}")
            if not where:
                return None
            return [Step("open_item", {"item": _orig(c, name), "from": where, "app": None}, c)]
        if app in ("Finder", "File Explorer", "System Settings", "Settings") or app_name(m.group("n"), platform) \
                or re.search(r"\bsettings$", m.group("a") or ""):
            return None
        return [Step("open_item", {**_with_location(c, m.group("n")), "app": app}, c)]

    # "pull up my trip budget": a document of the user's by its name alone (no folder: the home folder is searched);
    # never an app, a user folder, settings or an account
    m = re.match(r"^(?:open|pull up|bring up)\s+my\s+(?P<n>[\w '&-]{3,40}?)$", t)
    if m and not app_name(m.group("n"), platform) and not user_folder(m.group("n")) \
            and not re.fullmatch(r"(?:notes|files|stuff|work|things|apps?|programs?)", m.group("n").strip()) and not re.search(
            r"(?i)\b(?:settings?|e-?mail|mail|inbox|calendar|browser|account|bank|profile|messages?|photos?|music|"
            r"tabs?|bookmarks?|history|downloads?|desktop|documents?|computer|laptop|phone|camera|notifications?)\b", m.group("n")):
        return [Step("open_item", {"item": _item(c, m.group("n")), "app": None}, c)]

    # rename: "rename X to Y", "change the name of X to Y", "call X Y instead"
    m = re.match(r"^(?:rename|re-name)\s+(?P<x>.+?)\s+(?:to|as|into)\s+(?P<y>.+)$", t) \
        or re.match(r"^(?:change|switch)\s+the\s+name\s+of\s+(?P<x>.+?)\s+to\s+(?P<y>.+)$", t)
    if m:
        return [Step("rename", {**_with_location(c, m.group("x")), "new_name": _orig(c, m.group("y"))}, c)]

    # a copy in place: "make a copy of the lease", "duplicate the budget"
    m = re.match(r"^(?:make|create)\s+(?:a\s+)?(?:copy|duplicate)\s+of\s+(?P<x>.+)$", t) or re.match(r"^duplicate\s+(?P<x>.+)$", t)
    if m:
        return [Step("duplicate", _with_location(c, m.group("x")), c)]

    # move / copy: "move invoice to the desktop", "put the photo list in the archive folder"
    m = re.match(r"^(?P<v>copy|move|put|drop|stick)\s+(?P<x>.+?)\s+(?:to|into|in|onto|on)\s+(?P<y>.+)$", t)
    if m:
        y = m.group("y")
        dest = user_folder(y)
        is_folder = dest is not None or re.search(r"\bfolder$", y)
        if m.group("v") in ("copy", "move") or is_folder:
            return [Step("copy" if m.group("v") == "copy" else "move",
                         {**_with_location(c, m.group("x")), "destination": dest or _item(c, y)}, c)]
    return None


def _orig(clause: str, lowered: str) -> str:
    """The original words (case and punctuation kept) that ``lowered`` came from: the grammar matched on normalised
    text, but typed text must be exactly what was said."""
    want = norm(lowered).split()
    if not want:
        return lowered
    toks = [(m.start(), m.end(), norm(m.group(0))) for m in re.finditer(r"\S+", clause)]
    toks = [(a, b, t) for a, b, t in toks if t]
    words = [t for _, _, t in toks]
    for i in range(len(words) - len(want) + 1):
        if words[i:i + len(want)] == want:
            return clause[toks[i][0]:toks[i + len(want) - 1][1]].strip(" ,;")
    i = clause.casefold().find(lowered)
    return clause[i:i + len(lowered)] if i >= 0 else lowered


QUESTION = re.compile(r"^(?:what|what's|whats|how|how's|who|who's|when|where|which|is|are|does|do|did|will|can|"
                      r"should|tell me|give me|find out)\b", re.I)


def compile_request(text: str, platform: str, strict: bool = False) -> tuple[list[Step], str] | None:
    got = _compile(text, platform, strict)
    if got is not None and QUESTION.match(text.strip()) and not any(s.type in ("read", "find_file") for s in got[0]):
        got[0].append(Step("read", {"question": "question"}, source="question"))  # a question ends with its answer
    return got


def _compile(text: str, platform: str, strict: bool = False) -> tuple[list[Step], str] | None:
    """(steps, path) for a request, or None when the grammar does not cover it. ``path`` is "url" for a one-step web
    intent, "grammar" for clause steps. ``platform`` is "macos" or "windows" (the desktop the agent acts on)."""
    clauses = split_clauses(text)
    if len(clauses) == 1:
        wi = web_intent(clauses[0])
        if wi is not None:
            return wi.steps(strict), "url"
    steps: list[Step] = []
    for i, clause in enumerate(clauses):
        wi = web_intent(clause) if i == 0 or steps and steps[-1].type == "open" and steps[-1].args.get("app") in BROWSERS else None
        if wi is not None:
            steps += wi.steps(strict)
            continue
        got = parse_clause(clause, platform, steps)
        if got is None:
            return None
        steps += got
    steps = _fold(steps)
    return (steps, "grammar") if steps else None


def _fold(steps: list[Step]) -> list[Step]:
    """Merge app + text pairs that mean one item: "open notes and add X" is a new note X, not text typed into
    whatever Notes shows; the same for Reminders."""
    out: list[Step] = []
    for s in steps:
        if s.type == "append" and out and out[-1].type == "open" and out[-1].args.get("app") in ("Notes", "Reminders"):
            app = out.pop().args["app"]
            out.append(Step("add_note" if app == "Notes" else "add_reminder", {"text": s.args["text"]}, s.source))
            continue
        out.append(s)
    return out


__all__ = ["Step", "STEP_TYPES", "WebIntent", "compile_request", "split_clauses", "parse_clause", "web_intent", "app_name"]

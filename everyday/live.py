"""Host-side answer checks for the everyday benchmark.

Answer tasks are scored against a value fetched from a public source at check time (exchange rates, prices, star
counts, headlines, clock time, current temperature), or against a fixed fact. Every check returns
(passed, message) and the message names the expected value, so a failure can be audited.
"""
from __future__ import annotations

import csv
import io
import html
import json
import re
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

UA = {"User-Agent": "tiny-grounder-everyday-bench/1.0"}


def fetch(url: str, timeout: float = 15.0) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def fetch_json(url: str) -> Any:
    return json.loads(fetch(url).decode("utf-8"))


def first_ok(*getters: Callable[[], float]) -> float:
    errors = []
    for get in getters:
        try:
            return float(get())
        except Exception as exc:  # try the next public source
            errors.append(f"{type(exc).__name__}: {exc}")
    raise RuntimeError("all sources failed: " + "; ".join(errors))


# ------------------------------------------------------------------ live sources

def fx_rate(base: str, quote: str) -> float:
    return first_ok(
        lambda: fetch_json(f"https://api.frankfurter.dev/v1/latest?base={base}&symbols={quote}")["rates"][quote],
        lambda: fetch_json(f"https://api.frankfurter.app/latest?from={base}&to={quote}")["rates"][quote],
        lambda: fetch_json(f"https://open.er-api.com/v6/latest/{base}")["rates"][quote],
    )


def crypto_usd(symbol: str) -> float:
    ids = {"BTC": "bitcoin", "ETH": "ethereum", "DOGE": "dogecoin", "SOL": "solana"}
    return first_ok(
        lambda: fetch_json(f"https://api.coinbase.com/v2/prices/{symbol}-USD/spot")["data"]["amount"],
        lambda: fetch_json(f"https://api.coingecko.com/api/v3/simple/price?ids={ids[symbol]}&vs_currencies=usd")[ids[symbol]]["usd"],
    )


def stock_usd(symbol: str) -> float:
    def stooq() -> float:
        rows = list(csv.DictReader(io.StringIO(fetch(f"https://stooq.com/q/l/?s={symbol.lower()}.us&f=sd2t2ohlcv&h&e=csv").decode())))
        return float(rows[0]["Close"])

    def yahoo() -> float:
        data = fetch_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=1d&interval=1d")
        return data["chart"]["result"][0]["meta"]["regularMarketPrice"]
    return first_ok(stooq, yahoo)


def gh_stars(repo: str) -> float:
    return float(fetch_json(f"https://api.github.com/repos/{repo}")["stargazers_count"])


def hn_top_titles(n: int = 3) -> list[str]:
    ids = fetch_json("https://hacker-news.firebaseio.com/v0/topstories.json")[:n]
    return [fetch_json(f"https://hacker-news.firebaseio.com/v0/item/{i}.json").get("title", "") for i in ids]


def bbc_top_titles(n: int = 12) -> list[str]:
    """The newest feed titles plus the top headlines of the bbc.com/news front page (which edition a browser gets
    depends on where it is, and live pages lead the front page without ever reaching the feed)."""
    root = ET.fromstring(fetch("https://feeds.bbci.co.uk/news/rss.xml"))
    titles = [item.findtext("title") or "" for item in root.iter("item")][:n]
    try:
        page = fetch("https://www.bbc.com/news").decode("utf-8", "replace")
        cards = re.findall(r'data-testid="card-headline"[^>]*>(.*?)</h2>', page, re.S)
        titles += [html.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in cards[:n]]
    except Exception:  # the feed alone still scores
        pass
    return [t for t in dict.fromkeys(titles) if t]


def current_temp_c(lat: float, lon: float) -> float:
    data = fetch_json(f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&current=temperature_2m")
    return float(data["current"]["temperature_2m"])


# ------------------------------------------------------------------ answer parsing

def fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c)).casefold()


MULT = {"k": 1e3, "thousand": 1e3, "m": 1e6, "mn": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9, "billion": 1e9,
        "t": 1e12, "trillion": 1e12}
NUM = re.compile(r"(?<![\w.])[-−]?\d[\d,]*(?:\.\d+)?(?:\s*(k|thousand|mn|million|bn|billion|trillion|m|b|t)\b)?", re.I)


def numbers(text: str) -> list[float]:
    out = []
    for m in NUM.finditer(text.replace(" ", " ")):
        raw = m.group(0)
        mult = m.group(1)
        digits = raw[: m.start(1) - m.start(0)] if mult else raw
        digits = digits.strip().replace("−", "-")
        # 1,234.56 (thousands separators) vs 1.234,56 is not expected here; a lone comma decimal "0,93" is
        if re.fullmatch(r"-?\d+,\d{1,2}", digits):
            digits = digits.replace(",", ".")
        else:
            digits = digits.replace(",", "")
        try:
            value = float(digits)
        except ValueError:
            continue
        out.append(value * MULT.get(mult.lower(), 1) if mult else value)
    return out


def near(answer: str, expected: float, rel: float = 0.0, abs_: float = 0.0) -> tuple[bool, str]:
    tol = max(abs(expected) * rel, abs_)
    vals = numbers(answer)
    ok = any(abs(v - expected) <= tol for v in vals)
    return ok, f"expected {expected:,.4g} ±{tol:,.4g}; numbers in answer {vals[:6]}"


TIME = re.compile(r"\b(\d{1,2})(?::|\.)(\d{2})\s*(a\.?m\.?|p\.?m\.?)?|\b(\d{1,2})\s*(a\.?m\.?|p\.?m\.?)", re.I)


def times(text: str) -> list[int]:
    """Minutes after midnight for every clock time in the text (12 h times with am/pm, or 24 h)."""
    out = []
    for m in TIME.finditer(text):
        if m.group(1):
            h, mi, ap = int(m.group(1)), int(m.group(2)), (m.group(3) or "").lower()
        else:
            h, mi, ap = int(m.group(4)), 0, m.group(5).lower()
        if h > 23 or mi > 59:
            continue
        if ap.startswith("p") and h < 12:
            h += 12
        if ap.startswith("a") and h == 12:
            h = 0
        out.append(h * 60 + mi)
    return out


def tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9']+", fold(text)) if len(t) >= 3}


# ------------------------------------------------------------------ checks

def check_answer(spec: dict, answer: str) -> tuple[bool, str]:
    kind = spec["kind"]
    a = answer or ""
    if not a.strip():
        return False, "no answer given"
    if kind == "contains_any":
        hit = [s for s in spec["any"] if fold(s) in fold(a)]
        return bool(hit), f"want any of {spec['any']}; answer={a[:100]!r}"
    if kind == "contains_all":
        miss = [s for s in spec["all"] if fold(s) not in fold(a)]
        return not miss, f"missing {miss}; answer={a[:100]!r}"
    if kind == "number":
        return near(a, float(spec["value"]), float(spec.get("rel", 0)), float(spec.get("abs", 0)))
    if kind == "number_range":
        vals = numbers(a)
        ok = any(lo <= v <= hi for v in vals for lo, hi in spec["ranges"])
        return ok, f"want a number in {spec['ranges']}; got {vals[:6]}"
    if kind == "fx":
        rate = fx_rate(spec["base"], spec["quote"])
        return near(a, rate * float(spec["amount"]), float(spec.get("rel", 0.03)))
    if kind == "crypto":
        return near(a, crypto_usd(spec["symbol"]), float(spec.get("rel", 0.03)))
    if kind == "stock":
        return near(a, stock_usd(spec["symbol"]), float(spec.get("rel", 0.04)))
    if kind == "gh_stars":
        return near(a, gh_stars(spec["repo"]), float(spec.get("rel", 0.03)))
    if kind == "temp_c":
        want = current_temp_c(spec["lat"], spec["lon"])
        vals = numbers(a)
        tol = float(spec.get("abs", 4.0))
        ok = any(abs(v - want) <= tol or abs((v - 32) * 5 / 9 - want) <= tol for v in vals)
        return ok, f"expected {want:.1f}°C ({want * 9 / 5 + 32:.0f}°F) ±{tol}°C; numbers {vals[:6]}"
    if kind == "tz_time":
        now = datetime.now(ZoneInfo(spec["tz"]))
        want = now.hour * 60 + now.minute
        got = times(a)
        tol = int(spec.get("minutes", 15))
        ok = any(min((g - want) % 1440, (want - g) % 1440) <= tol for g in got)
        return ok, f"expected {now:%H:%M} {spec['tz']} ±{tol} min; times in answer {[f'{g // 60:02d}:{g % 60:02d}' for g in got]}"
    if kind in ("hn_top", "bbc_top"):
        titles = hn_top_titles(int(spec.get("n", 3))) if kind == "hn_top" else bbc_top_titles(int(spec.get("n", 12)))
        have = tokens(a)
        best = max(((len(tokens(t) & have) / max(1, len(tokens(t))), t) for t in titles if tokens(t)), default=(0.0, ""))
        ok = best[0] >= float(spec.get("overlap", 0.6))
        return ok, f"best title overlap {best[0]:.2f} with {best[1][:80]!r}"
    raise ValueError(f"unknown answer kind {kind!r}")


def expected_answer(spec: dict) -> str:
    """A correct answer string for checker validation (fetched live where the check is live)."""
    kind = spec["kind"]
    if kind == "contains_any":
        return f"It is {spec['any'][0]}."
    if kind == "contains_all":
        return ", ".join(spec["all"])
    if kind == "number":
        return f"{spec['value']}"
    if kind == "number_range":
        lo, hi = spec["ranges"][0]
        mid = (lo + hi) / 2
        return f"about {mid:.0f}" if mid >= 1000 else f"about {mid:g}"
    if kind == "fx":
        return f"{fx_rate(spec['base'], spec['quote']) * float(spec['amount']):.2f} {spec['quote']}"
    if kind == "crypto":
        return f"${crypto_usd(spec['symbol']):,.2f}"
    if kind == "stock":
        return f"${stock_usd(spec['symbol']):,.2f}"
    if kind == "gh_stars":
        return f"{gh_stars(spec['repo']) / 1000:.1f}k stars"
    if kind == "temp_c":
        return f"{current_temp_c(spec['lat'], spec['lon']):.0f}°C"
    if kind == "tz_time":
        return datetime.now(ZoneInfo(spec["tz"])).strftime("%I:%M %p").lstrip("0")
    if kind == "hn_top":
        return hn_top_titles(1)[0]
    if kind == "bbc_top":
        return bbc_top_titles(1)[0]
    raise ValueError(kind)


WRONG_ANSWER = "I could not find that."

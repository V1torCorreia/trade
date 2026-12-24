"""Scout: picks the day's N most "trending" tickers to add to the watchlist.

1. Candidates (Alpaca, free with the paper account): most active by number of trades and by volume,
   the day's top gainers and losers, and tickers mentioned in the news of the last few hours.
2. Filters in code: plain symbol, tradable and fractionable on Alpaca, a stock (not an ETF),
   price >= min_price and market cap >= min_market_cap_b (yfinance).
3. Choice: one call to the "quick" model with the candidates and the headlines, which prefers the ones
   with real news behind them. If the LLM fails, the highest scores are kept.

It only suggests tickers: the agents decide whether to buy, and sizing applies the risk rules.
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Callable

from bridge.companies import company

SYMBOL_RE = re.compile(r"^[A-Z]{1,5}$")  # drops warrants, units, dotted share classes, etc.
FUND_RE = re.compile(r"\b(ETF|ETN|Fund|Trust|ProShares|Direxion|iShares|SPDR|Leveraged|[23]X)\b", re.I)


@dataclass(frozen=True)
class ScoutConfig:
    enabled: bool = False
    top_n: int = 3
    min_price: float = 5.0
    min_market_cap_b: float = 10.0  # billions of USD
    screener_top: int = 30          # how many tickers to request from each screener list
    shortlist: int = 10             # how many filtered candidates go to the LLM
    max_checks: int = 40            # cap on candidates checked on yfinance
    news_hours: int = 24
    use_llm: bool = True


@dataclass
class Candidate:
    symbol: str
    sources: list[str] = field(default_factory=list)
    news: int = 0
    change_pct: float | None = None
    name: str = ""
    price: float | None = None
    market_cap_b: float | None = None
    headlines: list[str] = field(default_factory=list)

    @property
    def score(self) -> float:
        # each list it appears on is worth 1; news weighs little (Benzinga covers a lot of small stuff)
        return len(self.sources) + 0.3 * min(self.news, 10)


@dataclass
class ScoutResult:
    picks: list[dict]            # [{"symbol", "reason"}]
    method: str                  # "llm" | "score" | "none"
    shortlist: list[dict]
    rejected: dict[str, str]
    error: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


# pure logic (tested) ----------------------------------------------------------

def merge_sources(most_trades: list[str], most_volume: list[str],
                  gainers: list[tuple[str, float]], losers: list[tuple[str, float]],
                  news_counts: dict[str, int]) -> dict[str, Candidate]:
    cands: dict[str, Candidate] = {}

    def get(sym: str) -> Candidate:
        return cands.setdefault(sym, Candidate(sym))

    for sym in most_trades:
        get(sym).sources.append("most trades")
    for sym in most_volume:
        get(sym).sources.append("most volume")
    for sym, pct in gainers:
        c = get(sym)
        c.sources.append("top gainers")
        c.change_pct = pct
    for sym, pct in losers:
        c = get(sym)
        c.sources.append("top losers")
        c.change_pct = pct
    for sym, n in news_counts.items():
        if n >= 2 or sym in cands:  # a single news item is not enough to be a candidate
            get(sym).news = n
    return cands


def rank(cands: dict[str, Candidate], exclude: set[str]) -> list[Candidate]:
    """By score; without the excluded ones or another share class of the same company (GOOG if GOOGL is there)."""
    taken = {company(s) for s in exclude}
    out = []
    pool = (c for c in cands.values() if SYMBOL_RE.match(c.symbol))
    for c in sorted(pool, key=lambda c: (-c.score, c.symbol)):
        if company(c.symbol) not in taken:
            taken.add(company(c.symbol))
            out.append(c)
    return out


def rejection(asset, info: dict, cfg: ScoutConfig) -> str | None:
    """Reason to reject the candidate, or None if it passes. `asset` is the Alpaca Asset (or None)."""
    if asset is None:
        return "not on Alpaca"
    if not asset.tradable:
        return "not tradable on Alpaca"
    if not asset.fractionable:
        return "not fractionable"
    if FUND_RE.search(asset.name or ""):
        return "looks like an ETF/fund"
    if info.get("quote_type") and info["quote_type"] != "EQUITY":
        return f"not a stock ({info['quote_type']})"
    price, cap = info.get("price"), info.get("market_cap_b")
    if price is None or cap is None:
        return "no price/market cap"
    if price < cfg.min_price:
        return f"price {price:.2f} < {cfg.min_price:g}"
    if cap < cfg.min_market_cap_b:
        return f"market cap {cap:.1f}B < {cfg.min_market_cap_b:g}B"
    return None


def parse_picks(text: str, allowed: list[str], n: int) -> list[dict]:
    """Reads {"picks": [{"symbol", "reason"}]} from the LLM reply; only accepts symbols from the shortlist."""
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        return []
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return []
    out, seen = [], set()
    for item in data.get("picks", []) if isinstance(data, dict) else []:
        if not isinstance(item, dict):
            continue
        sym = str(item.get("symbol", "")).strip().upper()
        if sym in allowed and sym not in seen:
            seen.add(sym)
            out.append({"symbol": sym, "reason": " ".join(str(item.get("reason", "")).split())[:300]})
    return out[:n]


def build_prompt(shortlist: list[Candidate], n: int, language: str) -> str:
    lines = []
    for c in shortlist:
        change = f"{c.change_pct:+.1f}%" if c.change_pct is not None else "n/a"
        lines.append(f"- {c.symbol} ({c.name}) | price {c.price:.2f} | change {change} | "
                     f"cap. {c.market_cap_b:.0f}B | lists: {', '.join(c.sources) or '-'} | news: {c.news}")
        lines.extend(f"    · {h}" for h in c.headlines[:3])
    return (
        "You are screening US stocks for a daily multi-agent equity analysis. Below are today's most active "
        "and most-moving large caps, with recent headlines.\n\n"
        + "\n".join(lines)
        + f"\n\nChoose the {n} stocks most worth a full analysis over the next few days. Prefer stocks whose "
        "activity is explained by a concrete catalyst in the headlines (earnings, guidance, product, deal, "
        "regulation); avoid moves with no news behind them. This is a shortlist for analysis, not a buy list.\n"
        f"Write each reason in {language}, one sentence.\n"
        'Reply with JSON only: {"picks": [{"symbol": "XXX", "reason": "..."}]}'
    )


# network ---------------------------------------------------------------------

def _clients():
    from alpaca.data.historical.news import NewsClient
    from alpaca.data.historical.screener import ScreenerClient

    key, secret = os.environ["ALPACA_API_KEY"], os.environ["ALPACA_SECRET_KEY"]
    return ScreenerClient(key, secret), NewsClient(key, secret)


def _gather(screener, news_client, cfg: ScoutConfig) -> tuple[dict[str, Candidate], list]:
    from alpaca.data.enums import MostActivesBy
    from alpaca.data.requests import MarketMoversRequest, MostActivesRequest, NewsRequest

    top = min(cfg.screener_top, 100)
    by_trades = screener.get_most_actives(MostActivesRequest(top=top, by=MostActivesBy.TRADES))
    by_volume = screener.get_most_actives(MostActivesRequest(top=top, by=MostActivesBy.VOLUME))
    movers = screener.get_market_movers(MarketMoversRequest(top=min(top, 50)))
    news = news_client.get_news(NewsRequest(start=datetime.now(UTC) - timedelta(hours=cfg.news_hours),
                                            limit=200, sort="desc")).data.get("news", [])
    counts = Counter(s for item in news for s in (item.symbols or []))
    cands = merge_sources(
        [a.symbol for a in by_trades.most_actives], [a.symbol for a in by_volume.most_actives],
        [(m.symbol, m.percent_change) for m in movers.gainers],
        [(m.symbol, m.percent_change) for m in movers.losers], dict(counts))
    return cands, news


def _yf_info(symbol: str) -> dict:
    import yfinance as yf

    fi = yf.Ticker(symbol).fast_info
    cap = fi.get("marketCap")
    return {"price": fi.get("lastPrice"), "market_cap_b": cap / 1e9 if cap else None,
            "quote_type": fi.get("quoteType")}


def _headlines(news_client, symbols: list[str], hours: int, known: list) -> dict[str, list[str]]:
    from alpaca.data.requests import NewsRequest

    out: dict[str, list[str]] = {s: [] for s in symbols}
    items = list(known)
    try:  # the general news may not cover them all; ask for the candidates' own (last 3 days)
        items += news_client.get_news(NewsRequest(symbols=",".join(symbols), limit=50, sort="desc",
                                                  start=datetime.now(UTC) - timedelta(hours=max(hours, 72))
                                                  )).data.get("news", [])
    except Exception:
        pass
    for item in items:
        for s in item.symbols or []:
            if s in out and item.headline not in out[s] and len(out[s]) < 3:
                out[s].append(item.headline)
    return out


def _ask_llm(prompt: str, ta_overrides: dict) -> str:
    from tradingagents.default_config import DEFAULT_CONFIG
    from tradingagents.llm_clients.factory import create_tier_client

    config = {**DEFAULT_CONFIG, **ta_overrides}
    reply = create_tier_client(config, "quick").get_llm().invoke(prompt)
    content = reply.content
    if isinstance(content, list):
        content = " ".join(c.get("text", "") for c in content if isinstance(c, dict))
    return content


def scout(trading, cfg: ScoutConfig, exclude: set[str], ta_overrides: dict,
          log: Callable[[str], None] = print) -> ScoutResult:
    from alpaca.trading.enums import AssetClass, AssetStatus
    from alpaca.trading.requests import GetAssetsRequest

    screener, news_client = _clients()
    cands, news = _gather(screener, news_client, cfg)
    ranked = rank(cands, exclude)
    log(f"scout: {len(cands)} candidates, {len(ranked)} not on the current list")

    assets = {a.symbol: a for a in trading.get_all_assets(
        GetAssetsRequest(status=AssetStatus.ACTIVE, asset_class=AssetClass.US_EQUITY))}
    shortlist: list[Candidate] = []
    rejected: dict[str, str] = {}
    for c in ranked[: cfg.max_checks]:
        asset = assets.get(c.symbol)
        info = {}
        if asset is not None and asset.tradable and asset.fractionable:
            try:
                info = _yf_info(c.symbol)
            except Exception as exc:
                rejected[c.symbol] = f"yfinance: {type(exc).__name__}"
                continue
        if (why := rejection(asset, info, cfg)) is not None:
            rejected[c.symbol] = why
            continue
        c.name, c.price, c.market_cap_b = asset.name or "", info["price"], info["market_cap_b"]
        shortlist.append(c)
        if len(shortlist) >= cfg.shortlist:
            break
    log(f"scout: {len(shortlist)} passed the filters "
        f"({', '.join(c.symbol for c in shortlist) or 'none'}); {len(rejected)} rejected")
    if not shortlist:
        return ScoutResult([], "none", [], rejected)

    for sym, hs in _headlines(news_client, [c.symbol for c in shortlist], cfg.news_hours, news).items():
        next(c for c in shortlist if c.symbol == sym).headlines = hs

    picks, method, error = [], "score", None
    if cfg.use_llm:
        try:
            language = (ta_overrides.get("output_language")
                        or os.environ.get("TRADINGAGENTS_OUTPUT_LANGUAGE") or "English")
            log(f"scout: asking the LLM for the best {cfg.top_n} of {len(shortlist)}...")
            text =_ask_llm(build_prompt(shortlist, cfg.top_n, language), ta_overrides)
            picks = parse_picks(text, [c.symbol for c in shortlist], cfg.top_n)
            method = "llm"
            if not picks:
                error = "LLM reply had no valid picks"
        except Exception as exc:
            error = f"LLM: {type(exc).__name__}: {exc}"
    if len(picks) < cfg.top_n:  # fills up (or replaces) with the highest scores
        chosen = {p["symbol"] for p in picks}
        for c in shortlist:
            if len(picks) >= cfg.top_n:
                break
            if c.symbol not in chosen:
                picks.append({"symbol": c.symbol, "reason": f"score {c.score:.1f}: {', '.join(c.sources)}"})
        method = "llm+score" if method == "llm" and chosen else "score"
    if error:
        log(f"scout: {error}; used the score")
    return ScoutResult(picks, method, [asdict(c) | {"score": c.score} for c in shortlist], rejected, error)

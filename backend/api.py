from __future__ import annotations

import os
import json
import time
import threading
import logging
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from main import analyze, backtest, build_trade_plan, fetch_candles_with_source, fetch_funding_snapshot, fetch_spot_price_with_source
from backend.paper_trader import paper_trader

COINGECKO_BASE = "https://api.coingecko.com/api/v3"
NEWS_FEEDS = [
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("Bitcoin Magazine", "https://bitcoinmagazine.com/feed"),
]


def headline_context(title: str) -> dict[str, Any]:
    text = title.lower()
    themes = []
    rules = {
        "macro_policy": ("fed", "federal reserve", "interest rate", "inflation", "cpi", "treasury yield"),
        "regulation": ("sec", "regulat", "lawmakers", "legislation", "court", "ban"),
        "etf_institutional": (" etf", "institution", "fund inflow", "fund outflow", "asset manager"),
        "exchange_market_structure": ("exchange", "liquidat", "derivative", "funding rate", "trading volume"),
        "network_mining": ("mining", "hashrate", "miner", "halving", "network upgrade"),
        "security": ("hack", "exploit", "breach", "stolen", "vulnerability"),
        "adoption": ("adopt", "payment", "merchant", "legal tender", "reserve"),
    }
    for theme, keywords in rules.items():
        if any(word in text for word in keywords):
            themes.append(theme)
    return {
        "themes": themes or ["general_bitcoin"],
        "risk_flag": "security_or_market_stress" if any(word in text for word in ("hack", "exploit", "breach", "stolen", "liquidat", "insolv")) else None,
    }

app = FastAPI(title="BTC Signal Lab API", version="0.3.0", description="BTC/USDT research dashboard with autonomous paper trading only")
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ORIGINS", "http://localhost:5173").split(","),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT"],
    allow_headers=["*"],
)


class PaperSettings(BaseModel):
    interval: str = Field("1h", pattern=r"^(15m|1h|4h|1d)$")
    starting_balance_usdt: float = Field(10000.0, ge=100, le=10_000_000)
    risk_per_trade_usdt: float = Field(10.0, gt=0)
    daily_loss_limit_usdt: float = Field(50.0, gt=0)
    max_exposure_pct: float = Field(50.0, gt=0, le=100)


paper_worker_stop = threading.Event()
paper_workers: list[threading.Thread] = []
logger = logging.getLogger(__name__)


def send_telegram_signal(analysis: dict[str, Any]) -> None:
    """Send one qualified, closed-candle directional signal to the configured chat."""
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return
    signal_id = analysis.get("candle_as_of_utc")
    if not signal_id or paper_trader.telegram_signal_was_sent(signal_id):
        return
    signal = analysis.get("signal")
    quality = analysis.get("data_quality", {}).get("price_cross_check", {}).get("status")
    news_status = analysis.get("news", {}).get("status")
    risk_flags = analysis.get("data_quality", {}).get("headline_risk_flags_last_24h", 0)
    if signal not in {"LONG", "SHORT"} or quality != "consistent" or news_status not in {"available", "partial"} or risk_flags:
        return
    plan = analysis.get("trade_plan", {})
    zone = plan.get("entry_zone", {})
    message = (
        f"🌊 Ocean Bot · BTCUSDT {signal}\n"
        f"Timeframe: {analysis.get('interval', '1h')} | Closed candle: {signal_id}\n"
        f"Price: {analysis.get('price', 'n/a')} USDT\n"
        f"Entry zone: {zone.get('low', 'n/a')}–{zone.get('high', 'n/a')} USDT\n"
        f"Stop: {plan.get('stop_loss', 'n/a')} | Target: {plan.get('take_profit', 'n/a')} USDT\n"
        "Research alert only. No exchange order was placed."
    )
    body = json.dumps({"chat_id": chat_id, "text": message}).encode("utf-8")
    request = Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            result = json.loads(response.read().decode("utf-8"))
        if result.get("ok"):
            paper_trader.mark_telegram_signal_sent(signal_id)
        else:
            logger.warning("Telegram rejected signal notification: %s", result.get("description", "unknown error"))
    except Exception:
        logger.exception("Could not deliver Telegram signal notification")


def paper_price_monitor_loop() -> None:
    """Poll public Binance spot data and manage simulated exits."""
    while not paper_worker_stop.is_set():
        try:
            state = paper_trader.status()
            if state["enabled"] or state["open_position"]:
                price, source = fetch_spot_price_with_source("BTCUSDT")
                paper_trader.update_price(price, datetime.now(timezone.utc).isoformat(), source)
        except Exception as exc:
            paper_trader.report_error(str(exc))
        paper_worker_stop.wait(5)


def paper_signal_loop() -> None:
    """Refresh full gated analysis independently from the paper stop monitor."""
    next_analysis_at = 0.0
    while not paper_worker_stop.is_set():
        try:
            state = paper_trader.status()
            telegram_configured = bool(os.getenv("TELEGRAM_BOT_TOKEN") and os.getenv("TELEGRAM_CHAT_ID"))
            if (state["enabled"] or telegram_configured) and time.monotonic() >= next_analysis_at:
                analysis = get_analysis(interval=state["settings"]["interval"], candles_count=200)
                send_telegram_signal(analysis)
                if state["enabled"]:
                    paper_trader.evaluate(analysis)
                next_analysis_at = time.monotonic() + 60
            elif not state["enabled"] and not telegram_configured:
                next_analysis_at = 0.0
        except Exception as exc:
            paper_trader.report_error(str(exc))
            next_analysis_at = time.monotonic() + 60
        paper_worker_stop.wait(3)


@app.on_event("startup")
def start_paper_worker() -> None:
    global paper_workers
    paper_worker_stop.clear()
    paper_workers = [
        threading.Thread(target=paper_price_monitor_loop, name="btc-paper-price-monitor", daemon=True),
        threading.Thread(target=paper_signal_loop, name="btc-paper-signal-worker", daemon=True),
    ]
    for worker in paper_workers:
        worker.start()


@app.on_event("shutdown")
def stop_paper_worker() -> None:
    paper_worker_stop.set()
    for worker in paper_workers:
        if worker.is_alive():
            worker.join(timeout=3)


def get_json(url: str, headers: dict[str, str] | None = None) -> Any:
    request_headers = {"User-Agent": "btc-signal-lab/0.2", "Accept": "application/json"}
    request_headers.update(headers or {})
    req = Request(url, headers=request_headers)
    with urlopen(req, timeout=12) as response:
        return json.loads(response.read().decode("utf-8"))


def coingecko_market() -> dict[str, Any]:
    params = urlencode({"vs_currency": "usd", "ids": "bitcoin", "price_change_percentage": "24h,7d,30d"})
    headers = {}
    api_key = os.getenv("COINGECKO_DEMO_API_KEY")
    if api_key:
        headers["x-cg-demo-api-key"] = api_key
    rows = get_json(f"{COINGECKO_BASE}/coins/markets?{params}", headers)
    if not rows:
        raise ValueError("CoinGecko returned no Bitcoin market data")
    row = rows[0]
    return {
        "provider": "CoinGecko",
        "updated_at": row.get("last_updated"),
        "price_usd": row.get("current_price"),
        "market_cap_usd": row.get("market_cap"),
        "market_cap_rank": row.get("market_cap_rank"),
        "total_volume_24h_usd": row.get("total_volume"),
        "circulating_supply_btc": row.get("circulating_supply"),
        "max_supply_btc": row.get("max_supply"),
        "supply_issued_pct": round(row["circulating_supply"] / row["max_supply"] * 100, 2) if row.get("circulating_supply") and row.get("max_supply") else None,
        "change_24h_pct": row.get("price_change_percentage_24h_in_currency", row.get("price_change_percentage_24h")),
        "change_7d_pct": row.get("price_change_percentage_7d_in_currency"),
        "change_30d_pct": row.get("price_change_percentage_30d_in_currency"),
        "ath_usd": row.get("ath"),
        "ath_drawdown_pct": row.get("ath_change_percentage"),
    }


def news_items() -> dict[str, Any]:
    items = []
    errors = []
    for source, url in NEWS_FEEDS:
        try:
            req = Request(url, headers={"User-Agent": "BTC-Signal-Lab/0.2 (news-reader)", "Accept": "application/rss+xml, application/xml, text/xml"})
            with urlopen(req, timeout=9) as response:
                xml_data = response.read(1_500_000)
            root = ET.fromstring(xml_data)
            for item in root.findall(".//item"):
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                published = (item.findtext("pubDate") or "").strip()
                description = (item.findtext("description") or "").strip()
                if not title or not link:
                    continue
                # Show Bitcoin-specific headlines only; do not infer sentiment from keyword counts.
                if not any(term in title.lower() for term in ("bitcoin", "btc", "crypto", "cryptocurrency")):
                    continue
                try:
                    published_at = parsedate_to_datetime(published).astimezone(timezone.utc).isoformat() if published else None
                except (TypeError, ValueError, OverflowError):
                    published_at = None
                items.append({"source": source, "title": title, "url": link, "published_at": published_at, **headline_context(title)})
        except Exception as exc:
            errors.append({"source": source, "message": str(exc)[:180]})
    items.sort(key=lambda x: x.get("published_at") or "", reverse=True)
    status = "unavailable" if len(errors) == len(NEWS_FEEDS) else "partial" if errors else "available"
    return {"status": status, "method": "RSS headlines; human interpretation required", "items": items[:12], "source_errors": errors}


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "btc-signal-lab-api", "time_utc": datetime.now(timezone.utc).isoformat()}


@app.get("/api/analysis")
def get_analysis(interval: str = Query("1h", pattern=r"^(1m|3m|5m|15m|30m|1h|2h|4h|6h|12h|1d|3d|1w)$"), candles_count: int = Query(200, ge=50, le=1000)):
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            candle_future = pool.submit(fetch_candles_with_source, "BTCUSDT", interval, candles_count)
            ticker_future = pool.submit(fetch_spot_price_with_source, "BTCUSDT")
            funding_future = pool.submit(fetch_funding_snapshot, "BTCUSDT")
            market_future = pool.submit(coingecko_market)
            news_future = pool.submit(news_items)
            candles, candle_base = candle_future.result()
            try:
                spot_price, ticker_base = ticker_future.result()
                ticker_error = None
            except Exception as exc:
                spot_price, ticker_base, ticker_error = None, None, str(exc)[:200]
            try:
                funding_snapshot = funding_future.result()
                funding_error = None
            except Exception as exc:
                funding_snapshot, funding_error = None, str(exc)[:300]
            funding = funding_snapshot["rate"] if funding_snapshot else None
            try:
                market = market_future.result()
            except Exception as exc:
                market = {"provider": "CoinGecko", "error": str(exc)[:180]}
            news = news_future.result()
        signal = analyze(candles, funding, "BTCUSDT", interval)
        signal["candle_close_price"] = signal["price"]
        signal["price"] = spot_price if spot_price is not None else signal["candle_close_price"]
        signal["indicators"]["chart"] = [{"time": c.open_time, "open": c.open, "high": c.high, "low": c.low, "close": c.close, "volume": c.volume} for c in candles[-100:]]
        signal["fundamental_context"] = {
            **market,
            "assessment": "Market capitalization, supply, valuation, and multi-day returns are context; they are not a reliable standalone short-term direction signal.",
            "directional_vote": "excluded_from_short_term_score",
        }
        signal["news"] = news
        signal["fundamental_context"]["additional_coverage"] = {
            "on_chain_flows": "not_connected",
            "stablecoin_supply": "not_connected",
            "macro_calendar": "not_connected",
        }
        signal["data_coverage"].update({"coin_gecko_fundamentals": "available" if not market.get("error") else "unavailable", "news": news["status"], "news_interpretation": "human_review_required", "live_spot_ticker": "available" if spot_price is not None else "unavailable"})
        signal["candle_as_of_utc"] = signal["as_of_utc"]
        generated_at = datetime.now(timezone.utc)
        signal["analysis_generated_at_utc"] = generated_at.isoformat()
        signal["candle_age_seconds"] = max(0, int(generated_at.timestamp() - candles[-1].close_time / 1000))
        signal_before_data_gates = signal["signal"]
        cross_check = {"status": "unavailable", "threshold_pct": 1.5, "difference_pct": None}
        if spot_price is None:
            signal["signal"] = "WAIT"
            signal["reasons"].append("Live Binance ticker is unavailable; no entry plan is issued.")
            signal["analysis_status"] = "wait_live_price_unavailable"
        elif market.get("price_usd") and market.get("updated_at"):
            try:
                cg_time = datetime.fromisoformat(market["updated_at"].replace("Z", "+00:00"))
                age_seconds = max(0, (generated_at - cg_time).total_seconds())
                difference_pct = abs(spot_price - float(market["price_usd"])) / spot_price * 100
                cross_check.update({"difference_pct": round(difference_pct, 3), "reference_price_usd": market["price_usd"], "reference_updated_at": market["updated_at"], "reference_age_seconds": int(age_seconds)})
                if age_seconds > 1800:
                    cross_check["status"] = "stale_reference"
                elif difference_pct > cross_check["threshold_pct"]:
                    cross_check["status"] = "mismatch"
                    signal["signal"] = "WAIT"
                    signal["reasons"].append(f"Price cross-check mismatch: Binance and CoinGecko differ by {difference_pct:.2f}% (limit {cross_check['threshold_pct']:.1f}%).")
                    signal["analysis_status"] = "wait_price_mismatch"
                else:
                    cross_check["status"] = "consistent"
            except (TypeError, ValueError):
                cross_check["status"] = "unavailable"

        # Headline tags can pause a setup for review; they never create a directional vote.
        flagged_headlines = []
        for item in news["items"]:
            if not item.get("risk_flag") or not item.get("published_at"):
                continue
            try:
                published = datetime.fromisoformat(item["published_at"].replace("Z", "+00:00"))
                if 0 <= (generated_at - published).total_seconds() <= 86400:
                    flagged_headlines.append(item)
            except ValueError:
                continue
        if flagged_headlines and signal["signal"] in {"LONG", "SHORT"}:
            signal["signal"] = "WAIT"
            signal["reasons"].append("A recent headline matched a security/market-stress keyword; verify the linked report before considering a trade.")
            signal["analysis_status"] = "wait_headline_review"

        signal["signal_before_safety_gates"] = signal_before_data_gates
        if signal["signal"] == "WAIT" and signal_before_data_gates in {"LONG", "SHORT"}:
            signal["evidence_strength"] = "withheld"
        signal["action"] = {"LONG": "BUY / LONG", "SHORT": "SELL / SHORT", "WAIT": "WAIT · NO TRADE"}[signal["signal"]]
        signal["trade_plan"] = build_trade_plan(signal["signal"], spot_price or 0, signal["indicators"]["atr_14"], interval, candles[-1].close_time)
        signal["data_quality"] = {"price_cross_check": cross_check, "headline_risk_flags_last_24h": len(flagged_headlines), "synthetic_data_used": False}
        signal["provenance"] = {
            "technical": {
                "provider": "Binance Spot REST API",
                "endpoint": f"{candle_base}/api/v3/klines",
                "symbol": "BTCUSDT",
                "interval": interval,
                "latest_candle_open_utc": datetime.fromtimestamp(candles[-1].open_time / 1000, timezone.utc).isoformat(),
                "latest_candle_close_utc": signal["candle_as_of_utc"],
                "candle_state": "closed",
            },
            "derivatives": {
                "provider": "Binance USDⓈ-M Futures REST API",
                "endpoint": funding_snapshot["source"] if funding_snapshot else "https://fapi.binance.com/fapi/v1/premiumIndex",
                "status": "available" if funding is not None else "unavailable",
                "funding_time_utc": datetime.fromtimestamp(funding_snapshot["funding_time"] / 1000, timezone.utc).isoformat() if funding_snapshot else None,
                "observed_at_utc": datetime.fromtimestamp(funding_snapshot["observed_at"] / 1000, timezone.utc).isoformat() if funding_snapshot and funding_snapshot.get("observed_at") else None,
                "error": funding_error,
            },
            "live_ticker": {
                "provider": "Binance Spot REST API",
                "endpoint": f"{ticker_base}/api/v3/ticker/price" if ticker_base else None,
                "observed_at": generated_at.isoformat() if spot_price is not None else None,
                "status": "available" if spot_price is not None else "unavailable",
                "error": ticker_error,
            },
            "fundamentals": {
                "provider": "CoinGecko API",
                "endpoint": "https://api.coingecko.com/api/v3/coins/markets",
                "status": signal["data_coverage"]["coin_gecko_fundamentals"],
                "updated_at": market.get("updated_at"),
                "error": market.get("error"),
            },
            "news": {
                "method": "Publisher RSS feeds; headlines are not independently fact-checked by this app",
                "sources": [{"name": source, "url": url} for source, url in NEWS_FEEDS],
                "themes_note": "Theme and risk tags are keyword heuristics, not fact checks or sentiment analysis.",
            },
        }
        return signal
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Analysis data unavailable: {str(exc)[:300]}") from exc


@app.get("/api/backtest")
def get_backtest(interval: str = Query("1h", pattern=r"^(1m|3m|5m|15m|30m|1h|2h|4h|6h|12h|1d|3d|1w)$")):
    try:
        candles, source = fetch_candles_with_source("BTCUSDT", interval, 1000)
        result = backtest(candles, "BTCUSDT", interval)
        result["candle_endpoint"] = f"{source}/api/v3/klines"
        return result
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Backtest data unavailable: {str(exc)[:300]}") from exc


@app.get("/api/paper/status")
def get_paper_status():
    return paper_trader.status()


@app.put("/api/paper/settings")
def put_paper_settings(settings: PaperSettings):
    if settings.risk_per_trade_usdt > settings.starting_balance_usdt * 0.02:
        raise HTTPException(status_code=422, detail="Paper risk per trade is capped at 2% of the virtual starting balance.")
    if settings.daily_loss_limit_usdt > settings.starting_balance_usdt * 0.10:
        raise HTTPException(status_code=422, detail="Paper daily loss limit is capped at 10% of the virtual starting balance.")
    try:
        return paper_trader.configure(settings.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/paper/enable")
def enable_paper_trading():
    try:
        return paper_trader.set_enabled(True)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/paper/pause")
def pause_paper_trading():
    return paper_trader.set_enabled(False)


@app.post("/api/paper/flatten")
def flatten_paper_position():
    try:
        price, _ = fetch_spot_price_with_source("BTCUSDT")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Cannot safely mark paper close without live Binance spot data: {str(exc)[:200]}") from exc
    return paper_trader.close_position(price, datetime.now(timezone.utc).isoformat())


web_dist = Path(__file__).resolve().parent.parent / "frontend" / "dist"
if web_dist.is_dir():
    from fastapi.staticfiles import StaticFiles

    app.mount("/", StaticFiles(directory=web_dist, html=True), name="dashboard")

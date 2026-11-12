from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

SPOT_BASES = (
    "https://data-api.binance.vision",
    "https://api.binance.com",
    "https://api-gcp.binance.com",
    "https://api1.binance.com",
    "https://api2.binance.com",
    "https://api3.binance.com",
    "https://api4.binance.com",
)
FUTURES_BASE = "https://fapi.binance.com"


class ProviderRateLimitError(RuntimeError):
    pass


@dataclass
class Candle:
    open_time: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    close_time: int


def get_json(url: str, timeout: int = 10) -> Any:
    req = Request(url, headers={"User-Agent": "btc-signal-lab/0.1", "Accept": "application/json"})
    try:
        with urlopen(req, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        if exc.code in {418, 429}:
            raise ProviderRateLimitError(f"HTTP {exc.code} rate limit from {exc.url}; stopping retries to respect provider backoff") from exc
        raise RuntimeError(f"HTTP {exc.code} from {exc.url}") from exc
    except (URLError, TimeoutError) as exc:
        raise RuntimeError(f"Network request failed for {url}: {getattr(exc, 'reason', exc)}") from exc


def fetch_candles_with_source(symbol: str, interval: str, limit: int) -> tuple[list[Candle], str]:
    query = urlencode({"symbol": symbol, "interval": interval, "limit": min(limit + 1, 1000)})
    errors = []
    for base in SPOT_BASES:
        try:
            rows = get_json(f"{base}/api/v3/klines?{query}", timeout=4)
            now_ms = int(time.time() * 1000)
            candles = [Candle(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]), int(r[6])) for r in rows]
            # Never calculate a signal from Binance's still-forming current candle.
            closed = [candle for candle in candles if candle.close_time < now_ms]
            if len(closed) >= 50:
                return closed, base
            errors.append(f"{base}: only {len(closed)} closed candles returned")
        except ProviderRateLimitError:
            raise
        except RuntimeError as exc:
            errors.append(f"{base}: {exc}")
    raise RuntimeError("All Binance Spot candle endpoints failed: " + "; ".join(errors))


def fetch_candles(symbol: str, interval: str, limit: int) -> list[Candle]:
    candles, _ = fetch_candles_with_source(symbol, interval, limit)
    return candles


def fetch_spot_price_with_source(symbol: str) -> tuple[float, str]:
    query = urlencode({"symbol": symbol})
    errors = []
    for base in SPOT_BASES:
        try:
            payload = get_json(f"{base}/api/v3/ticker/price?{query}", timeout=4)
            price = float(payload["price"])
            if price > 0:
                return price, base
            raise ValueError("ticker returned a non-positive price")
        except ProviderRateLimitError:
            raise
        except (RuntimeError, KeyError, TypeError, ValueError) as exc:
            errors.append(f"{base}: {exc}")
    raise RuntimeError("All Binance Spot ticker endpoints failed: " + "; ".join(errors))


def interval_milliseconds(interval: str) -> int:
    unit_ms = {"m": 60_000, "h": 3_600_000, "d": 86_400_000, "w": 604_800_000}
    try:
        return int(interval[:-1]) * unit_ms[interval[-1]]
    except (KeyError, ValueError, IndexError) as exc:
        raise ValueError(f"Unsupported interval for trade plan: {interval}") from exc


def build_trade_plan(signal: str, reference_price: float, atr: float, interval: str, candle_close_time: int) -> dict[str, Any]:
    if signal not in {"LONG", "SHORT"} or reference_price <= 0 or atr <= 0:
        return {"status": "no_trade", "entry_zone": None, "stop_loss": None, "take_profit": None, "reason": "No directional signal or valid live price/ATR."}

    if signal == "LONG":
        zone_low, zone_high = reference_price - 0.20 * atr, reference_price + 0.05 * atr
        stop = zone_low - atr
        direction = 1
    else:
        zone_low, zone_high = reference_price - 0.05 * atr, reference_price + 0.20 * atr
        stop = zone_high + atr
        direction = -1
    entry_mid = (zone_low + zone_high) / 2
    risk_per_btc = abs(entry_mid - stop)
    reward_multiple = 1.5
    target = entry_mid + direction * reward_multiple * risk_per_btc
    digits = 2 if reference_price >= 100 else 4
    valid_until_ms = candle_close_time + interval_milliseconds(interval)
    return {
        "status": "indicative_plan",
        "method": "ATR-based zone around live Binance spot price; not a support/resistance guarantee.",
        "entry_zone": {"low": round(zone_low, digits), "high": round(zone_high, digits), "unit": "USDT per BTC"},
        "stop_loss": round(stop, digits),
        "take_profit": round(target, digits),
        "risk_reward_target": reward_multiple,
        "risk_per_btc_usdt": round(risk_per_btc, digits),
        "valid_until_utc": datetime.fromtimestamp(valid_until_ms / 1000, timezone.utc).isoformat(),
        "sizing": "Not set; enter a dollar risk budget in the dashboard to estimate BTC size.",
        "limitations": "Indicative only. Limit orders may not fill. Fees, spread, funding, slippage, leverage, and liquidation risk are excluded. No order is placed.",
    }


def fetch_funding_snapshot(symbol: str) -> dict[str, float | int] | None:
    query = urlencode({"symbol": symbol})
    # premiumIndex exposes Binance's current/last-settled funding rate and next funding time.
    try:
        payload = get_json(f"{FUTURES_BASE}/fapi/v1/premiumIndex?{query}", timeout=4)
        rate = float(payload["lastFundingRate"])
        if not (-1 <= rate <= 1):
            raise ValueError("funding rate outside expected range")
        return {"rate": rate, "funding_time": int(payload["nextFundingTime"]), "observed_at": int(payload.get("time", 0)), "source": f"{FUTURES_BASE}/fapi/v1/premiumIndex"}
    except ProviderRateLimitError:
        raise
    except (RuntimeError, KeyError, TypeError, ValueError) as exc:
        raise RuntimeError(f"Binance USDⓈ-M funding endpoint failed: {str(exc)[:220]}") from exc


def fetch_funding(symbol: str) -> float | None:
    snapshot = fetch_funding_snapshot(symbol)
    return snapshot["rate"] if snapshot else None


def ema(values: list[float], period: int) -> float:
    if len(values) < period:
        raise ValueError(f"Need at least {period} closes")
    alpha = 2 / (period + 1)
    value = statistics.mean(values[:period])
    for point in values[period:]:
        value = alpha * point + (1 - alpha) * value
    return value


def rsi(values: list[float], period: int = 14) -> float:
    diffs = [b - a for a, b in zip(values, values[1:])]
    if len(diffs) < period:
        raise ValueError(f"Need at least {period + 1} closes")
    gains = [max(x, 0) for x in diffs[-period:]]
    losses = [max(-x, 0) for x in diffs[-period:]]
    avg_gain, avg_loss = statistics.mean(gains), statistics.mean(losses)
    if avg_loss == 0:
        return 100.0 if avg_gain else 50.0
    return 100 - 100 / (1 + avg_gain / avg_loss)


def analyze(candles: list[Candle], funding: float | None, symbol: str, interval: str) -> dict[str, Any]:
    if len(candles) < 50:
        raise ValueError("At least 50 candles are needed for a stable analysis")
    closes = [c.close for c in candles]
    last = candles[-1]
    basis = statistics.mean(closes[-20:])
    deviation = statistics.pstdev(closes[-20:])
    upper, lower = basis + 2 * deviation, basis - 2 * deviation
    rsi_value = rsi(closes)
    ema_fast, ema_slow = ema(closes, 12), ema(closes, 26)
    atr = statistics.mean([max(c.high - c.low, abs(c.high - candles[i - 1].close), abs(c.low - candles[i - 1].close)) for i, c in enumerate(candles[-14:], start=len(candles) - 14)])
    avg_volume = statistics.mean([c.volume for c in candles[-21:-1]])
    volume_ratio = last.volume / avg_volume if avg_volume else 0

    # Heuristic sweep: recent bar trades beyond the prior 20-bar extreme and closes back inside it.
    prior = candles[-21:-1]
    prior_high, prior_low = max(c.high for c in prior), min(c.low for c in prior)
    sweep_high = last.high > prior_high and last.close < prior_high
    sweep_low = last.low < prior_low and last.close > prior_low
    bb_position = (last.close - lower) / (upper - lower) if upper > lower else 0.5

    previous = candles[-2]
    body = abs(last.close - last.open)
    candle_range = max(last.high - last.low, 1e-12)
    lower_wick = min(last.open, last.close) - last.low
    upper_wick = last.high - max(last.open, last.close)
    patterns: list[str] = []
    if previous.close < previous.open and last.close > last.open and last.open <= previous.close and last.close >= previous.open:
        patterns.append("bullish_engulfing")
    if previous.close > previous.open and last.close < last.open and last.open >= previous.close and last.close <= previous.open:
        patterns.append("bearish_engulfing")
    if body / candle_range <= 0.1:
        patterns.append("doji")
    if lower_wick >= 2 * max(body, 1e-12) and upper_wick <= body:
        patterns.append("hammer_like")
    if upper_wick >= 2 * max(body, 1e-12) and lower_wick <= body:
        patterns.append("shooting_star_like")

    long_points, short_points = 0, 0
    reasons: list[str] = []
    if ema_fast > ema_slow:
        long_points += 1; reasons.append("EMA12 is above EMA26 (short-term bullish momentum)")
    elif ema_fast < ema_slow:
        short_points += 1; reasons.append("EMA12 is below EMA26 (short-term bearish momentum)")
    if last.close > basis:
        long_points += 1; reasons.append("Close is above the 20-bar Bollinger middle band")
    else:
        short_points += 1; reasons.append("Close is below the 20-bar Bollinger middle band")
    if rsi_value >= 55:
        long_points += 1; reasons.append(f"RSI(14) is {rsi_value:.1f}, supporting upward momentum")
    elif rsi_value <= 45:
        short_points += 1; reasons.append(f"RSI(14) is {rsi_value:.1f}, supporting downward momentum")
    else:
        reasons.append(f"RSI(14) is {rsi_value:.1f}, within the neutral zone")
    if sweep_low:
        long_points += 1; reasons.append("Possible sell-side liquidity sweep: low broke the prior 20-bar low and closed back above it")
    if sweep_high:
        short_points += 1; reasons.append("Possible buy-side liquidity sweep: high broke the prior 20-bar high and closed back below it")
    if "bullish_engulfing" in patterns:
        long_points += 1; reasons.append("Bullish engulfing candle pattern detected")
    if "bearish_engulfing" in patterns:
        short_points += 1; reasons.append("Bearish engulfing candle pattern detected")
    if "hammer_like" in patterns:
        long_points += 1; reasons.append("Hammer-like candle detected; confirmation is still needed")
    if "shooting_star_like" in patterns:
        short_points += 1; reasons.append("Shooting-star-like candle detected; confirmation is still needed")
    if funding is not None:
        if funding > 0.0003:
            short_points += 1; reasons.append(f"Funding is elevated positive ({funding * 100:.4f}%): crowded-long risk")
        elif funding < -0.0003:
            long_points += 1; reasons.append(f"Funding is negative ({funding * 100:.4f}%): crowded-short risk")
        else:
            reasons.append(f"Funding is near neutral ({funding * 100:.4f}%)")

    gap = abs(long_points - short_points)
    if gap < 2 or max(long_points, short_points) < 3:
        signal = "WAIT"
        confidence = "low"
    elif long_points > short_points:
        signal = "LONG"
        confidence = "moderate" if gap == 2 else "higher"
    else:
        signal = "SHORT"
        confidence = "moderate" if gap == 2 else "higher"

    return {
        "symbol": symbol,
        "interval": interval,
        "as_of_utc": datetime.fromtimestamp(last.close_time / 1000, timezone.utc).isoformat(),
        "signal": signal,
        "action": {"LONG": "BUY / LONG", "SHORT": "SELL / SHORT", "WAIT": "WAIT · NO TRADE"}[signal],
        "signal_basis": f"Indicators use the latest fully closed {interval} candle.",
        "evidence_strength": confidence,
        "score": {"long": long_points, "short": short_points},
        "price": last.close,
        "indicators": {
            "rsi_14": round(rsi_value, 2), "ema_12": round(ema_fast, 2), "ema_26": round(ema_slow, 2),
            "bollinger_20": {"lower": round(lower, 2), "middle": round(basis, 2), "upper": round(upper, 2), "close_position_0_to_1": round(bb_position, 3)},
            "atr_14": round(atr, 2), "volume_vs_20_bar_average": round(volume_ratio, 2),
            "funding_rate": funding, "possible_liquidity_sweep": "sell_side" if sweep_low else "buy_side" if sweep_high else None,
            "candlestick_patterns": patterns,
        },
        "reasons": reasons,
        "data_coverage": {"candles": len(candles), "technical_analysis": "available", "perpetual_funding": "available" if funding is not None else "unavailable", "news": "not_connected", "on_chain": "not_connected", "stablecoin_supply": "not_connected", "open_interest": "not_connected"},
        "risk_note": "Research signal only. No win-rate claim; no order execution. This score is a transparent heuristic, not a validated probability of profit.",
    }


def backtest(candles: list[Candle], symbol: str, interval: str, cost_bps: float = 10.0, max_holding_bars: int = 12) -> dict[str, Any]:
    """Walk-forward, next-open simulation. No future candles enter a decision."""
    warmup = 50
    if len(candles) <= warmup + 1:
        raise ValueError("At least 52 closed candles are needed for a backtest")
    trades: list[dict[str, Any]] = []
    i = warmup
    while i < len(candles) - 1:
        history = candles[max(0, i - 199):i + 1]
        decision = analyze(history, None, symbol, interval)
        side = decision["signal"]
        atr = decision["indicators"]["atr_14"]
        if side not in {"LONG", "SHORT"} or not atr or atr <= 0:
            i += 1
            continue

        entry_bar = i + 1
        entry = candles[entry_bar].open
        direction = 1 if side == "LONG" else -1
        stop = entry - direction * atr
        target = entry + direction * 1.5 * atr
        last_bar = min(len(candles) - 1, entry_bar + max_holding_bars - 1)
        exit_price, exit_bar, exit_reason = candles[last_bar].close, last_bar, "time_exit"
        for j in range(entry_bar, last_bar + 1):
            bar = candles[j]
            stopped = bar.low <= stop if direction == 1 else bar.high >= stop
            targeted = bar.high >= target if direction == 1 else bar.low <= target
            # OHLC cannot order intrabar events; if both levels trade, count the stop first.
            if stopped:
                gap_price = bar.open if (bar.open < stop if direction == 1 else bar.open > stop) else stop
                exit_price, exit_bar, exit_reason = gap_price, j, "stop"
                break
            if targeted:
                gap_price = bar.open if (bar.open > target if direction == 1 else bar.open < target) else target
                exit_price, exit_bar, exit_reason = gap_price, j, "target"
                break
        gross_pct = direction * (exit_price - entry) / entry * 100
        net_pct = gross_pct - cost_bps / 100
        trades.append({
            "side": side,
            "entry_time_utc": datetime.fromtimestamp(candles[entry_bar].open_time / 1000, timezone.utc).isoformat(),
            "exit_time_utc": datetime.fromtimestamp(candles[exit_bar].close_time / 1000, timezone.utc).isoformat(),
            "entry_price": round(entry, 2),
            "exit_price": round(exit_price, 2),
            "exit_reason": exit_reason,
            "net_return_pct": round(net_pct, 4),
        })
        # Avoid overlapping trades: the next decision follows the simulated exit.
        i = exit_bar + 1

    returns = [trade["net_return_pct"] / 100 for trade in trades]
    wins = [value for value in returns if value > 0]
    losses = [value for value in returns if value < 0]
    equity, peak, max_drawdown = 1.0, 1.0, 0.0
    gross_profit, gross_loss = 0.0, 0.0
    for value in returns:
        trade_pnl = equity * value
        if trade_pnl > 0:
            gross_profit += trade_pnl
        else:
            gross_loss += abs(trade_pnl)
        equity += trade_pnl
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, (peak - equity) / peak if peak else 0)
    return {
        "symbol": symbol,
        "interval": interval,
        "provider": "Binance Spot REST API",
        "candles_tested": len(candles),
        "from_utc": datetime.fromtimestamp(candles[0].open_time / 1000, timezone.utc).isoformat(),
        "through_utc": datetime.fromtimestamp(candles[-1].close_time / 1000, timezone.utc).isoformat(),
        "trade_count": len(trades),
        "win_rate_pct": round(len(wins) / len(trades) * 100, 1) if trades else None,
        "net_return_pct": round((equity - 1) * 100, 2),
        "expectancy_pct_per_trade": round(sum(returns) / len(returns) * 100, 4) if returns else None,
        "profit_factor": round(gross_profit / gross_loss, 2) if gross_loss else None,
        "max_drawdown_pct": round(max_drawdown * 100, 2),
        "assumptions": {
            "execution": "Signal at a closed candle; enter at next candle open.",
            "exit": f"1 ATR stop, 1.5R target, or time exit after {max_holding_bars} candles.",
            "ambiguous_candle": "If stop and target are both touched in one OHLC candle, stop is counted first.",
            "round_trip_cost_bps": cost_bps,
            "position_sizing": "Equal notional per trade; compounded returns shown.",
            "excluded": "Funding, spread variation, market impact, news/fundamental gates, and partial fills.",
            "caveat": "Historical sample only; no guarantee of future performance. A small sample can be misleading.",
        },
        "trades": trades[-20:],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Explainable BTC/USDT market signal (research only)")
    parser.add_argument("--symbol", default="BTCUSDT", help="Binance symbol (default BTCUSDT)")
    parser.add_argument("--interval", default="1h", help="Binance candle interval (default 1h)")
    parser.add_argument("--candles", type=int, default=200, help="Number of candles to fetch, 50-1000")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    args = parser.parse_args()
    if not 50 <= args.candles <= 1000:
        parser.error("--candles must be between 50 and 1000")
    try:
        candles = fetch_candles(args.symbol.upper(), args.interval, args.candles)
        funding = fetch_funding(args.symbol.upper())
        result = analyze(candles, funding, args.symbol.upper(), args.interval)
    except (RuntimeError, ValueError, KeyError, IndexError) as exc:
        print(f"Analysis unavailable: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"{result['symbol']} {result['interval']} | {result['action']} ({result['evidence_strength']} evidence)")
        print(f"As of {result['as_of_utc']} | Price {result['price']:.2f} | Score L/S {result['score']['long']}/{result['score']['short']}")
        print("Reasons:")
        for reason in result["reasons"]:
            print(f"  - {reason}")
        print("Coverage:", json.dumps(result["data_coverage"]))
        print(result["risk_note"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

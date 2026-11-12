from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "interval": "1h",
    "starting_balance_usdt": 10000.0,
    "risk_per_trade_usdt": 10.0,
    "daily_loss_limit_usdt": 50.0,
    "max_exposure_pct": 50.0,
    "round_trip_cost_bps": 10.0,
}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class PaperTrader:
    """Persistent, single-position paper trader. Never transmits exchange orders."""

    def __init__(self, path: str | None = None) -> None:
        self.path = Path(path or os.getenv("PAPER_DB_PATH", Path(__file__).resolve().parent / "paper_trading.sqlite3"))
        self.lock = threading.RLock()

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=5)
        connection.execute("CREATE TABLE IF NOT EXISTS paper_state (id INTEGER PRIMARY KEY CHECK (id = 1), payload TEXT NOT NULL)")
        connection.commit()
        return connection

    def _load(self) -> dict[str, Any]:
        with self._connect() as connection:
            row = connection.execute("SELECT payload FROM paper_state WHERE id = 1").fetchone()
            if row:
                return json.loads(row[0])
            now = utc_now()
            state = {
                "settings": dict(DEFAULTS), "position": None, "trades": [],
                "realized_pnl_usdt": 0.0, "daily_realized_pnl_usdt": 0.0,
                "day_utc": now.date().isoformat(), "last_signal_id": None,
                "last_price": None, "last_price_at_utc": None,
                "last_analysis_at_utc": None, "last_error": None,
                "status_message": "Paper trading is off. Configure and enable it to start simulation.",
            }
            connection.execute("INSERT INTO paper_state (id, payload) VALUES (1, ?)", (json.dumps(state),))
            connection.commit()
            return state

    def _save(self, state: dict[str, Any]) -> None:
        with self._connect() as connection:
            connection.execute("INSERT INTO paper_state (id, payload) VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload", (json.dumps(state),))
            connection.commit()

    @staticmethod
    def _roll_day(state: dict[str, Any]) -> None:
        today = utc_now().date().isoformat()
        if state.get("day_utc") != today:
            state["day_utc"] = today
            state["daily_realized_pnl_usdt"] = 0.0

    def status(self) -> dict[str, Any]:
        with self.lock:
            state = self._load()
            self._roll_day(state)
            settings = state["settings"]
            realized = float(state.get("realized_pnl_usdt", 0.0))
            balance = float(settings["starting_balance_usdt"]) + realized
            position = state.get("position")
            unrealized = 0.0
            if position and state.get("last_price"):
                direction = 1 if position["side"] == "LONG" else -1
                unrealized = direction * (float(state["last_price"]) - position["entry_price"]) * position["quantity_btc"]
                unrealized -= position["entry_price"] * position["quantity_btc"] * settings["round_trip_cost_bps"] / 20000
            daily_pnl = float(state.get("daily_realized_pnl_usdt", 0.0)) + unrealized
            payload = {
                "mode": "PAPER ONLY", "enabled": settings["enabled"], "settings": settings,
                "balance_usdt": round(balance, 2), "realized_pnl_usdt": round(realized, 2),
                "daily_pnl_usdt": round(daily_pnl, 2), "daily_loss_limit_usdt": settings["daily_loss_limit_usdt"],
                "unrealized_pnl_usdt": round(unrealized, 2) if position else 0.0,
                "open_position": position, "recent_trades": state.get("trades", [])[-20:][::-1],
                "last_price": state.get("last_price"), "last_price_at_utc": state.get("last_price_at_utc"),
                "last_price_source": state.get("last_price_source"),
                "last_analysis_at_utc": state.get("last_analysis_at_utc"), "last_error": state.get("last_error"),
                "status_message": state.get("status_message"), "exchange_orders_enabled": False,
            }
            self._save(state)
            return payload

    def configure(self, settings: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            state = self._load()
            current = state["settings"]
            if (state.get("trades") or state.get("position")) and settings["starting_balance_usdt"] != current["starting_balance_usdt"]:
                raise ValueError("Starting balance cannot change after paper trading has begun.")
            current.update(settings)
            current["round_trip_cost_bps"] = 10.0
            self._roll_day(state)
            self._save(state)
            return self.status()

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        with self.lock:
            state = self._load()
            self._roll_day(state)
            if enabled and state["daily_realized_pnl_usdt"] <= -state["settings"]["daily_loss_limit_usdt"]:
                raise ValueError("Daily loss limit has been reached. Wait until the next UTC day to enable paper entries.")
            state["settings"]["enabled"] = enabled
            state["status_message"] = "Paper entry engine enabled. Existing positions continue to be managed." if enabled else "Paper entries paused. Any open paper position remains monitored for stop, target, and expiry."
            state["last_error"] = None
            self._save(state)
            return self.status()

    def update_price(self, price: float, observed_at: str, source: str | None = None) -> dict[str, Any]:
        with self.lock:
            state = self._load()
            state["last_price"] = price
            state["last_price_at_utc"] = observed_at
            state["last_price_source"] = source
            state["last_error"] = None
            position = state.get("position")
            if position:
                direction = 1 if position["side"] == "LONG" else -1
                reason = None
                if direction == 1 and price <= position["stop_price"] or direction == -1 and price >= position["stop_price"]:
                    reason = "stop"
                elif direction == 1 and price >= position["target_price"] or direction == -1 and price <= position["target_price"]:
                    reason = "target"
                elif utc_now() >= datetime.fromisoformat(position["expires_at_utc"]):
                    reason = "time_exit"
                if reason:
                    self._close_position(state, price, observed_at, reason)
            self._roll_day(state)
            daily_pnl = float(state.get("daily_realized_pnl_usdt", 0.0))
            if state.get("position"):
                p = state["position"]
                direction = 1 if p["side"] == "LONG" else -1
                daily_pnl += direction * (price - p["entry_price"]) * p["quantity_btc"]
            if state["settings"]["enabled"] and daily_pnl <= -state["settings"]["daily_loss_limit_usdt"]:
                if state.get("position"):
                    self._close_position(state, price, observed_at, "daily_loss_limit")
                state["settings"]["enabled"] = False
                state["status_message"] = "Daily loss cap reached. New paper entries automatically paused until re-enabled on a later UTC day."
            self._save(state)
            return self.status()

    def report_error(self, message: str) -> None:
        with self.lock:
            state = self._load()
            state["last_error"] = message[:250]
            state["status_message"] = "Market data unavailable; no new paper entry was made. Existing position monitoring may be delayed."
            self._save(state)

    def mark_telegram_signal_sent(self, signal_id: str) -> None:
        """Persist the last Telegram signal to avoid duplicate alerts after restarts."""
        with self.lock:
            state = self._load()
            state["last_telegram_signal_id"] = signal_id
            self._save(state)

    def telegram_signal_was_sent(self, signal_id: str) -> bool:
        with self.lock:
            return self._load().get("last_telegram_signal_id") == signal_id

    def evaluate(self, analysis: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            state = self._load()
            state["last_analysis_at_utc"] = analysis.get("analysis_generated_at_utc") or utc_now().isoformat()
            settings = state["settings"]
            signal_id = analysis.get("candle_as_of_utc")
            quality = analysis.get("data_quality", {}).get("price_cross_check", {}).get("status")
            flagged = analysis.get("data_quality", {}).get("headline_risk_flags_last_24h", 0)
            news_status = analysis.get("news", {}).get("status", "unavailable")
            age = analysis.get("candle_age_seconds")
            from main import interval_milliseconds
            max_age = interval_milliseconds(settings["interval"]) * 1.5 / 1000
            eligible_data = (
                analysis.get("signal") in {"LONG", "SHORT"}
                and quality == "consistent"
                and news_status in {"available", "partial"}
                and flagged == 0
                and isinstance(age, (int, float)) and age <= max_age
                and analysis.get("provenance", {}).get("live_ticker", {}).get("status") == "available"
            )
            if not settings["enabled"]:
                state["status_message"] = "Paper entries are paused. Existing paper positions remain monitored."
            elif state.get("position"):
                state["status_message"] = "Managing the open paper position; no overlapping position will be opened."
            elif signal_id == state.get("last_signal_id"):
                state["status_message"] = "Waiting for a new fully closed candle before considering another paper entry."
            elif not eligible_data:
                state["last_signal_id"] = signal_id
                state["status_message"] = f"No paper entry: signal is WAIT or a safety gate failed (price cross-check: {quality or 'unavailable'}, news feed: {news_status}, recent risk headlines: {flagged}, candle age: {age if age is not None else 'unavailable'}s)."
            else:
                state["last_signal_id"] = signal_id
                price = state.get("last_price") or analysis.get("price")
                atr = analysis.get("indicators", {}).get("atr_14")
                if not price or not atr or atr <= 0:
                    state["status_message"] = "No paper entry: current price or ATR is invalid."
                else:
                    equity = float(settings["starting_balance_usdt"]) + float(state.get("realized_pnl_usdt", 0.0))
                    stop_distance = float(atr)
                    desired_notional = float(settings["risk_per_trade_usdt"]) / stop_distance * float(price)
                    exposure_cap = equity * float(settings["max_exposure_pct"]) / 100
                    notional = min(desired_notional, exposure_cap)
                    quantity = notional / float(price)
                    if notional < 10:
                        state["status_message"] = "No paper entry: calculated notional is below the simulated minimum of 10 USDT."
                    else:
                        side = analysis["signal"]
                        direction = 1 if side == "LONG" else -1
                        entry = float(price)
                        stop = entry - direction * stop_distance
                        target = entry + direction * stop_distance * 1.5
                        plan = analysis.get("trade_plan", {})
                        expires = plan.get("valid_until_utc") or utc_now().isoformat()
                        state["position"] = {
                            "side": side, "symbol": "BTCUSDT", "entry_price": round(entry, 2),
                            "quantity_btc": round(quantity, 8), "notional_usdt": round(notional, 2),
                            "planned_risk_usdt": round(quantity * stop_distance, 2),
                            "stop_price": round(stop, 2), "target_price": round(target, 2),
                            "opened_at_utc": utc_now().isoformat(), "expires_at_utc": expires,
                            "signal_candle_utc": signal_id, "timeframe": settings["interval"],
                            "entry_cost_bps": settings["round_trip_cost_bps"],
                        }
                        state["status_message"] = "Paper position opened from a fresh signal. Stops, target, expiry, and loss cap are monitored."
            self._save(state)
            return self.status()

    def close_position(self, price: float, observed_at: str, reason: str = "manual_paper_flatten") -> dict[str, Any]:
        with self.lock:
            state = self._load()
            if state.get("position"):
                self._close_position(state, price, observed_at, reason)
            state["settings"]["enabled"] = False
            state["status_message"] = "Paper entry engine paused and any open paper position closed."
            self._save(state)
            return self.status()

    @staticmethod
    def _close_position(state: dict[str, Any], price: float, observed_at: str, reason: str) -> None:
        position = state.pop("position", None)
        if not position:
            return
        direction = 1 if position["side"] == "LONG" else -1
        gross = direction * (price - position["entry_price"]) * position["quantity_btc"]
        costs = (position["entry_price"] + price) * position["quantity_btc"] * position["entry_cost_bps"] / 20000
        net = gross - costs
        record = {
            "side": position["side"], "entry_price": position["entry_price"], "exit_price": round(price, 2),
            "quantity_btc": position["quantity_btc"], "notional_usdt": position["notional_usdt"],
            "planned_risk_usdt": position["planned_risk_usdt"], "gross_pnl_usdt": round(gross, 2),
            "costs_usdt": round(costs, 2), "net_pnl_usdt": round(net, 2), "exit_reason": reason,
            "opened_at_utc": position["opened_at_utc"], "closed_at_utc": observed_at,
            "signal_candle_utc": position["signal_candle_utc"], "timeframe": position["timeframe"],
        }
        state["trades"] = (state.get("trades", []) + [record])[-500:]
        state["realized_pnl_usdt"] = round(float(state.get("realized_pnl_usdt", 0.0)) + net, 2)
        if observed_at[:10] == state.get("day_utc"):
            state["daily_realized_pnl_usdt"] = round(float(state.get("daily_realized_pnl_usdt", 0.0)) + net, 2)


paper_trader = PaperTrader()

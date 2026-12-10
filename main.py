import json
import os
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from alpaca.data.historical.option import OptionHistoricalDataClient
from alpaca.data.historical.stock import StockHistoricalDataClient
from alpaca.data.requests import (
    OptionLatestQuoteRequest,
    OptionSnapshotRequest,
    StockBarsRequest,
    StockLatestTradeRequest,
)
from alpaca.data.timeframe import TimeFrame
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import AssetStatus, ContractType, OrderSide, QueryOrderStatus, TimeInForce
from alpaca.trading.requests import GetOptionContractsRequest, GetOrdersRequest, LimitOrderRequest


PAPER_MODE = True
UNDERLYING = "SPY"
BASE_QTY = 1
PRESS_QTY = 2
PRESS_CUSHION_USD = 75.0
SLICE_ARM_PCT = 0.06
BASE_LOCK_PCT = 0.02
DIP_LIMIT_PCT = 0.03
HARD_STOP_PCT = 0.10
DAILY_MAX_LOSS = 120.0
MAX_CONSEC_LOSSES = 3
LOSS_COOLDOWN_SEC = 60.0
STREAK_COOLDOWN_SEC = 600.0
WIN_COOLDOWN_SEC = 15.0
MAX_SPREAD = 0.04
VOL_SPIKE_MULT = 1.8
ENTRY_START_ET = (9, 45)
ENTRY_CUTOFF_ET = (15, 30)

SPX_FEED_FILE = Path("spx_feed.json")
STATE_FILE = Path("bot_state.json")
JOURNAL_FILE = Path("trade_journal.json")
TELEMETRY_FILE = Path("telemetry_latest.json")
ET = ZoneInfo("America/New_York")


@dataclass
class Tick:
    ts: float
    bid: float
    ask: float
    last: float

    @property
    def spread(self) -> float:
        return max(0.0, self.ask - self.bid)


@dataclass
class Lot:
    symbol: str
    side_label: str
    qty: int
    entry_price: float
    opened_ts: float
    opened_et: str
    peaked_price: float
    peaked_ts: float
    lowest_price: float
    lowest_ts: float
    ratchet_floor_pct: Optional[float] = None
    touched_vwap_in_trade: bool = False
    touched_ema9_in_trade: bool = False
    entry_telemetry: Optional[dict] = None


class AlpacaSniperBot:
    def __init__(self, api_key: str, secret_key: str, paper: bool = True):
        self.trading = TradingClient(api_key, secret_key, paper=paper)
        self.opt_data = OptionHistoricalDataClient(api_key, secret_key)
        self.stk_data = StockHistoricalDataClient(api_key, secret_key)

        self.active_side = ContractType.CALL
        self.symbol: Optional[str] = None
        self.tape: deque[Tick] = deque()
        self.lot: Optional[Lot] = None

        self.pending_buy_id: Optional[str] = None
        self.pending_buy_px: Optional[float] = None
        self.pending_buy_qty: int = BASE_QTY
        self.pending_buy_ts: float = 0.0
        self.pending_telemetry: Optional[dict] = None

        self.realized_pnl: float = 0.0
        self.peak_day_pnl: float = 0.0
        self.daily_losses: int = 0
        self.consec_losses: int = 0
        self.slices_won: int = 0
        self.last_exit_ts: float = 0.0
        self.last_loss_ts: float = 0.0
        self.last_contract_refresh: float = 0.0
        self.last_seen_px: Optional[float] = None
        self.last_move_ts: float = 0.0

        self._last_flush_pct: float = 0.0
        self._last_hook_pct: float = 0.0
        self._cached_bars_ts: float = 0.0
        self._cached_spy_bars: list[dict] = []
        self._iv_history: deque[tuple[float, float]] = deque(maxlen=60)

        self._sync_startup_state()

    @staticmethod
    def _tick_px(px: float) -> float:
        return max(0.01, round(px, 2))

    @staticmethod
    def _today_et_str() -> str:
        return datetime.now(ET).strftime("%Y-%m-%d")

    @staticmethod
    def _ema_series(values: list[float], period: int) -> list[float]:
        if not values:
            return []
        k = 2.0 / (period + 1.0)
        out = [values[0]]
        for x in values[1:]:
            out.append(x * k + out[-1] * (1.0 - k))
        return out

    @staticmethod
    def _wvf_series(closes: list[float], lows: list[float], lookback: int = 22) -> list[float]:
        out = []
        for i in range(len(closes)):
            start = max(0, i - lookback + 1)
            hi = max(closes[start:i + 1])
            lo = lows[i]
            out.append(min(100.0, ((hi - lo) / hi) * 18000.0) if hi > 0 else 0.0)
        return out

    @staticmethod
    def _atr_series(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> list[float]:
        if len(closes) < 2:
            return [0.0] * len(closes)
        trs = [highs[0] - lows[0]] + [
            max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
            for i in range(1, len(closes))
        ]
        out = []
        for i in range(len(trs)):
            start = max(0, i - period + 1)
            chunk = trs[start:i + 1]
            out.append(sum(chunk) / len(chunk))
        return out

    @staticmethod
    def _bars_since_touch(bars: list[dict], level_series: list[float]) -> Optional[int]:
        if not bars or not level_series:
            return None
        n = min(len(bars), len(level_series))
        for offset in range(n):
            idx = n - 1 - offset
            if bars[idx]["l"] <= level_series[idx] <= bars[idx]["h"]:
                return offset
        return None

    @staticmethod
    def _bars_since_level(bars: list[dict], target_level: float) -> Optional[int]:
        if not bars:
            return None
        for offset in range(len(bars)):
            idx = len(bars) - 1 - offset
            if bars[idx]["l"] <= target_level <= bars[idx]["h"]:
                return offset
        return None

    def _read_spx_context(self, spy_spot: float) -> dict:
        ratio = 10.0
        spx_spot = None
        atm_strike = None
        c_vol = 0
        p_vol = 0
        tot_vol = 0
        spxw_rvol = 0.0
        spxw_spike = False

        if SPX_FEED_FILE.exists():
            try:
                data = json.loads(SPX_FEED_FILE.read_text())
                if data.get("spx_spot"):
                    spx_spot = float(data["spx_spot"])
                if spx_spot and spy_spot > 0:
                    ratio = spx_spot / spy_spot
                atm_strike = data.get("atm_spxw_strike")
                c_vol = int(data.get("spxw_call_vol_1m", 0) or 0)
                p_vol = int(data.get("spxw_put_vol_1m", 0) or 0)
                tot_vol = int(data.get("spxw_total_vol_1m", 0) or 0)
                spxw_rvol = float(data.get("spxw_rvol", 0.0) or 0.0)
                spxw_spike = bool(data.get("spxw_spike_flag", False))
            except Exception:
                pass

        if spx_spot is None and spy_spot > 0:
            spx_spot = round(spy_spot * ratio, 2)
        spy_equiv_from_spx = round(spx_spot / ratio, 2) if (spx_spot and ratio > 0) else round(spy_spot, 2)
        atm_spy_equiv = round(float(atm_strike) / ratio, 2) if (atm_strike and ratio > 0) else None

        return {
            "spx_spot": spx_spot,
            "spx_spy_ratio": round(ratio, 4),
            "spx_to_spy_equiv": spy_equiv_from_spx,
            "atm_spxw_strike": atm_strike,
            "atm_spy_equiv_strike": atm_spy_equiv,
            "spxw_call_vol_1m": c_vol,
            "spxw_put_vol_1m": p_vol,
            "spxw_total_vol_1m": tot_vol,
            "spxw_rvol": spxw_rvol,
            "spxw_spike_flag": spxw_spike,
        }

    def _in_entry_window(self) -> bool:
        now_dt = datetime.now(ET)
        start_t = now_dt.replace(hour=ENTRY_START_ET[0], minute=ENTRY_START_ET[1], second=0, microsecond=0).time()
        cutoff_t = now_dt.replace(hour=ENTRY_CUTOFF_ET[0], minute=ENTRY_CUTOFF_ET[1], second=0, microsecond=0).time()
        return start_t <= now_dt.time() <= cutoff_t

    def _current_trade_qty(self, is_a_plus: bool) -> int:
        if self.realized_pnl >= PRESS_CUSHION_USD and self.consec_losses == 0 and is_a_plus:
            return PRESS_QTY
        return BASE_QTY

    def _save_state(self) -> None:
        self.peak_day_pnl = max(self.peak_day_pnl, self.realized_pnl)
        payload = {
            "date_et": self._today_et_str(),
            "realized_pnl": round(self.realized_pnl, 2),
            "peak_day_pnl": round(self.peak_day_pnl, 2),
            "daily_losses": self.daily_losses,
            "consec_losses": self.consec_losses,
            "slices_won": self.slices_won,
            "active_side": self.active_side.value,
        }
        try:
            STATE_FILE.write_text(json.dumps(payload, indent=2))
        except Exception:
            pass

    def _append_journal(self, record: dict) -> None:
        try:
            existing = json.loads(JOURNAL_FILE.read_text()) if JOURNAL_FILE.exists() else []
            existing.append(record)
            JOURNAL_FILE.write_text(json.dumps(existing[-1000:], indent=2))
        except Exception:
            pass
        print(f"[JOURNAL] {json.dumps(record)}")

    def _sync_startup_state(self) -> None:
        today_str = self._today_et_str()
        if STATE_FILE.exists():
            try:
                saved = json.loads(STATE_FILE.read_text())
                if saved.get("date_et") == today_str:
                    self.realized_pnl = float(saved.get("realized_pnl", 0.0))
                    self.peak_day_pnl = float(saved.get("peak_day_pnl", self.realized_pnl))
                    self.daily_losses = int(saved.get("daily_losses", 0))
                    self.consec_losses = int(saved.get("consec_losses", 0))
                    self.slices_won = int(saved.get("slices_won", 0))
                    side_val = str(saved.get("active_side", "call")).lower()
                    self.active_side = ContractType.PUT if side_val == "put" else ContractType.CALL
            except Exception:
                pass

        try:
            start_of_day_et = datetime.now(ET).replace(hour=0, minute=0, second=0, microsecond=0)
            orders = self.trading.get_orders(
                GetOrdersRequest(
                    status=QueryOrderStatus.CLOSED,
                    after=start_of_day_et.astimezone(timezone.utc),
                    limit=200,
                )
            ) or []

            buys_by_sym: dict[str, list[list[float]]] = {}
            computed_pnl = 0.0
            computed_losses = 0
            computed_wins = 0

            filled_orders = [
                o for o in orders
                if str(getattr(o, "status", "")).lower().startswith("filled")
                and getattr(o, "filled_avg_price", None) is not None
                and float(getattr(o, "filled_qty", 0) or 0) > 0
            ]
            filled_orders.sort(key=lambda o: str(getattr(o, "filled_at", "") or getattr(o, "created_at", "")))

            for o in filled_orders:
                sym = str(getattr(o, "symbol", ""))
                if len(sym) <= 6:
                    continue
                side = getattr(o, "side", None)
                qty = float(getattr(o, "filled_qty", 0))
                px = float(getattr(o, "filled_avg_price", 0))
                if side == OrderSide.BUY:
                    buys_by_sym.setdefault(sym, []).append([qty, px])
                elif side == OrderSide.SELL and buys_by_sym.get(sym):
                    rem_sell = qty
                    while rem_sell > 1e-9 and buys_by_sym[sym]:
                        lot_qty, lot_px = buys_by_sym[sym][0]
                        matched = min(rem_sell, lot_qty)
                        pnl = (px - lot_px) * matched * 100.0
                        computed_pnl += pnl
                        if pnl < -0.01:
                            computed_losses += 1
                        elif pnl > 0.01:
                            computed_wins += 1
                        lot_qty -= matched
                        rem_sell -= matched
                        if lot_qty <= 1e-9:
                            buys_by_sym[sym].pop(0)
                        else:
                            buys_by_sym[sym][0] = [lot_qty, lot_px]

            if filled_orders:
                self.realized_pnl = round(computed_pnl, 2)
                self.peak_day_pnl = max(self.peak_day_pnl, self.realized_pnl)
                self.daily_losses = max(self.daily_losses, computed_losses)
                self.slices_won = max(self.slices_won, computed_wins)
        except Exception as e:
            print(f"[SYNC-WARN] Order sync error: {e}")

        try:
            positions = self.trading.get_all_positions() or []
            for p in positions:
                sym = str(getattr(p, "symbol", ""))
                qty = abs(int(float(getattr(p, "qty", 0) or 0)))
                if len(sym) > 6 and qty > 0:
                    avg_entry = float(getattr(p, "avg_entry_price", 0) or 0)
                    cur_px = float(getattr(p, "current_price", avg_entry) or avg_entry)
                    now = time.monotonic()
                    self.symbol = sym
                    self.lot = Lot(
                        symbol=sym,
                        side_label="PUT" if "P" in sym[-9:] else "CALL",
                        qty=qty,
                        entry_price=avg_entry,
                        opened_ts=now,
                        opened_et=datetime.now(ET).strftime("%H:%M:%S"),
                        peaked_price=max(avg_entry, cur_px),
                        peaked_ts=now,
                        lowest_price=min(avg_entry, cur_px),
                        lowest_ts=now,
                    )
                    break
        except Exception as e:
            print(f"[SYNC-WARN] Position sync error: {e}")

        self._save_state()

    def _get_spot(self) -> float:
        req = StockLatestTradeRequest(symbol_or_symbols=UNDERLYING)
        res = self.stk_data.get_stock_latest_trade(req)
        return float(res[UNDERLYING].price)

    def _get_spy_1m_bars(self) -> list[dict]:
        now = time.monotonic()
        if self._cached_spy_bars and (now - self._cached_bars_ts) < 12.0:
            return self._cached_spy_bars
        try:
            start_et = datetime.now(ET).replace(hour=9, minute=30, second=0, microsecond=0)
            start_dt = max(datetime.now(timezone.utc) - timedelta(hours=6), start_et.astimezone(timezone.utc))
            req = StockBarsRequest(
                symbol_or_symbols=UNDERLYING,
                timeframe=TimeFrame.Minute,
                start=start_dt,
                limit=390,
            )
            bars = self.stk_data.get_stock_bars(req).data.get(UNDERLYING, [])
            parsed = [
                {
                    "t": b.timestamp.astimezone(ET).strftime("%H:%M"),
                    "o": float(b.open),
                    "h": float(b.high),
                    "l": float(b.low),
                    "c": float(b.close),
                    "v": float(b.volume),
                }
                for b in bars
            ]
            if parsed:
                self._cached_spy_bars = parsed
                self._cached_bars_ts = now
        except Exception:
            pass
        return self._cached_spy_bars

    def _collect_full_telemetry(self, tick: Tick) -> tuple[bool, dict]:
        bars = self._get_spy_1m_bars()
        spot = tick.last
        try:
            spot = self._get_spot()
        except Exception:
            if bars:
                spot = bars[-1]["c"]

        dte = 0
        strike = spot
        moneyness = "ATM"
        if self.symbol and len(self.symbol) >= 15:
            try:
                exp_dt = datetime.strptime(self.symbol[-15:-9], "%y%m%d").date()
                dte = max(0, (exp_dt - datetime.now(ET).date()).days)
                strike = float(int(self.symbol[-8:])) / 1000.0
                diff = (spot - strike) if self.active_side == ContractType.CALL else (strike - spot)
                moneyness = f"ITM_{diff:.1f}" if diff > 0.5 else (f"OTM_{abs(diff):.1f}" if diff < -0.5 else "ATM")
            except Exception:
                pass

        greeks = {"iv": None, "iv_change_5m": None, "delta": None, "gamma": None, "theta": None, "vega": None}
        if self.symbol:
            try:
                snap = self.opt_data.get_option_snapshot(OptionSnapshotRequest(symbol_or_symbols=self.symbol)).get(self.symbol)
                if snap:
                    if getattr(snap, "implied_volatility", None) is not None:
                        iv_pct = round(float(snap.implied_volatility) * 100.0, 2)
                        greeks["iv"] = iv_pct
                        now_m = time.monotonic()
                        self._iv_history.append((now_m, iv_pct))
                        older = [v for (ts, v) in self._iv_history if (now_m - ts) >= 180.0]
                        if older:
                            greeks["iv_change_5m"] = round(iv_pct - older[0], 2)
                    g = getattr(snap, "greeks", None)
                    if g:
                        greeks["delta"] = round(float(getattr(g, "delta", 0) or 0), 3)
                        greeks["gamma"] = round(float(getattr(g, "gamma", 0) or 0), 4)
                        greeks["theta"] = round(float(getattr(g, "theta", 0) or 0), 4)
                        greeks["vega"] = round(float(getattr(g, "vega", 0) or 0), 4)
            except Exception:
                pass

        spx_ctx = self._read_spx_context(spot)
        metrics = {
            "timestamp_et": datetime.now(ET).strftime("%H:%M:%S"),
            "minutes_since_open": max(0, (datetime.now(ET).hour * 60 + datetime.now(ET).minute) - (9 * 60 + 30)),
            "dte": dte,
            "strike": round(strike, 2),
            "moneyness": moneyness,
            "spy_spot": round(spot, 2),
            "option_bid": round(tick.bid, 2),
            "option_ask": round(tick.ask, 2),
            "option_mid": round(tick.last, 2),
            "option_spread": round(tick.spread, 3),
            "flush_pct": round(self._last_flush_pct * 100.0, 2),
            "hook_pct": round(self._last_hook_pct * 100.0, 2),
            **spx_ctx,
            **greeks,
        }

        is_a_plus = False
        if len(bars) >= 15:
            closes = [b["c"] for b in bars]
            highs = [b["h"] for b in bars]
            lows = [b["l"] for b in bars]
            vols = [max(1.0, b["v"]) for b in bars]

            e9_s = self._ema_series(closes, 9)
            e13_s = self._ema_series(closes, 13)
            e21_s = self._ema_series(closes, 21)
            e50_s = self._ema_series(closes, 50)

            vwap_s = []
            cum_pv = cum_v = 0.0
            for b in bars:
                tp = (b["h"] + b["l"] + b["c"]) / 3.0
                v = max(1.0, b["v"])
                cum_pv += tp * v
                cum_v += v
                vwap_s.append(cum_pv / cum_v)

            atr_s = self._atr_series(highs, lows, closes, 14)
            vf_s = self._wvf_series(closes, lows, 22)

            e9, e13, e21, e50, vwap = e9_s[-1], e13_s[-1], e21_s[-1], e50_s[-1], vwap_s[-1]
            atr_14 = atr_s[-1]
            prev_atr = atr_s[-2] if len(atr_s) >= 2 else atr_14
            atr_speed_pct = ((atr_14 - prev_atr) / prev_atr) * 100.0 if prev_atr > 0 else 0.0

            vf_now = vf_s[-1]
            vf_5m_max = max(vf_s[-5:])
            vf_roll = len(vf_s) >= 3 and (vf_s[-1] < vf_s[-2]) and (vf_s[-2] >= vf_s[-3] * 0.995)
            atr_roll = len(atr_s) >= 3 and (atr_s[-1] < atr_s[-2]) and (atr_s[-2] >= atr_s[-3] * 0.995)
            both_roll = bool(vf_roll and atr_roll)

            last_b = bars[-1]
            body = abs(last_b["c"] - last_b["o"])
            bar_range = max(0.005, last_b["h"] - last_b["l"])
            upper_wick = max(0.0, last_b["h"] - max(last_b["o"], last_b["c"]))
            lower_wick = max(0.0, min(last_b["o"], last_b["c"]) - last_b["l"])
            wick_body_ratio = (upper_wick + lower_wick) / max(0.005, body)

            rec_b = sum(max(0.005, abs(bars[i]["c"] - bars[i]["o"])) for i in range(len(bars) - 2, len(bars))) / 2.0
            pri_b = sum(max(0.005, abs(bars[i]["c"] - bars[i]["o"])) for i in range(max(0, len(bars) - 6), len(bars) - 2)) / 4.0
            candle_shrink = (rec_b / pri_b) if pri_b > 0 else 1.0

            avg_vol_15 = sum(vols[-16:-1]) / max(1, len(vols[-16:-1]))
            rvol = vols[-1] / max(1.0, avg_vol_15)
            vol_spike_flag = bool(rvol >= VOL_SPIKE_MULT or spx_ctx.get("spxw_spike_flag"))
            absorption_flag = bool(vol_spike_flag and (body / bar_range <= 0.35 or candle_shrink <= 0.55))

            spike_offsets = [len(bars) - 1 - idx for idx in range(len(bars)) if (vols[idx] / max(1.0, avg_vol_15)) >= VOL_SPIKE_MULT]
            bars_since_vol_spike = spike_offsets[-1] if spike_offsets else None

            day_hi = max(highs)
            day_lo = min(lows)
            day_range = max(0.01, day_hi - day_lo)
            pos_in_day_range_pct = ((spot - day_lo) / day_range) * 100.0

            ema_aligned = (e9 >= e13) if self.active_side == ContractType.CALL else (e9 <= e13)
            is_a_plus = bool((both_roll or vf_5m_max >= 75.0 or vol_spike_flag) and (ema_aligned or candle_shrink <= 0.55))

            metrics.update({
                "ema_9": round(e9, 2),
                "ema_13": round(e13, 2),
                "ema_21": round(e21, 2),
                "ema_50": round(e50, 2),
                "vwap": round(vwap, 2),
                "day_high": round(day_hi, 2),
                "day_low": round(day_lo, 2),
                "pos_in_day_range_pct": round(pos_in_day_range_pct, 1),
                "dist_ema9_usd": round(spot - e9, 3),
                "dist_ema9_pct": round(((spot - e9) / e9) * 100.0, 3),
                "dist_ema13_usd": round(spot - e13, 3),
                "dist_ema13_pct": round(((spot - e13) / e13) * 100.0, 3),
                "dist_ema21_usd": round(spot - e21, 3),
                "dist_ema21_pct": round(((spot - e21) / e21) * 100.0, 3),
                "dist_ema50_usd": round(spot - e50, 3),
                "dist_ema50_pct": round(((spot - e50) / e50) * 100.0, 3),
                "dist_vwap_usd": round(spot - vwap, 3),
                "dist_vwap_pct": round(((spot - vwap) / vwap) * 100.0, 3),
                "dist_day_hi_usd": round(day_hi - spot, 3),
                "dist_day_lo_usd": round(spot - day_lo, 3),
                "ema_spread_9_13": round(e9 - e13, 3),
                "ema_spread_13_21": round(e13 - e21, 3),
                "ema_ribbon_width_9_50": round(abs(e9 - e50), 3),
                "ema_stack_bull": bool(e9 > e13 > e21),
                "ema_stack_bear": bool(e9 < e13 < e21),
                "bars_since_touch_ema9": self._bars_since_touch(bars, e9_s),
                "bars_since_touch_ema13": self._bars_since_touch(bars, e13_s),
                "bars_since_touch_ema21": self._bars_since_touch(bars, e21_s),
                "bars_since_touch_ema50": self._bars_since_touch(bars, e50_s),
                "bars_since_touch_vwap": self._bars_since_touch(bars, vwap_s),
                "bars_since_touch_day_hi": self._bars_since_level(bars, day_hi),
                "bars_since_touch_day_lo": self._bars_since_level(bars, day_lo),
                "bars_since_vol_spike": bars_since_vol_spike,
                "atr_14": round(atr_14, 3),
                "atr_speed_pct": round(atr_speed_pct, 2),
                "vix_fix": round(vf_now, 1),
                "vix_fix_5m_max": round(vf_5m_max, 1),
                "vf_roll": vf_roll,
                "atr_roll": atr_roll,
                "vf_atr_rollover": both_roll,
                "candle_body_usd": round(body, 3),
                "upper_wick_usd": round(upper_wick, 3),
                "lower_wick_usd": round(lower_wick, 3),
                "wick_to_body_ratio": round(wick_body_ratio, 2),
                "candle_shrink_ratio": round(candle_shrink, 2),
                "rvol": round(rvol, 2),
                "vol_spike_flag": vol_spike_flag,
                "absorption_flag": absorption_flag,
                "is_a_plus_setup": is_a_plus,
            })

        try:
            TELEMETRY_FILE.write_text(json.dumps(metrics, indent=2))
        except Exception:
            pass
        return is_a_plus, metrics

    def _pick_best_contract(self, ctype: ContractType) -> Optional[str]:
        spot = self._get_spot()
        now_et = datetime.now(ET)
        today = now_et.date()
        min_exp = (today + timedelta(days=1)) if (now_et.hour, now_et.minute) >= (13, 30) else today
        max_exp = today + timedelta(days=2)

        req = GetOptionContractsRequest(
            underlying_symbols=[UNDERLYING],
            status=AssetStatus.ACTIVE,
            expiration_date_gte=min_exp,
            expiration_date_lte=max_exp,
            type=ctype,
            strike_price_gte=str(round(spot - 2, 2)),
            strike_price_lte=str(round(spot + 2, 2)),
            limit=20,
        )
        contracts = self.trading.get_option_contracts(req).option_contracts or []
        if not contracts:
            return None

        contracts.sort(key=lambda c: (c.expiration_date, abs(float(c.strike_price) - spot)))
        candidates = [c.symbol for c in contracts[:6]]
        quotes = self.opt_data.get_option_latest_quote(OptionLatestQuoteRequest(symbol_or_symbols=candidates))

        best_sym = None
        best_score = 999.0
        for sym in candidates:
            q = quotes.get(sym)
            if not q or not q.bid_price or not q.ask_price:
                continue
            bid, ask = float(q.bid_price), float(q.ask_price)
            mid = (bid + ask) / 2.0
            spread = ask - bid
            if 0.75 <= mid <= 2.60 and spread <= MAX_SPREAD:
                score = spread + abs(mid - 1.40) * 0.02
                if score < best_score:
                    best_score = score
                    best_sym = sym
        return best_sym

    def _get_option_tick(self, sym: str) -> Optional[Tick]:
        res = self.opt_data.get_option_latest_quote(OptionLatestQuoteRequest(symbol_or_symbols=sym))
        q = res.get(sym)
        if not q or not q.bid_price or not q.ask_price:
            return None
        bid, ask = float(q.bid_price), float(q.ask_price)
        return Tick(ts=time.monotonic(), bid=bid, ask=ask, last=(bid + ask) / 2.0)

    def _submit_limit(self, sym: str, side: OrderSide, qty: int, price: float) -> str:
        req = LimitOrderRequest(
            symbol=sym,
            qty=qty,
            side=side,
            time_in_force=TimeInForce.DAY,
            limit_price=self._tick_px(price),
        )
        return str(self.trading.submit_order(order_data=req).id)

    def _cancel_safe(self, order_id: str) -> None:
        try:
            self.trading.cancel_order_by_id(order_id)
        except Exception:
            pass

    def _detect_flush_stall(self, t: Tick, now: float) -> bool:
        while self.tape and (now - self.tape[0].ts) > 45.0:
            self.tape.popleft()
        if len(self.tape) < 8:
            return False

        recent = list(self.tape)
        hi = max(x.last for x in recent)
        lo = min(x.last for x in recent)
        if hi <= 0 or lo <= 0:
            return False

        flush_pct = (hi - lo) / hi
        if flush_pct < 0.065:
            return False

        last_lo_ts = max(x.ts for x in recent if x.last <= lo + 1e-9)
        age_of_low = now - last_lo_ts
        hook_pct = (t.last - lo) / lo

        if age_of_low >= 3.0 and (0.008 < hook_pct <= 0.045):
            self._last_flush_pct = flush_pct
            self._last_hook_pct = hook_pct
            return True
        return False

    def _ratchet_floor(self, peak_gain: float) -> Optional[float]:
        if peak_gain < SLICE_ARM_PCT:
            return None
        steps = int((peak_gain - SLICE_ARM_PCT) // 0.04)
        floor = BASE_LOCK_PCT + steps * 0.035
        return min(floor, peak_gain - 0.015)

    def _close_position(self, t: Tick, reason: str) -> None:
        if not self.lot:
            return
        lot = self.lot
        self.lot = None
        sell_px = self._tick_px(t.bid - 0.01)
        order_id = self._submit_limit(lot.symbol, OrderSide.SELL, lot.qty, sell_px)

        actual_exit_px = sell_px
        for _ in range(5):
            time.sleep(0.25)
            try:
                ord_obj = self.trading.get_order_by_id(order_id)
                if getattr(ord_obj, "filled_avg_price", None):
                    actual_exit_px = float(ord_obj.filled_avg_price)
                    break
            except Exception:
                pass

        _, exit_meta = self._collect_full_telemetry(t)
        entry_meta = lot.entry_telemetry or {}
        spy_in = entry_meta.get("spy_spot", 0.0)
        spy_out = exit_meta.get("spy_spot", spy_in)

        pnl = (actual_exit_px - lot.entry_price) * lot.qty * 100.0
        self.realized_pnl += pnl
        peak_pct = round(((lot.peaked_price - lot.entry_price) / lot.entry_price) * 100.0, 2)
        mae_pct = round(((lot.lowest_price - lot.entry_price) / lot.entry_price) * 100.0, 2)

        if pnl > 0:
            self.slices_won += 1
            self.consec_losses = 0
            self.active_side = ContractType.PUT if self.active_side == ContractType.CALL else ContractType.CALL
            self.symbol = None
            self.tape.clear()
        elif pnl < -0.01:
            self.daily_losses += 1
            self.consec_losses += 1
            self.last_loss_ts = t.ts
            self.active_side = ContractType.PUT if self.active_side == ContractType.CALL else ContractType.CALL
            self.symbol = None
            self.tape.clear()

        self.last_exit_ts = t.ts
        self._save_state()

        self._append_journal({
            "date_et": self._today_et_str(),
            "symbol": lot.symbol,
            "side": lot.side_label,
            "qty": lot.qty,
            "house_money_press": lot.qty > BASE_QTY,
            "opened_et": lot.opened_et,
            "closed_et": datetime.now(ET).strftime("%H:%M:%S"),
            "hold_sec": round(t.ts - lot.opened_ts, 1),
            "time_to_peak_sec": round(lot.peaked_ts - lot.opened_ts, 1),
            "time_to_low_sec": round(lot.lowest_ts - lot.opened_ts, 1),
            "entry_px": round(lot.entry_price, 2),
            "exit_px": round(actual_exit_px, 2),
            "mfe_peak_pct": peak_pct,
            "mae_drawdown_pct": mae_pct,
            "spy_move_during_hold_usd": round(spy_out - spy_in, 2) if spy_in else 0.0,
            "touched_vwap_in_trade": lot.touched_vwap_in_trade,
            "touched_ema9_in_trade": lot.touched_ema9_in_trade,
            "exit_dist_vwap_usd": exit_meta.get("dist_vwap_usd"),
            "exit_dist_ema9_usd": exit_meta.get("dist_ema9_usd"),
            "pnl": round(pnl, 2),
            "day_pnl_after": round(self.realized_pnl, 2),
            "outcome": "WIN" if pnl > 0 else "LOSS",
            "exit_reason": reason,
            "entry_telemetry": entry_meta,
        })
        print(
            f"[EXIT:{reason}] {lot.symbol} x{lot.qty} in={lot.entry_price:.2f} out={actual_exit_px:.2f} "
            f"pnl={pnl:+.2f} | day={self.realized_pnl:+.2f} W={self.slices_won} L={self.daily_losses}"
        )

    def run(self) -> None:
        print(
            f"Starting Automated Scalper | Paper={PAPER_MODE} | Base={BASE_QTY} Press={PRESS_QTY}@+${int(PRESS_CUSHION_USD)} | "
            f"Stop=-{int(HARD_STOP_PCT*100)}% Arm=+{int(SLICE_ARM_PCT*100)}%"
        )
        self._save_state()

        while True:
            t0 = time.monotonic()
            try:
                now = time.monotonic()

                if self.realized_pnl <= -abs(DAILY_MAX_LOSS):
                    self._save_state()
                    print(f"[PROTECT] Daily loss cap hit ({self.realized_pnl:+.2f}). Standing down 60s...")
                    time.sleep(60.0)
                    continue

                if not self.lot and not self.pending_buy_id:
                    if not self.symbol or (now - self.last_contract_refresh) > 90.0:
                        picked = self._pick_best_contract(self.active_side)
                        if picked and picked != self.symbol:
                            self.symbol = picked
                            self.tape.clear()
                            print(f"[WATCHING] {self.symbol} ({self.active_side.value})")
                        self.last_contract_refresh = now

                if not self.symbol:
                    time.sleep(2.0)
                    continue

                tick = self._get_option_tick(self.symbol)
                if not tick:
                    time.sleep(0.5)
                    continue

                now = tick.ts
                self.tape.append(tick)

                if self.last_seen_px is None or abs(tick.last - self.last_seen_px) >= 0.005:
                    self.last_seen_px = tick.last
                    self.last_move_ts = now
                frozen_sec = now - self.last_move_ts

                if self.pending_buy_id and self.pending_buy_px is not None:
                    order = self.trading.get_order_by_id(self.pending_buy_id)
                    status = str(getattr(order, "status", "")).lower()
                    if "filled" in status:
                        fill_px = float(getattr(order, "filled_avg_price", None) or self.pending_buy_px)
                        meta = self.pending_telemetry or {}
                        meta["actual_fill_px"] = round(fill_px, 2)
                        meta["fill_slippage_vs_bid"] = round(fill_px - meta.get("option_bid", fill_px), 3)
                        meta["fill_wait_sec"] = round(now - self.pending_buy_ts, 2)

                        self.lot = Lot(
                            symbol=self.symbol,
                            side_label=self.active_side.value.upper(),
                            qty=self.pending_buy_qty,
                            entry_price=fill_px,
                            opened_ts=now,
                            opened_et=datetime.now(ET).strftime("%H:%M:%S"),
                            peaked_price=fill_px,
                            peaked_ts=now,
                            lowest_price=fill_px,
                            lowest_ts=now,
                            entry_telemetry=meta,
                        )
                        print(f"[FILLED] {self.symbol} x{self.lot.qty} @ {fill_px:.2f}")
                        self.pending_buy_id = None
                        self.pending_buy_px = None
                        self.pending_telemetry = None
                        self._save_state()
                    elif (now - self.pending_buy_ts) > 15.0:
                        self._cancel_safe(self.pending_buy_id)
                        self.pending_buy_id = None
                        self.pending_buy_px = None
                        self.pending_telemetry = None

                elif self.lot:
                    if tick.last > self.lot.peaked_price:
                        self.lot.peaked_price = tick.last
                        self.lot.peaked_ts = now
                    if tick.bid < self.lot.lowest_price:
                        self.lot.lowest_price = tick.bid
                        self.lot.lowest_ts = now

                    if self._cached_spy_bars and self.lot.entry_telemetry:
                        last_bar = self._cached_spy_bars[-1]
                        vw_val = self.lot.entry_telemetry.get("vwap", 0.0)
                        e9_val = self.lot.entry_telemetry.get("ema_9", 0.0)
                        if vw_val and last_bar["l"] <= vw_val <= last_bar["h"]:
                            self.lot.touched_vwap_in_trade = True
                        if e9_val and last_bar["l"] <= e9_val <= last_bar["h"]:
                            self.lot.touched_ema9_in_trade = True

                    gain = (tick.bid - self.lot.entry_price) / self.lot.entry_price
                    peak_gain = (self.lot.peaked_price - self.lot.entry_price) / self.lot.entry_price
                    loss = (self.lot.entry_price - tick.bid) / self.lot.entry_price

                    floor = self._ratchet_floor(peak_gain)
                    if floor is not None:
                        self.lot.ratchet_floor_pct = max(self.lot.ratchet_floor_pct or floor, floor)

                    if self.lot.ratchet_floor_pct is not None and gain <= self.lot.ratchet_floor_pct:
                        self._close_position(tick, f"ratchet_{self.lot.ratchet_floor_pct:.0%}")
                    elif loss >= HARD_STOP_PCT:
                        self._close_position(tick, "hard_stop")
                    elif (self.lot.peaked_price > self.lot.entry_price and frozen_sec >= 2.0) or (now - self.lot.opened_ts) >= 65.0:
                        self._close_position(tick, "stall_or_timeout")

                else:
                    req_cd = STREAK_COOLDOWN_SEC if self.consec_losses >= MAX_CONSEC_LOSSES else LOSS_COOLDOWN_SEC
                    in_loss_cd = self.last_loss_ts > 0 and (now - self.last_loss_ts) < req_cd
                    in_win_cd = (now - self.last_exit_ts) < WIN_COOLDOWN_SEC

                    if (
                        self._in_entry_window()
                        and not in_loss_cd
                        and not in_win_cd
                        and tick.spread <= MAX_SPREAD
                        and self._detect_flush_stall(tick, now)
                    ):
                        is_a_plus, meta = self._collect_full_telemetry(tick)
                        qty = self._current_trade_qty(is_a_plus)
                        buy_px = self._tick_px(tick.bid * (1.0 - DIP_LIMIT_PCT))
                        meta["planned_qty"] = qty
                        meta["planned_limit_px"] = buy_px

                        self.pending_buy_px = buy_px
                        self.pending_buy_qty = qty
                        self.pending_buy_ts = now
                        self.pending_telemetry = meta
                        self.pending_buy_id = self._submit_limit(self.symbol, OrderSide.BUY, qty, buy_px)
                        print(
                            f"[STAGED] {self.symbol} x{qty} @ {buy_px:.2f} | "
                            f"SPX={meta.get('spx_spot')} (SPY_eq={meta.get('spx_to_spy_equiv')}) "
                            f"SPXW_1m={meta.get('spxw_total_vol_1m')} ({meta.get('spxw_rvol')}x) "
                            f"A+={is_a_plus} dayPnL={self.realized_pnl:+.2f}"
                        )

            except Exception as e:
                print(f"[WARN] {e}")
                time.sleep(1.0)

            time.sleep(max(0.05, 0.45 - (time.monotonic() - t0)))


if __name__ == "__main__":
    bot = AlpacaSniperBot(
        api_key=os.environ["APCA_API_KEY_ID"],
        secret_key=os.environ["APCA_API_SECRET_KEY"],
        paper=PAPER_MODE,
    )
    bot.run()

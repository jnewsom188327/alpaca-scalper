import json
import math
import os
import time
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from alpaca.data.historical.option import OptionHistoricalDataClient
from alpaca.data.historical.stock import StockHistoricalDataClient
from alpaca.data.requests import (
    OptionBarsRequest,
    OptionLatestQuoteRequest,
    OptionSnapshotRequest,
    StockBarsRequest,
    StockLatestTradeRequest,
)
from alpaca.data.timeframe import TimeFrame
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import AssetStatus, ContractType, OrderSide, QueryOrderStatus, TimeInForce
from alpaca.trading.requests import GetOptionContractsRequest, GetOrdersRequest, LimitOrderRequest


# ==========================================
# EASY SETTINGS (Adjust anytime)
# ==========================================
PAPER_MODE = True            # Keep True while collecting paper reps
UNDERLYING = "SPY"           # SPY on Alpaca
QTY = 1                      # 1 contract per rep
SLICE_ARM_PCT = 0.08         # Arm green ratchet at +8%
BASE_LOCK_PCT = 0.03         # Lock +3% green floor once armed
DIP_LIMIT_PCT = 0.05         # Resting limit 5% below current bid
HARD_STOP_PCT = 0.16         # Max loss per trade (-16%)
DAILY_MAX_LOSS = 5000.0      # High paper ceiling so it keeps firing all session
MAX_DAILY_LOSSES = 999       # Unlimited reps while paper testing
LOSS_COOLDOWN_SEC = 20.0     # 20s breather after a loss so it catches the next setup
WIN_COOLDOWN_SEC = 15.0      # 15s pause after a winning trade
MAX_SPREAD = 0.03            # Skip if bid-ask spread > $0.03
ENTRY_START_ET = (9, 45)     # Start looking for entries at 09:45 ET
ENTRY_CUTOFF_ET = (15, 30)   # No new entries after 15:30 ET

# Optional external feeds via Railway env vars
HOURLY_GEX_JSON = os.environ.get("HOURLY_GEX_JSON", "")
EXPECTED_MOVE_PCT = float(os.environ.get("EXPECTED_MOVE_PCT", "0.0") or 0.0)
CALL_WALL_STRIKE = float(os.environ.get("CALL_WALL_STRIKE", "0.0") or 0.0)
PUT_WALL_STRIKE = float(os.environ.get("PUT_WALL_STRIKE", "0.0") or 0.0)
GAMMA_FLIP_LEVEL = float(os.environ.get("GAMMA_FLIP_LEVEL", "0.0") or 0.0)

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
class ConfluenceSnapshot:
    timestamp_et: str
    spy_spot: float
    option_symbol: str
    option_bid: float
    option_ask: float
    option_mid: float
    option_spread: float
    option_flush_pct: float
    option_hook_pct: float
    option_volume_1m: int
    option_volume_day: int
    zero_dte_nearby_vol: int
    zero_dte_call_vol: int
    zero_dte_put_vol: int
    zero_dte_cp_vol_ratio: Optional[float]
    option_iv: Optional[float]
    option_delta: Optional[float]
    option_gamma: Optional[float]
    option_theta: Optional[float]
    option_vega: Optional[float]
    ema_9: float
    ema_13: float
    ema_9_13_diff: float
    vwap: float
    vwap_dist_pct: float
    retrace_pct: float
    atr_14: float
    atr_speed_pct: float
    atr_rolling_over: bool
    candle_body: float
    candle_upper_wick: float
    candle_lower_wick: float
    wick_to_body_ratio: float
    candle_shrink_ratio: float
    market_regime_guess: str
    vix_fix_regular: float
    vix_fix_rolling_over: bool
    vix_fix_atr_rollover_together: bool
    vix_spot: Optional[float]
    fear_greed_proxy: float
    both_sides_driving: bool
    expected_move_pct: float
    hourly_gex: Optional[float]
    gex_regime: str
    call_wall: Optional[float]
    put_wall: Optional[float]
    gamma_flip: Optional[float]


@dataclass
class Lot:
    symbol: str
    side_label: str
    qty: int
    entry_price: float
    opened_ts: float
    opened_et: str
    peaked_price: float
    lowest_price: float
    ratchet_floor_pct: Optional[float] = None
    entry_confluence: Optional[dict] = None


class AlpacaHandsOffScalper:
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
        self.pending_buy_ts: float = 0.0
        self.pending_confluence: Optional[dict] = None

        self.realized_pnl: float = 0.0
        self.daily_losses: int = 0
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
        self._cached_vix_ts: float = 0.0
        self._cached_vix: Optional[float] = None
        self._cached_0dte_ts: float = 0.0
        self._cached_0dte_vol: dict = {"total": 0, "calls": 0, "puts": 0, "cp_ratio": None, "opt_1m": 0, "opt_day": 0}
        self._gex_by_hour: dict[str, float] = self._parse_hourly_gex(HOURLY_GEX_JSON)

        self._sync_startup_state()

    @staticmethod
    def _parse_hourly_gex(raw: str) -> dict[str, float]:
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return {str(k): float(v) for k, v in parsed.items()}
        except Exception:
            pass
        return {}

    @staticmethod
    def _tick_px(px: float) -> float:
        return max(0.01, round(px, 2))

    @staticmethod
    def _today_et_str() -> str:
        return datetime.now(ET).strftime("%Y-%m-%d")

    @staticmethod
    def _ema(values: list[float], period: int) -> float:
        if not values:
            return 0.0
        k = 2.0 / (period + 1.0)
        val = values[0]
        for x in values[1:]:
            val = x * k + val * (1.0 - k)
        return val

    @staticmethod
    def _wvf_series(closes: list[float], lows: list[float], lookback: int = 22) -> list[float]:
        out = []
        for i in range(len(closes)):
            start = max(0, i - lookback + 1)
            hi = max(closes[start:i + 1])
            lo = lows[i]
            val = min(100.0, ((hi - lo) / hi) * 18000.0) if hi > 0 else 0.0
            out.append(val)
        return out

    @staticmethod
    def _atr_series(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> list[float]:
        if len(closes) < 2:
            return []
        trs = []
        for i in range(1, len(closes)):
            trs.append(max(
                highs[i] - lows[i],
                abs(highs[i] - closes[i - 1]),
                abs(lows[i] - closes[i - 1]),
            ))
        out = []
        for i in range(len(trs)):
            start = max(0, i - period + 1)
            chunk = trs[start:i + 1]
            out.append(sum(chunk) / len(chunk))
        return out

    def _in_entry_window(self) -> bool:
        now_dt = datetime.now(ET)
        now_t = now_dt.time()
        start_t = now_dt.replace(hour=ENTRY_START_ET[0], minute=ENTRY_START_ET[1], second=0, microsecond=0).time()
        cutoff_t = now_dt.replace(hour=ENTRY_CUTOFF_ET[0], minute=ENTRY_CUTOFF_ET[1], second=0, microsecond=0).time()
        return start_t <= now_t <= cutoff_t

    def _save_state(self) -> None:
        payload = {
            "date_et": self._today_et_str(),
            "realized_pnl": round(self.realized_pnl, 2),
            "daily_losses": self.daily_losses,
            "slices_won": self.slices_won,
            "active_side": self.active_side.value,
        }
        try:
            STATE_FILE.write_text(json.dumps(payload, indent=2))
        except Exception:
            pass

    def _write_telemetry(self, snap: dict) -> None:
        try:
            TELEMETRY_FILE.write_text(json.dumps(snap, indent=2))
        except Exception:
            pass

    def _append_journal(self, record: dict) -> None:
        try:
            existing = []
            if JOURNAL_FILE.exists():
                existing = json.loads(JOURNAL_FILE.read_text())
            existing.append(record)
            JOURNAL_FILE.write_text(json.dumps(existing[-500:], indent=2))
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
                    self.daily_losses = int(saved.get("daily_losses", 0))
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
                        lowest_price=min(avg_entry, cur_px),
                    )
                    print(f"[ADOPTED] Open position on startup: {sym} qty={qty} entry={avg_entry:.2f}")
                    break
        except Exception as e:
            print(f"[SYNC-WARN] Position sync error: {e}")

        self._save_state()
        print(
            f"[STARTUP-SYNC] Date={today_str} | DayPnL={self.realized_pnl:+.2f} | "
            f"Losses={self.daily_losses} | Wins={self.slices_won}"
        )

    def _get_spot(self) -> float:
        req = StockLatestTradeRequest(symbol_or_symbols=UNDERLYING)
        res = self.stk_data.get_stock_latest_trade(req)
        return float(res[UNDERLYING].price)

    def _get_option_greeks(self, sym: str) -> dict:
        out = {"iv": None, "delta": None, "gamma": None, "theta": None, "vega": None, "day_vol": 0}
        try:
            snap = self.opt_data.get_option_snapshot(OptionSnapshotRequest(symbol_or_symbols=sym)).get(sym)
            if snap:
                if getattr(snap, "implied_volatility", None) is not None:
                    out["iv"] = round(float(snap.implied_volatility) * 100.0, 2)
                g = getattr(snap, "greeks", None)
                if g:
                    if getattr(g, "delta", None) is not None:
                        out["delta"] = round(float(g.delta), 3)
                    if getattr(g, "gamma", None) is not None:
                        out["gamma"] = round(float(g.gamma), 4)
                    if getattr(g, "theta", None) is not None:
                        out["theta"] = round(float(g.theta), 4)
                    if getattr(g, "vega", None) is not None:
                        out["vega"] = round(float(g.vega), 4)
                db = getattr(snap, "daily_bar", None)
                if db and getattr(db, "volume", None) is not None:
                    out["day_vol"] = int(float(db.volume))
        except Exception:
            pass
        return out

    def _get_0dte_volume_stats(self, spot: float, active_sym: Optional[str]) -> dict:
        now = time.monotonic()
        if (now - self._cached_0dte_ts) < 25.0:
            return self._cached_0dte_vol
        stats = {"total": 0, "calls": 0, "puts": 0, "cp_ratio": None, "opt_1m": 0, "opt_day": 0}
        try:
            today = datetime.now(ET).date()
            req = GetOptionContractsRequest(
                underlying_symbols=[UNDERLYING],
                status=AssetStatus.ACTIVE,
                expiration_date_gte=today,
                expiration_date_lte=today,
                strike_price_gte=str(round(spot - 4, 2)),
                strike_price_lte=str(round(spot + 4, 2)),
                limit=40,
            )
            contracts = self.trading.get_option_contracts(req).option_contracts or []
            syms = [c.symbol for c in contracts[:24]]
            if active_sym and active_sym not in syms:
                syms.append(active_sym)
            if syms:
                snaps = self.opt_data.get_option_snapshot(OptionSnapshotRequest(symbol_or_symbols=syms)) or {}
                c_vol = 0
                p_vol = 0
                for s_name, s_obj in snaps.items():
                    db = getattr(s_obj, "daily_bar", None)
                    mb = getattr(s_obj, "minute_bar", None)
                    v_day = int(float(getattr(db, "volume", 0) or 0))
                    v_1m = int(float(getattr(mb, "volume", 0) or 0))
                    if "P" in s_name[-9:]:
                        p_vol += v_day
                    else:
                        c_vol += v_day
                    if active_sym and s_name == active_sym:
                        stats["opt_1m"] = v_1m
                        stats["opt_day"] = v_day
                tot = c_vol + p_vol
                stats["total"] = tot
                stats["calls"] = c_vol
                stats["puts"] = p_vol
                stats["cp_ratio"] = round(c_vol / p_vol, 2) if p_vol > 0 else None
            self._cached_0dte_vol = stats
            self._cached_0dte_ts = now
        except Exception:
            pass
        return self._cached_0dte_vol

    def _get_vix_optional(self) -> Optional[float]:
        now = time.monotonic()
        if (now - self._cached_vix_ts) < 30.0 and self._cached_vix is not None:
            return self._cached_vix
        for sym in ("VIXY", "VIX"):
            try:
                req = StockLatestTradeRequest(symbol_or_symbols=sym)
                res = self.stk_data.get_stock_latest_trade(req)
                if sym in res and res[sym].price:
                    self._cached_vix = round(float(res[sym].price), 2)
                    self._cached_vix_ts = now
                    return self._cached_vix
            except Exception:
                continue
        return self._cached_vix

    def _get_spy_1m_bars(self) -> list[dict]:
        now = time.monotonic()
        if self._cached_spy_bars and (now - self._cached_bars_ts) < 10.0:
            return self._cached_spy_bars
        try:
            start_et = datetime.now(ET).replace(hour=9, minute=30, second=0, microsecond=0)
            start_dt = max(datetime.now(timezone.utc) - timedelta(hours=4), start_et.astimezone(timezone.utc))
            req = StockBarsRequest(
                symbol_or_symbols=UNDERLYING,
                timeframe=TimeFrame.Minute,
                start=start_dt,
                limit=390,
            )
            bars = self.stk_data.get_stock_bars(req).data.get(UNDERLYING, [])
            parsed = [
                {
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

    def _capture_confluence(self, tick: Tick) -> dict:
        now_et = datetime.now(ET)
        hour_key = now_et.strftime("%H:00")
        gex_val = self._gex_by_hour.get(hour_key)
        if gex_val is None:
            gex_regime = "UNSET"
        elif gex_val > 0:
            gex_regime = "POSITIVE_PIN"
        elif gex_val < 0:
            gex_regime = "NEGATIVE_ACCEL"
        else:
            gex_regime = "NEUTRAL"

        spot = tick.last
        try:
            spot = self._get_spot()
        except Exception:
            pass

        greeks = self._get_option_greeks(self.symbol) if self.symbol else {}
        vol_0dte = self._get_0dte_volume_stats(spot, self.symbol)

        bars = self._get_spy_1m_bars()
        ema_9 = ema_13 = vwap = vwap_dist_pct = retrace_pct = atr_14 = atr_speed_pct = candle_shrink = 0.0
        c_body = c_uwick = c_lwick = wick_body_ratio = 0.0
        vix_fix_reg = 0.0
        vix_fix_rolling_over = False
        atr_rolling_over = False
        both_driving = False
        regime_guess = "SCANNING"

        if len(bars) >= 16:
            closes = [b["c"] for b in bars]
            highs = [b["h"] for b in bars]
            lows = [b["l"] for b in bars]
            vols = [max(1.0, b["v"]) for b in bars]

            ema_9 = self._ema(closes[-25:], 9)
            ema_13 = self._ema(closes[-25:], 13)

            cum_pv = sum(((bars[i]["h"] + bars[i]["l"] + bars[i]["c"]) / 3.0) * vols[i] for i in range(len(bars)))
            cum_v = sum(vols)
            vwap = cum_pv / cum_v if cum_v > 0 else spot
            vwap_dist_pct = ((spot - vwap) / vwap) * 100.0 if vwap > 0 else 0.0

            sw_hi = max(highs[-12:])
            sw_lo = min(lows[-12:])
            sw_rng = max(0.01, sw_hi - sw_lo)
            retrace_pct = ((spot - sw_lo) / sw_rng) * 100.0

            last_b = bars[-1]
            c_body = abs(last_b["c"] - last_b["o"])
            c_uwick = max(0.0, last_b["h"] - max(last_b["o"], last_b["c"]))
            c_lwick = max(0.0, min(last_b["o"], last_b["c"]) - last_b["l"])
            wick_body_ratio = (c_uwick + c_lwick) / max(0.005, c_body)

            atr_series = self._atr_series(highs, lows, closes, 14)
            atr_14 = atr_series[-1] if atr_series else 0.0
            prev_atr = atr_series[-2] if len(atr_series) >= 2 else atr_14
            if prev_atr > 0:
                atr_speed_pct = ((atr_14 - prev_atr) / prev_atr) * 100.0
            if len(atr_series) >= 3:
                atr_rolling_over = (atr_series[-1] < atr_series[-2]) and (atr_series[-2] >= atr_series[-3] * 0.995)

            recent_ranges = [max(0.005, abs(bars[i]["c"] - bars[i]["o"])) for i in range(len(bars) - 2, len(bars))]
            prior_ranges = [max(0.005, abs(bars[i]["c"] - bars[i]["o"])) for i in range(max(0, len(bars) - 6), len(bars) - 2)]
            avg_rec = sum(recent_ranges) / len(recent_ranges)
            avg_pri = sum(prior_ranges) / len(prior_ranges) if prior_ranges else avg_rec
            candle_shrink = (avg_rec / avg_pri) if avg_pri > 0 else 1.0

            vf_series = self._wvf_series(closes, lows, 22)
            vix_fix_reg = vf_series[-1] if vf_series else 0.0
            if len(vf_series) >= 3:
                vix_fix_rolling_over = (vf_series[-1] < vf_series[-2]) and (vf_series[-2] >= vf_series[-3] * 0.995)

            both_driving = (closes[-1] > closes[-2]) and (ema_9 >= ema_13)

            if vix_fix_rolling_over and atr_rolling_over:
                regime_guess = "VF_ATR_ROLLOVER"
            elif candle_shrink < 0.65 and abs(atr_speed_pct) < 8.0:
                regime_guess = "PAUSE_OR_COMPRESSION"
            elif abs(atr_speed_pct) >= 12.0 and abs(closes[-1] - closes[-3]) / max(0.01, closes[-3]) >= 0.0012:
                regime_guess = "EXPANSION_CONTINUATION"
            elif vix_fix_reg >= 80.0 and closes[-1] > closes[-2]:
                regime_guess = "TURNAROUND_REVERSAL"
            else:
                regime_guess = "CHOP_ROTATION"

        snap = ConfluenceSnapshot(
            timestamp_et=now_et.strftime("%H:%M:%S"),
            spy_spot=round(spot, 2),
            option_symbol=self.symbol or "",
            option_bid=round(tick.bid, 2),
            option_ask=round(tick.ask, 2),
            option_mid=round(tick.last, 2),
            option_spread=round(tick.spread, 3),
            option_flush_pct=round(self._last_flush_pct * 100.0, 2),
            option_hook_pct=round(self._last_hook_pct * 100.0, 2),
            option_volume_1m=vol_0dte["opt_1m"],
            option_volume_day=vol_0dte["opt_day"] or int(greeks.get("day_vol") or 0),
            zero_dte_nearby_vol=vol_0dte["total"],
            zero_dte_call_vol=vol_0dte["calls"],
            zero_dte_put_vol=vol_0dte["puts"],
            zero_dte_cp_vol_ratio=vol_0dte["cp_ratio"],
            option_iv=greeks.get("iv"),
            option_delta=greeks.get("delta"),
            option_gamma=greeks.get("gamma"),
            option_theta=greeks.get("theta"),
            option_vega=greeks.get("vega"),
            ema_9=round(ema_9, 2),
            ema_13=round(ema_13, 2),
            ema_9_13_diff=round(ema_9 - ema_13, 3),
            vwap=round(vwap, 2),
            vwap_dist_pct=round(vwap_dist_pct, 3),
            retrace_pct=round(retrace_pct, 1),
            atr_14=round(atr_14, 3),
            atr_speed_pct=round(atr_speed_pct, 2),
            atr_rolling_over=atr_rolling_over,
            candle_body=round(c_body, 3),
            candle_upper_wick=round(c_uwick, 3),
            candle_lower_wick=round(c_lwick, 3),
            wick_to_body_ratio=round(wick_body_ratio, 2),
            candle_shrink_ratio=round(candle_shrink, 2),
            market_regime_guess=regime_guess,
            vix_fix_regular=round(vix_fix_reg, 1),
            vix_fix_rolling_over=vix_fix_rolling_over,
            vix_fix_atr_rollover_together=bool(vix_fix_rolling_over and atr_rolling_over),
            vix_spot=self._get_vix_optional(),
            fear_greed_proxy=round(min(100.0, max(0.0, 50.0 + vwap_dist_pct * 35.0)), 1),
            both_sides_driving=both_driving,
            expected_move_pct=EXPECTED_MOVE_PCT,
            hourly_gex=gex_val,
            gex_regime=gex_regime,
            call_wall=CALL_WALL_STRIKE or None,
            put_wall=PUT_WALL_STRIKE or None,
            gamma_flip=GAMMA_FLIP_LEVEL or None,
        )
        data = asdict(snap)
        self._write_telemetry(data)
        return data

    def _pick_best_contract(self, ctype: ContractType) -> Optional[str]:
        spot = self._get_spot()
        today = datetime.now(ET).date()
        max_exp = today + timedelta(days=1)

        req = GetOptionContractsRequest(
            underlying_symbols=[UNDERLYING],
            status=AssetStatus.ACTIVE,
            expiration_date_gte=today,
            expiration_date_lte=max_exp,
            type=ctype,
            strike_price_gte=str(round(spot - 3, 2)),
            strike_price_lte=str(round(spot + 3, 2)),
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
            if 0.65 <= mid <= 2.30 and spread <= MAX_SPREAD:
                score = spread + abs(mid - 1.25) * 0.02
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
        if len(self.tape) < 7:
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

        hooked_up = (0.008 < hook_pct <= 0.045)
        if age_of_low >= 3.0 and hooked_up:
            self._last_flush_pct = flush_pct
            self._last_hook_pct = hook_pct
            return True
        return False

    def _ratchet_floor(self, peak_gain: float) -> Optional[float]:
        if peak_gain < SLICE_ARM_PCT:
            return None
        steps = int((peak_gain - SLICE_ARM_PCT) // 0.05)
        floor = BASE_LOCK_PCT + steps * 0.04
        return min(floor, peak_gain - 0.02)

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

        pnl = (actual_exit_px - lot.entry_price) * lot.qty * 100.0
        self.realized_pnl += pnl
        self.last_exit_ts = t.ts
        peak_pct = round(((lot.peaked_price - lot.entry_price) / lot.entry_price) * 100.0, 2)
        mae_pct = round(((lot.lowest_price - lot.entry_price) / lot.entry_price) * 100.0, 2)
        realized_rr = round(peak_pct / (HARD_STOP_PCT * 100.0), 2)

        if pnl > 0:
            self.slices_won += 1
            self.active_side = ContractType.PUT if self.active_side == ContractType.CALL else ContractType.CALL
            self.symbol = None
            self.tape.clear()
        elif pnl < -0.01:
            self.daily_losses += 1
            self.last_loss_ts = t.ts
            self.tape.clear()

        self._save_state()
        self._append_journal({
            "date_et": self._today_et_str(),
            "symbol": lot.symbol,
            "side": lot.side_label,
            "opened_et": lot.opened_et,
            "closed_et": datetime.now(ET).strftime("%H:%M:%S"),
            "hold_sec": round(t.ts - lot.opened_ts, 1),
            "entry_px": round(lot.entry_price, 2),
            "exit_px": round(actual_exit_px, 2),
            "peak_gain_pct": peak_pct,
            "max_drawdown_pct": mae_pct,
            "peak_rr_vs_stop": realized_rr,
            "pnl": round(pnl, 2),
            "outcome": "WIN" if pnl > 0 else "LOSS",
            "exit_reason": reason,
            "confluence": lot.entry_confluence or {},
        })
        print(
            f"[EXIT:{reason}] {lot.symbol} in={lot.entry_price:.2f} out={actual_exit_px:.2f} "
            f"pnl={pnl:+.2f} peak={peak_pct:+.1f}% mae={mae_pct:+.1f}% | day={self.realized_pnl:+.2f}"
        )

    def run(self) -> None:
        print(
            f"Starting Alpaca Hands-Off Scalper | Paper={PAPER_MODE} | Underlying={UNDERLYING} | "
            f"HighRepMode=ON | LossCooldown={int(LOSS_COOLDOWN_SEC)}s"
        )
        self._save_state()

        while True:
            t0 = time.monotonic()
            try:
                now = time.monotonic()

                if self.realized_pnl <= -abs(DAILY_MAX_LOSS) or self.daily_losses >= MAX_DAILY_LOSSES:
                    self._save_state()
                    print(
                        f"[STOP] Paper ceiling reached (pnl={self.realized_pnl:+.2f}, "
                        f"losses={self.daily_losses}). Sleeping 60s..."
                    )
                    time.sleep(60.0)
                    continue

                if not self.lot and not self.pending_buy_id:
                    if not self.symbol or (now - self.last_contract_refresh) > 120.0:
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

                if int(now * 2) % 10 == 0:
                    self._capture_confluence(tick)

                if self.pending_buy_id and self.pending_buy_px is not None:
                    order = self.trading.get_order_by_id(self.pending_buy_id)
                    status = str(getattr(order, "status", "")).lower()
                    if "filled" in status:
                        fill_px = float(getattr(order, "filled_avg_price", None) or self.pending_buy_px)
                        self.lot = Lot(
                            symbol=self.symbol,
                            side_label=self.active_side.value.upper(),
                            qty=QTY,
                            entry_price=fill_px,
                            opened_ts=now,
                            opened_et=datetime.now(ET).strftime("%H:%M:%S"),
                            peaked_price=fill_px,
                            lowest_price=fill_px,
                            entry_confluence=self.pending_confluence,
                        )
                        print(f"[FILLED] {self.symbol} qty={QTY} @ {fill_px:.2f} | conf={json.dumps(self.pending_confluence)}")
                        self.pending_buy_id = None
                        self.pending_buy_px = None
                        self.pending_confluence = None
                        self._save_state()
                    elif (now - self.pending_buy_ts) > 20.0:
                        self._cancel_safe(self.pending_buy_id)
                        self.pending_buy_id = None
                        self.pending_buy_px = None
                        self.pending_confluence = None

                elif self.lot:
                    self.lot.peaked_price = max(self.lot.peaked_price, tick.last)
                    self.lot.lowest_price = min(self.lot.lowest_price, tick.bid)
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
                    elif (self.lot.peaked_price > self.lot.entry_price and frozen_sec >= 2.0) or (now - self.lot.opened_ts) >= 75.0:
                        self._close_position(tick, "stall_or_timeout")

                else:
                    in_loss_cooldown = self.last_loss_ts > 0 and (now - self.last_loss_ts) < LOSS_COOLDOWN_SEC
                    in_win_cooldown = (now - self.last_exit_ts) < WIN_COOLDOWN_SEC

                    if (
                        self._in_entry_window()
                        and not in_loss_cooldown
                        and not in_win_cooldown
                        and tick.spread <= MAX_SPREAD
                        and self._detect_flush_stall(tick, now)
                    ):
                        buy_px = self._tick_px(tick.bid * (1.0 - DIP_LIMIT_PCT))
                        self.pending_buy_px = buy_px
                        self.pending_buy_ts = now
                        self.pending_confluence = self._capture_confluence(tick)
                        self.pending_buy_id = self._submit_limit(self.symbol, OrderSide.BUY, QTY, buy_px)
                        print(f"[STAGED] Limit Buy {self.symbol} @ {buy_px:.2f} (bid={tick.bid:.2f})")

            except Exception as e:
                print(f"[WARN] {e}")
                time.sleep(1.0)

            time.sleep(max(0.05, 0.4 - (time.monotonic() - t0)))


if __name__ == "__main__":
    bot = AlpacaHandsOffScalper(
        api_key=os.environ["APCA_API_KEY_ID"],
        secret_key=os.environ["APCA_API_SECRET_KEY"],
        paper=PAPER_MODE,
    )
    bot.run()
